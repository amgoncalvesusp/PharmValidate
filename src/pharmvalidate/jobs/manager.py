from __future__ import annotations

import os
import queue
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from multiprocessing import Manager as create_sync_manager
from typing import Any
from uuid import uuid4

from pharmvalidate.domain.ids import freeze_json_mapping
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.models import (
    DispatchMode,
    JobProgressEvent,
    JobSnapshot,
    JobStatus,
    require_job_type_identifier,
)

JobRunner = Callable[..., object]
ProgressCallback = Callable[..., None]
_CPU_JOB_TOKENS = ("bootstrap", "conformer")


def resolve_worker_count(value: int | str = "auto") -> int:
    if value == "auto":
        return max(1, (os.cpu_count() or 1) - 1)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("max_workers must be a positive integer or 'auto'.")
    return value


def resolve_dispatch_mode(job_type: str, requested: DispatchMode) -> DispatchMode:
    if requested is not DispatchMode.AUTO:
        return requested
    normalized = job_type.strip().casefold()
    if any(token in normalized for token in _CPU_JOB_TOKENS):
        return DispatchMode.PROCESS
    return DispatchMode.THREAD


@dataclass(slots=True)
class _JobRecord:
    job_id: str
    job_type: str
    dispatch_mode: DispatchMode
    worker_count: int
    submitted_at: datetime
    total_units: int | None
    cancellation_handle: object
    future: Future[object]
    progress_queue: Any | None = None
    progress_events: list[JobProgressEvent] = field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    completed_units: int = 0
    message: str | None = None
    current_entity_id: str | None = None
    result_payload: Mapping[str, object] | None = None
    error_type: str | None = None
    error_message: str | None = None
    finalized: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(slots=True)
class _ProcessRuntime:
    manager: Any
    executor: ProcessPoolExecutor

    def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
        if not wait:
            cleanup = threading.Thread(
                target=self._finish_nonblocking_shutdown,
                args=(cancel_futures,),
                name="pharmvalidate-process-runtime-shutdown",
                daemon=True,
            )
            cleanup.start()
            return
        try:
            self.executor.shutdown(wait=True, cancel_futures=cancel_futures)
        finally:
            self.manager.shutdown()

    def _finish_nonblocking_shutdown(self, cancel_futures: bool) -> None:
        try:
            self.executor.shutdown(wait=True, cancel_futures=cancel_futures)
        finally:
            self.manager.shutdown()


class _RemoteCancellationToken:
    def __init__(self, event_proxy: Any) -> None:
        self._event_proxy = event_proxy

    @property
    def is_cancelled(self) -> bool:
        return bool(self._event_proxy.is_set())

    def cancel(self) -> None:
        self._event_proxy.set()


class JobManager:
    def __init__(self, *, max_workers: int | str = "auto") -> None:
        self._worker_count = resolve_worker_count(max_workers)
        self._thread_pool = ThreadPoolExecutor(max_workers=self._worker_count)
        self._process_runtime: _ProcessRuntime | None = None
        self._jobs: dict[str, _JobRecord] = {}
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._shutdown = False

    def submit(
        self,
        job_type: str,
        runner: JobRunner,
        *,
        args: Sequence[object] = (),
        kwargs: Mapping[str, object] | None = None,
        dispatch: DispatchMode = DispatchMode.AUTO,
        total_units: int | None = None,
    ) -> str:
        normalized_type = _normalize_job_type(job_type)
        requested_dispatch = _normalize_dispatch_mode(dispatch)
        resolved_dispatch = resolve_dispatch_mode(normalized_type, requested_dispatch)
        normalized_total_units = _normalize_total_units(total_units)
        job_id = str(uuid4())
        payload_kwargs = dict(kwargs or {})
        with self._lifecycle_lock:
            self._require_active()
            record, runtime = self._create_job_record(
                job_id=job_id,
                job_type=normalized_type,
                dispatch_mode=resolved_dispatch,
                total_units=normalized_total_units,
            )
            future = self._schedule_job(
                record,
                runtime,
                runner,
                tuple(args),
                payload_kwargs,
            )
            record.future = future
            with self._lock:
                self._jobs[job_id] = record
            future.add_done_callback(
                lambda completed_future, tracked_record=record: self._finalize_record(
                    tracked_record,
                    completed_future,
                )
            )
        return job_id

    def cancel(self, job_id: str) -> JobSnapshot:
        record = self._require_job(job_id)
        with record.lock:
            if record.finalized:
                return self._build_snapshot(record)
            if record.future.done():
                self._finalize_if_done(record)
                return self._build_snapshot(record)
        cancelled_before_start = record.future.cancel()
        if not cancelled_before_start:
            with record.lock:
                if not record.finalized and not record.future.done():
                    _cancel_handle(record.cancellation_handle)
        return self.status(job_id)

    def status(self, job_id: str) -> JobSnapshot:
        record = self._require_job(job_id)
        with record.lock:
            if not record.finalized:
                self._consume_progress_queue(record)
                self._mark_started(record)
                self._finalize_if_done(record)
            return self._build_snapshot(record)

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = True) -> None:
        with self._lifecycle_lock:
            if self._shutdown:
                return
            self._shutdown = True
            process_runtime = self._process_runtime
            self._process_runtime = None
        try:
            self._thread_pool.shutdown(wait=wait, cancel_futures=cancel_futures)
        finally:
            if process_runtime is not None:
                process_runtime.shutdown(wait=wait, cancel_futures=cancel_futures)

    def _create_job_record(
        self,
        *,
        job_id: str,
        job_type: str,
        dispatch_mode: DispatchMode,
        total_units: int | None,
    ) -> tuple[_JobRecord, _ProcessRuntime | None]:
        runtime: _ProcessRuntime | None = None
        progress_queue: Any | None = None
        cancellation_handle: object = CancellationToken()
        if dispatch_mode is DispatchMode.PROCESS:
            runtime = self._get_process_runtime()
            cancellation_handle = runtime.manager.Event()
            progress_queue = runtime.manager.Queue()
        return (
            _JobRecord(
                job_id=job_id,
                job_type=job_type,
                dispatch_mode=dispatch_mode,
                worker_count=self._worker_count,
                submitted_at=datetime.now(UTC),
                total_units=total_units,
                cancellation_handle=cancellation_handle,
                future=Future(),
                progress_queue=progress_queue,
            ),
            runtime,
        )

    def _schedule_job(
        self,
        record: _JobRecord,
        runtime: _ProcessRuntime | None,
        runner: JobRunner,
        args: Sequence[object],
        kwargs: Mapping[str, object],
    ) -> Future[object]:
        if runtime is not None:
            return runtime.executor.submit(
                _run_process_job,
                runner,
                record.cancellation_handle,
                record.progress_queue,
                record.job_id,
                args,
                kwargs,
            )
        if not isinstance(record.cancellation_handle, CancellationToken):
            raise TypeError("Thread jobs require an in-process cancellation token.")
        return self._thread_pool.submit(
            _run_thread_job,
            runner,
            record.cancellation_handle,
            _build_progress_callback(record, self._record_progress),
            args,
            kwargs,
        )

    def _record_progress(
        self,
        record: _JobRecord,
        *,
        completed_units: int,
        total_units: int | None,
        message: str,
        current_entity_id: str | None,
    ) -> None:
        with record.lock:
            if record.started_at is None:
                record.started_at = datetime.now(UTC)
            event = JobProgressEvent(
                job_id=record.job_id,
                completed_units=completed_units,
                total_units=total_units,
                message=message,
                current_entity_id=current_entity_id,
            )
            record.progress_events.append(event)
            record.completed_units = event.completed_units
            record.total_units = event.total_units
            record.message = event.message
            record.current_entity_id = event.current_entity_id

    def _finalize_record(self, record: _JobRecord, future: Future[object]) -> None:
        with record.lock:
            self._finalize_done_record(record, future)

    def _mark_started(self, record: _JobRecord) -> None:
        if record.started_at is None and record.future.running():
            record.started_at = datetime.now(UTC)

    def _build_snapshot(self, record: _JobRecord) -> JobSnapshot:
        status = _derive_status(record)
        return JobSnapshot(
            job_id=record.job_id,
            job_type=record.job_type,
            status=status,
            dispatch_mode=record.dispatch_mode,
            worker_count=record.worker_count,
            submitted_at=record.submitted_at,
            started_at=record.started_at,
            finished_at=record.finished_at,
            completed_units=record.completed_units,
            total_units=record.total_units,
            message=record.message,
            current_entity_id=record.current_entity_id,
            progress_events=tuple(record.progress_events),
            result_payload=record.result_payload,
            error_type=record.error_type,
            error_message=record.error_message,
        )

    def _drain_progress_queue(self, record: _JobRecord) -> None:
        if record.progress_queue is None:
            return
        while True:
            try:
                payload = record.progress_queue.get(block=False)
            except queue.Empty:
                return
            if payload == {"_sentinel": True}:
                continue
            event = JobProgressEvent.model_validate(payload)
            record.progress_events.append(event)
            record.completed_units = event.completed_units
            record.total_units = event.total_units
            record.message = event.message
            record.current_entity_id = event.current_entity_id
            if record.started_at is None:
                record.started_at = event.timestamp

    def _consume_progress_queue(self, record: _JobRecord) -> bool:
        try:
            self._drain_progress_queue(record)
        except Exception as exc:
            _record_failure(record, exc)
            _try_cancel_handle(record.cancellation_handle)
            return False
        return True

    def _finalize_if_done(self, record: _JobRecord) -> None:
        if record.finalized or not record.future.done():
            return
        self._finalize_done_record(record, record.future)

    def _finalize_done_record(self, record: _JobRecord, future: Future[object]) -> None:
        if record.finalized:
            return
        progress_is_valid = self._consume_progress_queue(record)
        if record.started_at is None and not future.cancelled():
            record.started_at = datetime.now(UTC)
        record.finished_at = datetime.now(UTC)
        if future.cancelled():
            record.finalized = True
            return
        try:
            result = future.result()
        except Exception as exc:
            _record_failure(record, exc)
        else:
            if progress_is_valid and record.error_type is None:
                try:
                    record.result_payload = _serialize_result_payload(result)
                except Exception as exc:
                    _record_failure(record, exc)
        record.finalized = True

    def _require_job(self, job_id: str) -> _JobRecord:
        with self._lock:
            try:
                return self._jobs[job_id]
            except KeyError as exc:
                raise KeyError(f"Unknown job_id '{job_id}'.") from exc

    def _get_process_runtime(self) -> _ProcessRuntime:
        with self._lifecycle_lock:
            self._require_active()
            if self._process_runtime is None:
                manager = create_sync_manager()
                try:
                    executor = ProcessPoolExecutor(max_workers=self._worker_count)
                except Exception:
                    manager.shutdown()
                    raise
                self._process_runtime = _ProcessRuntime(manager=manager, executor=executor)
            return self._process_runtime

    def _require_active(self) -> None:
        if self._shutdown:
            raise RuntimeError("JobManager has been shut down.")


def _normalize_job_type(value: str) -> str:
    return require_job_type_identifier(value)


def _normalize_dispatch_mode(value: DispatchMode | str) -> DispatchMode:
    if isinstance(value, DispatchMode):
        return value
    if not isinstance(value, str):
        raise TypeError("dispatch must be a DispatchMode or string value.")
    try:
        return DispatchMode(value.strip().casefold())
    except ValueError as exc:
        raise ValueError("dispatch must be one of: auto, thread, process.") from exc


def _normalize_total_units(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("total_units must be a positive integer when provided.")
    return value


def _build_progress_callback(
    record: _JobRecord,
    record_progress: Callable[..., None],
) -> ProgressCallback:
    def _emit_progress(
        *,
        completed_units: int,
        total_units: int | None,
        message: str,
        current_entity_id: str | None = None,
    ) -> None:
        record_progress(
            record,
            completed_units=completed_units,
            total_units=total_units,
            message=message,
            current_entity_id=current_entity_id,
        )

    return _emit_progress


def _run_thread_job(
    runner: JobRunner,
    cancellation_token: CancellationToken,
    emit_progress: ProgressCallback,
    args: Sequence[object],
    kwargs: Mapping[str, object],
) -> object:
    return runner(cancellation_token, emit_progress, *args, **kwargs)


def _run_process_job(
    runner: JobRunner,
    cancellation_event: Any,
    progress_queue: Any,
    job_id: str,
    args: Sequence[object],
    kwargs: Mapping[str, object],
) -> object:
    token = _RemoteCancellationToken(cancellation_event)

    def _emit_progress(
        *,
        completed_units: int,
        total_units: int | None,
        message: str,
        current_entity_id: str | None = None,
    ) -> None:
        event = JobProgressEvent(
            timestamp=datetime.now(UTC),
            job_id=job_id,
            completed_units=completed_units,
            total_units=total_units,
            message=message,
            current_entity_id=current_entity_id,
        )
        progress_queue.put(event.model_dump(mode="python"))

    try:
        return runner(token, _emit_progress, *args, **kwargs)
    finally:
        progress_queue.put({"_sentinel": True})


def _cancel_handle(handle: object) -> None:
    cancel = getattr(handle, "cancel", None)
    if callable(cancel):
        cancel()
        return
    set_flag = getattr(handle, "set", None)
    if callable(set_flag):
        set_flag()
        return
    raise TypeError("Cancellation handle does not support cancel or set.")


def _try_cancel_handle(handle: object) -> None:
    try:
        _cancel_handle(handle)
    except Exception:
        return


def _derive_status(record: _JobRecord) -> JobStatus:
    if record.error_type is not None:
        return JobStatus.FAILED
    if record.future.cancelled():
        return JobStatus.CANCELLED
    if record.future.done():
        if _payload_is_cancelled(record.result_payload):
            return JobStatus.CANCELLED
        return JobStatus.COMPLETED
    if record.future.running():
        return JobStatus.RUNNING
    return JobStatus.QUEUED


def _payload_is_cancelled(payload: Mapping[str, object] | None) -> bool:
    if payload is None:
        return False
    return payload.get("cancelled") is True


def _serialize_result_payload(result: object) -> Mapping[str, object]:
    if hasattr(result, "model_dump"):
        payload = getattr(result, "model_dump")(mode="json")
    elif isinstance(result, Mapping):
        payload = dict(result)
    else:
        payload = {"value": result}
    return freeze_json_mapping(payload, field_name="result_payload")


def _record_failure(record: _JobRecord, exc: Exception) -> None:
    if record.error_type is not None:
        return
    record.error_type = type(exc).__name__
    record.error_message = str(exc).strip() or "Job execution failed without an error message."


__all__ = [
    "DispatchMode",
    "JobManager",
    "JobProgressEvent",
    "JobSnapshot",
    "JobStatus",
    "resolve_dispatch_mode",
    "resolve_worker_count",
]
