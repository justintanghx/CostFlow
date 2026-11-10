from __future__ import annotations

import asyncio
import time
from itertools import pairwise
from typing import Any

import pytest

from business_api.compute_projection_jobs import (
    ComputeJobCancelled,
    _monitor_compute_job_cancellation,
    _stop_cancellation_monitor,
    complete_compute_job,
    run_compute_projection_jobs,
)
from business_api.models import ComputeJobResponse
from tests.test_additional_compute_jobs import _unit_dependency_guard  # noqa: F401


class _Cursor:
    def __init__(self, fetches: list[dict[str, Any] | None] | None = None) -> None:
        self.fetches = list(fetches or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))
        self.claim_mutex_pending = "costflow:compute-job-claim" in sql

    async def fetchone(self) -> dict[str, Any] | None:
        if getattr(self, "claim_mutex_pending", False):
            self.claim_mutex_pending = False
            return {"acquired": True}
        return self.fetches.pop(0) if self.fetches else None


class _CursorContext:
    def __init__(self, cursor: _Cursor) -> None:
        self.cursor = cursor

    async def __aenter__(self) -> _Cursor:
        return self.cursor

    async def __aexit__(self, *_args) -> None:
        return None


class _Connection:
    def __init__(self, cursor: _Cursor) -> None:
        self.cursor_value = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> _CursorContext:
        return _CursorContext(self.cursor_value)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class _CancellingControl:
    def __init__(self) -> None:
        self.checkpoints: list[tuple[str, int, int]] = []
        self.finalized: list[str] = []

    async def checkpoint(
        self,
        job: dict[str, Any],
        *,
        stage: str,
        current: int,
        total: int,
    ) -> bool:
        del job
        self.checkpoints.append((stage, current, total))
        return stage == "executing"

    async def finalize_cancelled(self, job: dict[str, Any]) -> None:
        self.finalized.append(str(job["job_id"]))


class _PollingControl(_CancellingControl):
    def __init__(self) -> None:
        super().__init__()
        self.polls = 0
        self.observed_at = 0.0
        self.tick_times: list[float] = []

    async def checkpoint(
        self,
        job: dict[str, Any],
        *,
        stage: str,
        current: int,
        total: int,
    ) -> bool:
        del job
        self.checkpoints.append((stage, current, total))
        return False

    async def observe_cancellation(self, job: dict[str, Any]) -> bool:
        self.polls += 1
        self.tick_times.append(time.monotonic())
        if self.polls < 3:
            return False
        self.observed_at = time.monotonic()
        del job
        return True

    async def finalize_cancelled(self, job: dict[str, Any]) -> None:
        if str(job["job_id"]) not in self.finalized:
            self.finalized.append(str(job["job_id"]))


class _FailingMonitorControl(_PollingControl):
    async def observe_cancellation(self, job: dict[str, Any]) -> bool:
        del job
        raise RuntimeError("cancellation monitor failed")


def _job(**overrides: Any) -> dict[str, Any]:
    return {
        "job_id": "job-1",
        "job_type": "fingerprint_source_rows",
        "lease_token": "lease-1",
        "attempts": 1,
        "max_attempts": 3,
        **overrides,
    }


def test_job_response_exposes_persisted_stage_progress_and_cancel_times() -> None:
    response = ComputeJobResponse(
        job_id="job-1",
        audit_id="audit-1",
        operation_id="op-1",
        diagnostics_id="diag-1",
        job_type="fingerprint_source_rows",
        status="running",
        progress_stage="fingerprinting",
        progress_current=25,
        progress_total=100,
        progress_updated_at="2026-07-15T00:00:00+00:00",
        cancel_requested_at="2026-07-15T00:00:01+00:00",
        started_at="2026-07-15T00:00:00+00:00",
        heartbeat_at="2026-07-15T00:00:01+00:00",
    )

    assert response.progress == 0.25
    assert response.progress_stage == "fingerprinting"
    assert response.cancel_requested_at.endswith("+00:00")
    assert response.started_at and response.heartbeat_at


def test_worker_rolls_back_and_finalizes_cancel_without_calling_handler() -> None:
    cursor = _Cursor([_job(), {"job_id": "job-1"}])
    connection = _Connection(cursor)
    control = _CancellingControl()
    called = False

    async def handler(_cursor, _job_row):
        nonlocal called
        called = True
        raise AssertionError("handler must not run after the executing checkpoint cancels")

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            handlers={"fingerprint_source_rows": handler},
            control=control,
        )
    )

    assert called is False
    assert result.items[0].status == "cancelled"
    assert connection.rollbacks == 1
    assert control.finalized == ["job-1"]
    assert ("executing", 1, 4) in control.checkpoints
    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


def test_completion_cannot_publish_after_cancel_request() -> None:
    from business_api.authority_jobs import SourceFingerprintResult

    class _CancelledCompletionCursor(_Cursor):
        async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
            await super().execute(sql, params)
            if "status='succeeded'" in sql.lower():
                self.rowcount = 0

    cursor = _CancelledCompletionCursor([{"output_revision": 7, "row_count": 2}])
    with pytest.raises(RuntimeError, match="lease was lost before completion"):
        asyncio.run(
            complete_compute_job(
                cursor,
                _job(),
                SourceFingerprintResult(output_revision=7, row_count=2),
            )
        )

    completion_sql = next(
        sql.lower() for sql, _params in cursor.calls if "status='succeeded'" in sql.lower()
    )
    assert "cancel_requested_at is null" in completion_sql
    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


def test_old_lease_cannot_publish_after_expired_job_is_reclaimed() -> None:
    from business_api.authority_jobs import SourceFingerprintResult

    class _StaleLeaseCursor(_Cursor):
        async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
            await super().execute(sql, params)
            if "status='succeeded'" in sql.lower():
                self.rowcount = 0

    cursor = _StaleLeaseCursor([{"output_revision": 7, "row_count": 2}])

    with pytest.raises(RuntimeError, match="lease was lost before completion"):
        asyncio.run(
            complete_compute_job(
                cursor,
                _job(lease_token="expired-lease"),
                SourceFingerprintResult(output_revision=7, row_count=2),
            )
        )
    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


@pytest.mark.gate_b
def test_running_handler_polls_durable_cancel_fast_enough_for_end_to_end_budget() -> None:
    from business_api.authority_jobs import SourceFingerprintResult

    cursor = _Cursor([_job(), {"job_id": "job-1"}, _job(status="running")])
    connection = _Connection(cursor)
    control = _PollingControl()
    started = time.monotonic()
    handler_cancelled = False

    async def handler(_cursor, _job_row):
        nonlocal handler_cancelled
        assert "_runtime_control" not in _job_row
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            handler_cancelled = True
            raise
        return SourceFingerprintResult(output_revision=7, row_count=2)

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            handlers={"fingerprint_source_rows": handler},
            control=control,
        )
    )

    assert 0 < control.observed_at - started < 0.25
    assert time.monotonic() - started < 0.5
    assert len(control.tick_times) >= 3
    assert max(later - earlier for earlier, later in pairwise(control.tick_times)) <= 0.1
    assert result.items[0].status == "cancelled"
    assert handler_cancelled is True
    assert connection.rollbacks == 1
    assert control.finalized == ["job-1"]
    assert not any("status='succeeded'" in sql.lower() for sql, _params in cursor.calls)
    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_checkpoint_and_monitor_cancellation_race_preserves_terminal_outcome(cleanup_fails) -> None:
    from business_api.job_control import checkpoint_job

    cursor = _Cursor([_job(), {"job_id": "job-1"}, _job(status="running")])
    connection = _Connection(cursor)
    checkpoint_reached = asyncio.Event()

    class ConcurrentCancellationControl(_PollingControl):
        async def checkpoint(self, job, *, stage, current, total):
            self.checkpoints.append((stage, current, total))
            if stage == "project_facts":
                checkpoint_reached.set()
                return True
            return False

        async def observe_cancellation(self, job):
            # The handler completes its checkpoint synchronously after waking
            # the monitor. Both see cancellation before the worker resumes.
            await checkpoint_reached.wait()
            self.polls += 1
            return True

        async def finalize_cancelled(self, job):
            assert connection.rollbacks == 1
            await super().finalize_cancelled(job)

    control = ConcurrentCancellationControl()

    async def handler(_cursor, job):
        try:
            await checkpoint_job(job, stage="project_facts", current=2, total=3)
        finally:
            if cleanup_fails:
                raise RuntimeError("projection cancellation drain failed")

    async def scenario():
        current = asyncio.current_task()
        baseline = asyncio.all_tasks() - {current}
        try:
            return await run_compute_projection_jobs(
                connection, max_jobs=1, worker_id="worker-1",
                handlers={"fingerprint_source_rows": handler}, control=control,
            )
        finally:
            assert not (asyncio.all_tasks() - {current} - baseline)

    if cleanup_fails:
        with pytest.raises(RuntimeError, match="cancellation cleanup failed closed") as raised:
            asyncio.run(scenario())
        assert str(raised.value.__cause__.__cause__) == "projection cancellation drain failed"
        assert control.finalized == []
    else:
        result = asyncio.run(scenario())
        assert result.attempted == 1 and result.completed == 0 and result.failed == 0
        assert [item.status for item in result.items] == ["cancelled"]
        assert control.finalized == ["job-1"]
    assert control.polls == 1
    assert ("project_facts", 2, 3) in control.checkpoints
    assert connection.rollbacks == 1
    assert not any("status='succeeded'" in sql.lower() for sql, _params in cursor.calls)
    assert not any("insert into business_change_events" in sql.lower() for sql, _params in cursor.calls)


def test_handler_cancel_cleanup_failure_is_not_finalized_as_cancelled() -> None:
    cursor = _Cursor([_job(), {"job_id": "job-1"}, _job(status="running")])
    connection = _Connection(cursor)
    control = _PollingControl()

    async def handler(_cursor, _job_row):
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError as exc:
            raise RuntimeError("projection cancellation drain failed") from exc

    with pytest.raises(RuntimeError, match="cancellation cleanup failed closed"):
        asyncio.run(
            run_compute_projection_jobs(
                connection,
                max_jobs=1,
                worker_id="worker-1",
                handlers={"fingerprint_source_rows": handler},
                control=control,
            )
        )

    assert connection.rollbacks == 1
    assert control.finalized == []
    assert not any("status='succeeded'" in sql.lower() for sql, _params in cursor.calls)


def test_cancellation_monitor_failure_wins_over_normal_handler_result() -> None:
    from business_api.authority_jobs import SourceFingerprintResult

    cursor = _Cursor([_job(), {"job_id": "job-1"}, _job(status="running")])
    connection = _Connection(cursor)
    control = _FailingMonitorControl()

    async def handler(_cursor, _job_row):
        await asyncio.sleep(0)
        return SourceFingerprintResult(output_revision=7, row_count=2)

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            handlers={"fingerprint_source_rows": handler},
            control=control,
        )
    )

    assert connection.rollbacks == 1
    assert result.items[0].status == "failed"
    assert "cancellation monitor failed" in result.items[0].detail
    assert control.finalized == []
    assert not any("status='succeeded'" in sql.lower() for sql, _params in cursor.calls)

    with asyncio.Runner() as runner:
        stop_requested = asyncio.Event()
        blocked_monitor = runner.get_loop().create_task(asyncio.sleep(60))
        runner.run(
            _stop_cancellation_monitor(
                blocked_monitor,
                stop_requested=stop_requested,
            )
        )
        assert stop_requested.is_set()
        assert blocked_monitor.cancelled()


def test_cancelled_exception_is_not_a_retryable_failure() -> None:
    assert not issubclass(ComputeJobCancelled, RuntimeError)


def test_cancel_monitor_does_not_replay_missed_observations() -> None:
    async def scenario():
        observed, stop_requested = asyncio.Event(), asyncio.Event()
        calls = []

        class DelayedControl:
            async def observe_cancellation(self, job):
                calls.append(job["job_id"])
                if len(calls) == 1:
                    await asyncio.sleep(0.2)
                    # A completed or cancelled handler must get its scheduled
                    # stop callback before the monitor replays expired ticks.
                    asyncio.get_running_loop().call_soon(stop_requested.set)
                return False

        await _monitor_compute_job_cancellation(
            DelayedControl(), {"job_id": "delayed-observation"}, observed, stop_requested)
        assert stop_requested.is_set() and not observed.is_set()
        assert 1 <= len(calls) <= 2

    asyncio.run(scenario())
