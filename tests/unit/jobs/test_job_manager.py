from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

import pytest

from pharmvalidate.jobs import manager as manager_module
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.manager import (
    DispatchMode,
    JobManager,
    JobProgressEvent,
    JobStatus,
    resolve_dispatch_mode,
    resolve_worker_count,
)


def _wait_until(assertion: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if assertion():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


def _blocking_runner(
    cancellation_token,
    emit_progress,
    started_event: threading.Event,
    release_event: threading.Event,
) -> dict[str, object]:
    started_event.set()
    release_event.wait(timeout=5.0)
    return {"cancelled": cancellation_token.is_cancelled, "completed_ids": ()}


def _parent_unit_runner(
    cancellation_token,
    emit_progress,
    unit_ids: tuple[str, ...],
    ready_event: threading.Event,
    proceed_event: threading.Event,
) -> dict[str, object]:
    completed: list[str] = []
    for unit_id in unit_ids:
        ready_event.set()
        proceed_event.wait(timeout=5.0)
        proceed_event.clear()
        if cancellation_token.is_cancelled:
            return {"cancelled": True, "completed_ids": tuple(completed)}
        completed.append(unit_id)
        emit_progress(
            completed_units=len(completed),
            total_units=len(unit_ids),
            message=f"Completed {unit_id}",
            current_entity_id=unit_id,
        )
    return {"cancelled": False, "completed_ids": tuple(completed)}


def _progress_runner(cancellation_token, emit_progress) -> dict[str, object]:
    assert cancellation_token.is_cancelled is False
    emit_progress(
        completed_units=1,
        total_units=2,
        message="Loaded first dataset",
        current_entity_id="dataset-001",
    )
    emit_progress(
        completed_units=2,
        total_units=2,
        message="Loaded second dataset",
        current_entity_id="dataset-002",
    )
    return {"cancelled": False, "rows_loaded": 2}


def _slow_progress_runner(cancellation_token, emit_progress) -> dict[str, object]:
    assert cancellation_token.is_cancelled is False
    emit_progress(
        completed_units=1,
        total_units=2,
        message="Prepared first parent",
        current_entity_id="parent-001",
    )
    time.sleep(0.15)
    emit_progress(
        completed_units=2,
        total_units=2,
        message="Prepared second parent",
        current_entity_id="parent-002",
    )
    return {"cancelled": False, "prepared_ids": ("parent-001", "parent-002")}


def _invalid_result_runner(cancellation_token, emit_progress) -> dict[str, object]:
    assert cancellation_token.is_cancelled is False
    return {"unsupported": object()}


def _invalid_progress_runner(cancellation_token, emit_progress) -> dict[str, object]:
    assert cancellation_token.is_cancelled is False
    emit_progress(
        completed_units=2,
        total_units=1,
        message="Invalid progress",
    )
    return {"cancelled": False}


def _delayed_process_runner(cancellation_token, emit_progress) -> dict[str, object]:
    time.sleep(0.2)
    assert cancellation_token.is_cancelled is False
    emit_progress(completed_units=1, total_units=1, message="Process completed")
    return {"cancelled": False, "completed": True}


def test_job_manager_cancels_queued_job_without_starting_it() -> None:
    manager = JobManager(max_workers=1)
    started_event = threading.Event()
    release_event = threading.Event()
    try:
        running_job = manager.submit(
            "io.parse",
            _blocking_runner,
            args=(started_event, release_event),
            dispatch=DispatchMode.THREAD,
        )
        _wait_until(lambda: manager.status(running_job).status is JobStatus.RUNNING)

        queued_job = manager.submit("io.parse", _progress_runner, dispatch=DispatchMode.THREAD)
        _wait_until(lambda: manager.status(queued_job).status is JobStatus.QUEUED)

        snapshot = manager.cancel(queued_job)

        assert snapshot.status is JobStatus.CANCELLED
        assert snapshot.progress_events == ()
        release_event.set()
    finally:
        manager.shutdown()


def test_running_job_status_sets_started_at_before_first_progress_event() -> None:
    manager = JobManager(max_workers=1)
    started_event = threading.Event()
    release_event = threading.Event()
    try:
        job_id = manager.submit(
            "io.parse",
            _blocking_runner,
            args=(started_event, release_event),
            dispatch=DispatchMode.THREAD,
        )

        _wait_until(started_event.is_set)
        snapshot = manager.status(job_id)

        assert snapshot.status is JobStatus.RUNNING
        assert snapshot.started_at is not None
        assert snapshot.progress_events == ()
        release_event.set()
    finally:
        manager.shutdown()


def test_job_manager_cancels_running_job_between_parent_units_and_keeps_partial_result() -> None:
    manager = JobManager(max_workers=1)
    ready_event = threading.Event()
    proceed_event = threading.Event()
    try:
        job_id = manager.submit(
            "conformer_batch",
            _parent_unit_runner,
            args=(("parent-001", "parent-002", "parent-003"), ready_event, proceed_event),
            dispatch=DispatchMode.THREAD,
        )
        _wait_until(lambda: manager.status(job_id).status is JobStatus.RUNNING)
        _wait_until(ready_event.is_set)
        ready_event.clear()
        proceed_event.set()
        _wait_until(lambda: manager.status(job_id).completed_units == 1)

        manager.cancel(job_id)
        _wait_until(ready_event.is_set)
        proceed_event.set()
        _wait_until(lambda: manager.status(job_id).status is JobStatus.CANCELLED)

        snapshot = manager.status(job_id)
        assert snapshot.model_dump(mode="json")["result_payload"] == {
            "cancelled": True,
            "completed_ids": ["parent-001"],
        }
        assert snapshot.completed_units == 1
        assert snapshot.total_units == 3
        assert snapshot.progress_events[-1].current_entity_id == "parent-001"
    finally:
        manager.shutdown()


def test_worker_policy_and_dispatch_resolution_follow_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pharmvalidate.jobs.manager.os.cpu_count", lambda: 8)

    assert resolve_worker_count("auto") == 7
    assert resolve_worker_count(3) == 3
    assert resolve_dispatch_mode("conformer_batch", DispatchMode.AUTO) is DispatchMode.PROCESS
    assert resolve_dispatch_mode("bootstrap_validation", DispatchMode.AUTO) is (
        DispatchMode.PROCESS
    )
    assert resolve_dispatch_mode("io.parse", DispatchMode.AUTO) is DispatchMode.THREAD
    assert resolve_dispatch_mode("io.parse", DispatchMode.PROCESS) is DispatchMode.PROCESS


def test_submit_resolves_auto_dispatch_before_scheduling() -> None:
    manager = JobManager(max_workers=1)
    try:
        job_id = manager.submit("conformer.batch", _progress_runner)
        _wait_until(lambda: manager.status(job_id).status is JobStatus.COMPLETED)

        assert manager.status(job_id).dispatch_mode is DispatchMode.PROCESS
    finally:
        manager.shutdown()


@pytest.mark.parametrize(
    ("job_type", "total_units"),
    [
        ("IO.Parse", None),
        ("io.parse", 0),
    ],
)
def test_job_manager_rejects_invalid_submit_contract(
    job_type: str,
    total_units: int | None,
) -> None:
    manager = JobManager(max_workers=1)
    try:
        with pytest.raises(ValueError):
            manager.submit(
                job_type,
                _progress_runner,
                dispatch=DispatchMode.THREAD,
                total_units=total_units,
            )
    finally:
        manager.shutdown()


def test_job_manager_records_typed_progress_events() -> None:
    manager = JobManager(max_workers=1)
    try:
        job_id = manager.submit("io.parse", _progress_runner, dispatch=DispatchMode.THREAD)
        _wait_until(lambda: manager.status(job_id).status is JobStatus.COMPLETED)

        snapshot = manager.status(job_id)

        assert snapshot.model_dump(mode="json")["result_payload"] == {
            "cancelled": False,
            "rows_loaded": 2,
        }
        assert snapshot.completed_units == 2
        assert snapshot.total_units == 2
        assert [type(event) for event in snapshot.progress_events] == [JobProgressEvent] * 2
        assert snapshot.progress_events[0].job_id == job_id
        assert snapshot.progress_events[0].message == "Loaded first dataset"
        assert snapshot.progress_events[1].current_entity_id == "dataset-002"
    finally:
        manager.shutdown()


def test_process_jobs_preserve_progress_emission_timestamps() -> None:
    manager = JobManager(max_workers=1)
    try:
        job_id = manager.submit(
            "conformer.batch",
            _slow_progress_runner,
            dispatch=DispatchMode.PROCESS,
        )

        _wait_until(lambda: manager._jobs[job_id].future.done())
        snapshot = manager.status(job_id)

        assert snapshot.status is JobStatus.COMPLETED
        assert snapshot.started_at == snapshot.progress_events[0].timestamp
        assert snapshot.progress_events[1].timestamp > snapshot.progress_events[0].timestamp
        assert snapshot.model_dump(mode="json")["result_payload"] == {
            "cancelled": False,
            "prepared_ids": ["parent-001", "parent-002"],
        }
    finally:
        manager.shutdown()


def test_job_manager_status_finalizes_completed_job_without_callback_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = JobManager(max_workers=1)
    callback_registered = threading.Event()
    callback_release = threading.Event()
    original_add_done_callback = Future.add_done_callback

    def _delayed_add_done_callback(self, fn):
        def _wrapped(future):
            callback_registered.set()
            callback_release.wait(timeout=5.0)
            fn(future)

        return original_add_done_callback(self, _wrapped)

    monkeypatch.setattr(
        "pharmvalidate.jobs.manager.Future.add_done_callback",
        _delayed_add_done_callback,
    )
    try:
        job_id = manager.submit("io.parse", _progress_runner, dispatch=DispatchMode.THREAD)
        _wait_until(callback_registered.is_set)
        snapshot = manager.status(job_id)

        assert snapshot.status is JobStatus.COMPLETED
        assert snapshot.model_dump(mode="json")["result_payload"] == {
            "cancelled": False,
            "rows_loaded": 2,
        }
        callback_release.set()
    finally:
        callback_release.set()
        manager.shutdown()


def test_invalid_result_serialization_marks_job_failed() -> None:
    manager = JobManager(max_workers=1)
    try:
        job_id = manager.submit(
            "io.parse",
            _invalid_result_runner,
            dispatch=DispatchMode.THREAD,
        )
        _wait_until(lambda: manager._jobs[job_id].future.done())

        snapshot = manager.status(job_id)

        assert snapshot.status is JobStatus.FAILED
        assert snapshot.error_type == "ValueError"
        assert snapshot.result_payload is None
    finally:
        manager.shutdown()


def test_invalid_process_progress_marks_job_failed_without_escaping_status() -> None:
    manager = JobManager(max_workers=1)
    try:
        job_id = manager.submit(
            "conformer.batch",
            _invalid_progress_runner,
            dispatch=DispatchMode.PROCESS,
        )
        _wait_until(lambda: manager._jobs[job_id].future.done())

        snapshot = manager.status(job_id)

        assert snapshot.status is JobStatus.FAILED
        assert snapshot.error_type == "ValidationError"
        assert snapshot.result_payload is None
    finally:
        manager.shutdown()


def test_concurrent_process_runtime_initialization_creates_one_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_managers: list[object] = []
    start_barrier = threading.Barrier(3)

    class _FakeManager:
        def shutdown(self) -> None:
            return None

    class _FakeExecutor:
        def __init__(self, *, max_workers: int) -> None:
            self.max_workers = max_workers

        def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
            return None

    def _create_fake_manager() -> object:
        time.sleep(0.05)
        manager = _FakeManager()
        created_managers.append(manager)
        return manager

    monkeypatch.setattr("pharmvalidate.jobs.manager.create_sync_manager", _create_fake_manager)
    monkeypatch.setattr("pharmvalidate.jobs.manager.ProcessPoolExecutor", _FakeExecutor)
    manager = JobManager(max_workers=1)
    observed_runtimes: list[object] = []

    def _initialize_runtime() -> None:
        start_barrier.wait(timeout=5.0)
        observed_runtimes.append(manager._get_process_runtime())

    threads = [threading.Thread(target=_initialize_runtime) for _ in range(2)]
    for thread in threads:
        thread.start()
    start_barrier.wait(timeout=5.0)
    for thread in threads:
        thread.join(timeout=5.0)

    try:
        assert len(created_managers) == 1
        assert observed_runtimes[0] is observed_runtimes[1]
    finally:
        manager.shutdown()


def test_submit_after_shutdown_is_rejected_without_leaking_job_record() -> None:
    manager = JobManager(max_workers=1)
    manager.shutdown()

    with pytest.raises(RuntimeError, match="shut down"):
        manager.submit("io.parse", _progress_runner, dispatch=DispatchMode.THREAD)

    assert manager._jobs == {}


def test_completed_process_status_remains_stable_after_shutdown() -> None:
    manager = JobManager(max_workers=1)
    job_id = manager.submit(
        "conformer.batch",
        _progress_runner,
        dispatch=DispatchMode.PROCESS,
    )
    _wait_until(lambda: manager.status(job_id).status is JobStatus.COMPLETED)

    manager.shutdown()

    assert manager.status(job_id).status is JobStatus.COMPLETED


def test_cancelling_completed_process_after_shutdown_is_idempotent() -> None:
    manager = JobManager(max_workers=1)
    job_id = manager.submit(
        "conformer.batch",
        _progress_runner,
        dispatch=DispatchMode.PROCESS,
    )
    _wait_until(lambda: manager.status(job_id).status is JobStatus.COMPLETED)
    manager.shutdown()

    snapshot = manager.cancel(job_id)

    assert snapshot.status is JobStatus.COMPLETED


def test_nonblocking_shutdown_keeps_process_runtime_alive_until_job_finishes() -> None:
    manager = JobManager(max_workers=1)
    job_id = manager.submit(
        "conformer.batch",
        _delayed_process_runner,
        dispatch=DispatchMode.PROCESS,
    )
    _wait_until(lambda: manager._jobs[job_id].future.running())

    manager.shutdown(wait=False)
    _wait_until(lambda: manager._jobs[job_id].future.done())

    assert manager.status(job_id).status is JobStatus.COMPLETED


def test_process_runtime_creation_failure_shuts_down_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shutdown_calls: list[bool] = []

    class _FakeManager:
        def shutdown(self) -> None:
            shutdown_calls.append(True)

    def _raise_executor_error(*, max_workers: int) -> object:
        raise RuntimeError(f"executor unavailable for {max_workers} worker")

    monkeypatch.setattr("pharmvalidate.jobs.manager.create_sync_manager", _FakeManager)
    monkeypatch.setattr("pharmvalidate.jobs.manager.ProcessPoolExecutor", _raise_executor_error)
    manager = JobManager(max_workers=1)
    try:
        with pytest.raises(RuntimeError, match="executor unavailable"):
            manager._get_process_runtime()

        assert shutdown_calls == [True]
    finally:
        manager.shutdown()


def test_remote_runner_wrapper_emits_validated_payload_and_sentinel() -> None:
    queued_payloads: list[object] = []

    class _Event:
        def is_set(self) -> bool:
            return False

    class _Queue:
        def put(self, payload: object) -> None:
            queued_payloads.append(payload)

    def _runner(cancellation_token, emit_progress, value: int) -> dict[str, int]:
        assert cancellation_token.is_cancelled is False
        emit_progress(completed_units=1, total_units=1, message="Done")
        return {"value": value}

    result = manager_module._run_process_job(
        _runner,
        _Event(),
        _Queue(),
        "job-001",
        (7,),
        {},
    )

    assert result == {"value": 7}
    assert queued_payloads[-1] == {"_sentinel": True}
    assert manager_module.JobProgressEvent.model_validate(queued_payloads[0]).job_id == "job-001"


def test_conformer_batch_job_adapter_forwards_manager_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pharmvalidate.jobs import workers

    token = CancellationToken()

    def progress_callback(**kwargs: object) -> None:
        return None

    expected_result = object()
    observed: dict[str, object] = {}
    records: Any = ("parent",)
    config: Any = "config"

    def _fake_run_conformer_batch(
        records,
        config,
        output_dir,
        checkpoint,
        cancellation_token,
        callback,
    ):
        observed.update(records=records, config=config, output_dir=output_dir)
        observed.update(checkpoint=checkpoint, cancellation_token=cancellation_token)
        observed["callback"] = callback
        return expected_result

    monkeypatch.setattr(workers, "run_conformer_batch", _fake_run_conformer_batch)

    result = workers.run_conformer_batch_job(
        token,
        progress_callback,
        records,
        config,
        "output",
        "checkpoint",
    )

    assert result is expected_result
    assert observed == {
        "records": ("parent",),
        "config": "config",
        "output_dir": "output",
        "checkpoint": "checkpoint",
        "cancellation_token": token,
        "callback": progress_callback,
    }
