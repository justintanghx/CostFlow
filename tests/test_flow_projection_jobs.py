from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from business_api.flow_projection_jobs import (
    FlowProjectionResult,
    claim_flow_job,
    complete_flow_job,
    fail_flow_job,
    lock_running_flow_job,
    rebuild_flow_projection,
    run_flow_projection_jobs,
)
from business_api.jobs import execute_compute_job
from tests.test_additional_compute_jobs import _unit_dependency_guard  # noqa: F401


class _Cursor:
    def __init__(self, fetches: list[dict[str, Any] | None] | None = None) -> None:
        self.fetches = list(fetches or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.fetches.pop(0) if self.fetches else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return []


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


def _job(**overrides: Any) -> dict[str, Any]:
    return {
        "job_id": "job-1",
        "job_type": "rebuild_split_rows",
        "lease_token": "lease-1",
        "attempts": 1,
        "max_attempts": 3,
        "source_key": "speed_lark",
        "source_batch_id": "batch-1",
        **overrides,
    }


def test_real_projection_persists_leaf_derived_counts_and_output_revision() -> None:
    cursor = _Cursor(
        [
            {"revision": 4},
            {"detail_rows": 3, "rollup_rows": 2},
        ]
    )

    result = asyncio.run(rebuild_flow_projection(cursor, _job()))

    assert result == FlowProjectionResult(output_revision=5, detail_rows=3, rollup_rows=2)
    sql = "\n".join(call[0].lower() for call in cursor.calls)
    assert "business_flow_projection_leaf_rows" in sql
    assert "count(distinct (source_key,record_key))" in sql
    assert "business_flow_projection_rows" not in sql
    assert "business_flow_projection_rollups" not in sql
    assert "insert into business_flow_projection_outputs" in sql
    assert "business_projection_revisions" in sql


def test_record_scoped_projection_never_treats_empty_source_key_as_full_rebuild() -> None:
    cursor = _Cursor(
        [
            {"revision": 4},
            {"detail_rows": 2, "rollup_rows": 2},
        ]
    )
    job = _job(
        source_key="",
        operation_id="operation-1",
        project_ids=["direct-project"],
        request_scope={
            "source_records": [
                {"source_key": "speed_lark", "record_key": "speed:1"},
                {"source_key": "ramp", "record_key": "ramp:2"},
            ]
        },
    )

    result = asyncio.run(rebuild_flow_projection(cursor, job))

    assert result.output_revision == 5
    scoped_calls = [
        (sql.lower(), params)
        for sql, params in cursor.calls
        if "from source_transactions source" in sql.lower()
        or "delete from business_flow_projection_leaf_rows" in sql.lower()
    ]
    assert scoped_calls
    assert all("unnest(%s::text[], %s::text[])" in sql for sql, _params in scoped_calls)
    assert all(
        params[:2] == (["ramp", "speed_lark"], ["ramp:2", "speed:1"])
        for _sql, params in scoped_calls
    )
    downstream_update = next(
        call for call in cursor.calls if "update business_compute_jobs" in call[0].lower()
    )
    assert "status not in ('succeeded','cancelled','dead')" in downstream_update[0].lower()
    assert downstream_update[1] == ('["direct-project"]', "operation-1")


def test_explicit_empty_record_scope_is_a_noop_not_a_full_rebuild() -> None:
    cursor = _Cursor(
        [
            {"revision": 4},
            {"detail_rows": 3, "rollup_rows": 2, "leaf_rows": 6},
        ]
    )

    result = asyncio.run(
        rebuild_flow_projection(
            cursor,
            _job(source_key="", request_scope={"source_records": []}),
        )
    )

    assert result == FlowProjectionResult(
        output_revision=4,
        detail_rows=3,
        rollup_rows=2,
        leaf_rows=6,
    )
    sql = "\n".join(call[0].lower() for call in cursor.calls)
    assert "delete from business_flow_projection_rows" not in sql
    assert "from source_transactions source" not in sql
    assert "insert into business_flow_projection_outputs" not in sql


@pytest.mark.parametrize("scope_kind", ["global-local", "global-other", "scoped", "untyped"])
def test_only_a_validated_local_global_guard_reserves_before_recognition(monkeypatch, scope_kind):
    from business_api import flow_projection_jobs
    from business_api.dependency_scopes import DependencyScope, ScopeGuard

    scope = DependencyScope(org_id="other" if scope_kind == "global-other" else "local",
                            global_write=scope_kind.startswith("global"))
    guard = ScopeGuard(scope, (("global", 0),), 1, 0) if scope_kind != "untyped" else object()
    validated = []
    projected = []

    async def lock(cur, job):
        job["_dependency_guard"] = guard
        return guard

    async def validate(cur, actual):
        assert actual is guard
        validated.append(len(cur.calls))

    async def project(cur, *, source_key, output_revision, job):
        counter_locked = any("projection_key='flow' for update" in sql for sql, _ in cur.calls)
        projected.append((output_revision, counter_locked, len(validated)))
        return 0

    monkeypatch.setattr(flow_projection_jobs, "lock_projection_scope", lock)
    monkeypatch.setattr(flow_projection_jobs, "validate_projection_scope", validate)
    monkeypatch.setattr(flow_projection_jobs, "rebuild_flow_leaf_projection", project)
    baseline = [{"missing_leaf_count": 0}] if scope_kind != "untyped" else []
    cursor = _Cursor([*baseline, {"revision": 4}, {"detail_rows": 0, "rollup_rows": 0}])
    result = asyncio.run(rebuild_flow_projection(cursor, _job()))
    assert result.output_revision == 5
    if scope_kind == "global-local":
        assert projected == [(5, True, 1)]
        assert not any("update business_flow_projection_leaf_rows" in sql for sql, _ in cursor.calls)
    else:
        assert projected == [(0, False, 0)]
        assert any("update business_flow_projection_leaf_rows" in sql for sql, _ in cursor.calls)


def test_global_flow_guard_failure_precedes_counter_reservation(monkeypatch):
    from business_api import flow_projection_jobs
    from business_api.dependency_scopes import DependencyScope, ScopeGuard

    guard = ScopeGuard(DependencyScope(global_write=True), (("global", 0),), 1, 0)

    async def lock(cur, job):
        job["_dependency_guard"] = guard
        return guard

    async def validate(cur, actual):
        assert actual is guard
        raise RuntimeError("invalid global guard")

    monkeypatch.setattr(flow_projection_jobs, "lock_projection_scope", lock)
    monkeypatch.setattr(flow_projection_jobs, "validate_projection_scope", validate)
    cursor = _Cursor([{"missing_leaf_count": 0}])
    with pytest.raises(RuntimeError, match="invalid global guard"):
        asyncio.run(rebuild_flow_projection(cursor, _job()))
    assert not any("business_projection_revisions" in sql for sql, _ in cursor.calls)
    assert not any(sql.lower().startswith(("insert ", "update ", "delete ", "copy "))
                   for sql, _ in cursor.calls), "baseline reads must not mutate before guard validation"


def test_success_requires_persisted_output_revision() -> None:
    cursor = _Cursor([None])

    with pytest.raises(RuntimeError, match="persisted projection output"):
        asyncio.run(
            complete_flow_job(
                cursor,
                _job(),
                FlowProjectionResult(output_revision=7, detail_rows=1, rollup_rows=1),
            )
        )

    assert all("status='succeeded'" not in sql.lower() for sql, _params in cursor.calls)


@pytest.mark.parametrize(
    ("attempts", "expected_status"),
    [(1, "failed"), (3, "dead")],
)
def test_failure_retries_with_not_before_then_dead_letters(
    attempts: int, expected_status: str
) -> None:
    cursor = _Cursor()
    asyncio.run(
        fail_flow_job(
            cursor,
            _job(attempts=attempts),
            RuntimeError("projection exploded"),
            retry_delay_seconds=17,
        )
    )

    sql, params = cursor.calls[-1]
    assert f"status='{expected_status}'" in sql.lower()
    assert "not_before" in sql.lower()
    assert "projection exploded" in params


def test_runner_rolls_back_projection_before_recording_failure() -> None:
    cursor = _Cursor([_job(), {"running": 1}, _job(status="running")])
    connection = _Connection(cursor)

    async def broken_projection(_cursor, _job_row):
        raise RuntimeError("domain write failed")

    result = asyncio.run(
        run_flow_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            projection=broken_projection,
        )
    )

    assert connection.rollbacks == 1
    assert result.items[0].status == "failed"
    assert any("status='failed'" in sql.lower() for sql, _params in cursor.calls)


def test_runner_succeeds_only_with_real_projection_output_revision() -> None:
    cursor = _Cursor(
        [
            _job(),
            {"job_id": "job-1"},
            _job(status="running"),
            {"revision": 4},
            {"detail_rows": 3, "rollup_rows": 2},
            {"output_revision": 5},
        ]
    )
    connection = _Connection(cursor)

    result = asyncio.run(
        run_flow_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
        )
    )

    assert result.completed == 1
    assert result.failed == 0
    assert result.items[0].status == "succeeded"
    assert result.items[0].output_revision == 5
    assert connection.rollbacks == 0
    assert connection.commits == 3
    success_sql = next(sql for sql, _params in cursor.calls if "status='succeeded'" in sql)
    assert "output_revision" in success_sql


def test_claim_is_skip_locked_and_reclaims_expired_lease_exclusively() -> None:
    first = _Cursor([_job(lease_token="lease-a")])
    second = _Cursor([None])
    first_result = asyncio.run(
        claim_flow_job(
            first,
            worker_id="worker-a",
        )
    )
    second_result = asyncio.run(
        claim_flow_job(
            second,
            worker_id="worker-b",
        )
    )

    claim_sql = first.calls[0][0].lower()
    assert "for update skip locked" in claim_sql
    assert "lease_expires_at < now()" in claim_sql
    assert "not_before <= now()" in claim_sql
    assert "heartbeat_at=now()" in claim_sql
    assert "attempts=job.attempts+1" in claim_sql
    assert first_result is not None
    assert second_result is None


class _SharedJobLock:
    def __init__(self) -> None:
        self.now = 0
        self.locked_by = ""
        self.job = _job(status="running", lease_expires_at=5)


class _LockingCursor:
    def __init__(self, state: _SharedJobLock, owner: str) -> None:
        self.state = state
        self.owner = owner
        self.pending: dict[str, Any] | None = None
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.lower().split())
        if normalized.startswith("select job_id") and "for update" in normalized:
            job_id, lease_token = params
            if (
                self.state.job["job_id"] == job_id
                and self.state.job["lease_token"] == lease_token
                and self.state.job["status"] == "running"
                and not self.state.locked_by
            ):
                self.pending = dict(self.state.job)
            else:
                self.pending = None
            return
        if normalized.startswith("with candidate"):
            _job_type, worker_id, lease_token, lease_seconds = params
            expired = self.state.job["lease_expires_at"] < self.state.now
            if not expired:
                self.pending = None
                return
            self.state.job.update(
                status="leased",
                lease_owner=worker_id,
                lease_token=lease_token,
                lease_expires_at=self.state.now + lease_seconds,
                attempts=int(self.state.job["attempts"]) + 1,
            )
            self.pending = dict(self.state.job)
            return
        if normalized.startswith("update business_compute_jobs set heartbeat_at=now()"):
            lease_seconds, job_id, lease_token = params
            if (
                self.state.job["job_id"] == job_id
                and self.state.job["lease_token"] == lease_token
                and self.state.job["status"] == "running"
            ):
                self.state.job["lease_expires_at"] = self.state.now + lease_seconds
                self.pending = {
                    "status": "running",
                    "cancel_requested_at": None,
                    "lease_token": lease_token,
                }
            else:
                self.pending = None
            return
        raise AssertionError(f"unexpected SQL in lock fake: {normalized}")

    async def fetchone(self) -> dict[str, Any] | None:
        return self.pending

    def rollback(self) -> None:
        if self.state.locked_by == self.owner:
            self.state.locked_by = ""


class _LockConnection:
    def __init__(self, cursor: _LockingCursor) -> None:
        self._cursor = cursor

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args) -> None:
        return None

    def cursor(self):
        return _CursorContext(self._cursor)

    async def commit(self) -> None:
        return None


class _LockPool:
    def __init__(self, connection: _LockConnection) -> None:
        self._connection = connection

    async def acquire(self) -> _LockConnection:
        return self._connection


def test_active_projection_row_lock_blocks_expired_reclaim_until_crash_rollback() -> None:
    from business_api.job_control import PostgresJobRuntimeControl

    state = _SharedJobLock()
    state.now = 10
    active = _LockingCursor(state, "connection-a")
    contender = _LockingCursor(state, "connection-b")
    control = PostgresJobRuntimeControl(_LockPool(_LockConnection(active)), lease_seconds=5)

    observed = asyncio.run(control.observe_cancellation(state.job))
    while_heartbeat_active = asyncio.run(
        claim_flow_job(contender, worker_id="worker-b", lease_seconds=5)
    )
    state.now = 16
    after_monitor_crash_and_expiry = asyncio.run(
        claim_flow_job(contender, worker_id="worker-b", lease_seconds=5)
    )

    assert observed is False
    assert while_heartbeat_active is None
    assert after_monitor_crash_and_expiry is not None
    assert after_monitor_crash_and_expiry["status"] == "leased"
    assert after_monitor_crash_and_expiry["attempts"] == 2


def test_active_projection_lease_check_does_not_hold_a_row_lock() -> None:
    cursor = _Cursor([_job(status="running")])

    locked = asyncio.run(lock_running_flow_job(cursor, _job(status="running")))

    assert locked["job_id"] == "job-1"
    sql = cursor.calls[0][0].lower()
    assert "for update" not in sql
    assert "cancel_requested_at is null" in sql


def test_legacy_query_time_executor_cannot_report_fake_success() -> None:
    result = execute_compute_job("recalculate_project_rollups")

    assert result.status == "failed"
    assert "no persisted-output executor" in result.detail


def test_migration_019_defines_durable_states_and_projection_outputs() -> None:
    sql = Path("business_api/sql/019_flow_projection_jobs.sql").read_text(encoding="utf-8").lower()

    for column in (
        "lease_owner",
        "lease_token",
        "lease_expires_at",
        "heartbeat_at",
        "not_before",
        "max_attempts",
        "output_revision",
    ):
        assert f"add column if not exists {column}" in sql
    assert "business_flow_projection_rows" in sql
    assert "business_flow_projection_rollups" in sql
    assert "business_flow_projection_outputs" in sql
    assert "revoke all privileges" in sql
    assert "from %i" in sql
