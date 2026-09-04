from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

import pytest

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
