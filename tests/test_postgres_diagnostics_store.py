from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from psycopg.types.json import Jsonb

from business_api.diagnostics_events import sanitize_event
from business_api.diagnostics_retention_scheduler import RetentionRunResult
from business_api.postgres_diagnostics_store import (
    DiagnosticsRetentionWorker,
    PostgresDiagnosticsEventStore,
)


class Cursor:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def execute(self, sql, params):
        self.calls.append((sql, params))

    async def fetchone(self):
        return {"deleted": 2}

    async def fetchall(self):
        return [{"diagnostics_id": "d1", "audit_id": "a1", "job_id": "j1", "run_id": "r1"}]


class Conn:
    def __init__(self, c):
        self.c = c

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    def cursor(self):
        return self.c


def test_store_redacts_and_queries_parameterized():
    asyncio.run(_store_redacts_and_queries_parameterized())


async def _store_redacts_and_queries_parameterized():
    c = Cursor()
    store = PostgresDiagnosticsEventStore(lambda: _conn(c))
    event = await store.record(
        sanitize_event(
            diagnostics_id="d1",
            event_type="error",
            severity="error",
            message="x",
            context={"token": "secret"},
        )
    )
    assert event.context["token"] == "[redacted]" and "%s" in c.calls[0][0]
    context_param = c.calls[0][1][8]
    assert isinstance(context_param, Jsonb)
    assert context_param.obj == {"token": "[redacted]"}
    assert (await store.related("d1", user_id="u1"))[0]["audit_id"] == "a1"


def test_retention_dry_run_and_apply_use_function():
    asyncio.run(_retention())


async def _retention():
    c = Cursor()
    worker = DiagnosticsRetentionWorker(lambda: _conn(c))
    assert (await worker.run(now=datetime(2026, 1, 1, tzinfo=UTC), dry_run=True))["deleted"] == 2
    assert "count" in c.calls[0][0]
    assert (await worker.run(now=datetime(2026, 1, 1, tzinfo=UTC)))["deleted"] == 2
    sql = [call[0] for call in c.calls]
    assert sum("prune_business_diagnostics_events" in item for item in sql) == 1
    assert sum("prune_business_change_events" in item for item in sql) == 1


async def _conn(c):
    return Conn(c)


class LockedCursor:
    def __init__(self, *, ready=True, acquired=True, deleted=3):
        self.ready = ready
        self.acquired = acquired
        self.deleted = deleted
        self.calls = []
        self.last_sql = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def execute(self, sql, params):
        self.last_sql = sql
        self.calls.append((sql, params))

    async def fetchone(self):
        lowered = self.last_sql.lower()
        if "to_regclass" in lowered:
            return {"ready": self.ready}
        if "pg_try_advisory_lock" in lowered:
            return {"acquired": self.acquired}
        if "pg_advisory_unlock" in lowered:
            return {"released": True}
        return {"deleted": self.deleted}


def test_locked_retention_checks_migration_takes_one_lock_and_calls_prune_once():
    asyncio.run(_locked_retention_apply())


async def _locked_retention_apply():
    cursor = LockedCursor(deleted=4)
    worker = DiagnosticsRetentionWorker(lambda: _conn(cursor))
    now = datetime(2026, 7, 11, tzinfo=UTC)

    result = await worker.run_locked(
        now=now,
        dry_run=False,
        retention_days=180,
        advisory_lock_key=1234,
        statement_timeout_ms=55_000,
    )

    assert result.status == "succeeded"
    assert result.deleted == 4
    sql = [call[0].lower() for call in cursor.calls]
    assert sum("pg_try_advisory_lock" in item for item in sql) == 1
    assert sum("select public.prune_business_diagnostics_events" in item for item in sql) == 1
    assert sum("select public.prune_business_change_events" in item for item in sql) == 1
    assert sum("pg_advisory_unlock" in item for item in sql) == 1
    assert sum("set_config" in item and "statement_timeout" in item for item in sql) == 1
    prune_call = next(
        call
        for call in cursor.calls
        if "select public.prune_business_diagnostics_events" in call[0]
    )
    assert prune_call[1] == (now,)
    change_prune_call = next(
        call for call in cursor.calls if "select public.prune_business_change_events" in call[0]
    )
    assert change_prune_call[1] == (now - timedelta(days=180),)


def test_locked_retention_concurrent_skip_never_calls_prune():
    asyncio.run(_locked_retention_concurrent_skip())


async def _locked_retention_concurrent_skip():
    cursor = LockedCursor(acquired=False)
    worker = DiagnosticsRetentionWorker(lambda: _conn(cursor))

    result = await worker.run_locked(
        now=datetime(2026, 7, 11, tzinfo=UTC),
        dry_run=False,
        retention_days=180,
        advisory_lock_key=1234,
        statement_timeout_ms=55_000,
    )

    assert result.status == "concurrent_skip"
    assert not any(
        "select public.prune_business_diagnostics_events" in call[0] for call in cursor.calls
    )


def test_locked_retention_dry_run_uses_strict_180_day_boundary_without_delete():
    asyncio.run(_locked_retention_dry_run_boundary())


async def _locked_retention_dry_run_boundary():
    cursor = LockedCursor(deleted=2)
    worker = DiagnosticsRetentionWorker(lambda: _conn(cursor))

    result = await worker.run_locked(
        now=datetime(2026, 7, 11, tzinfo=UTC),
        dry_run=True,
        retention_days=180,
        advisory_lock_key=1234,
        statement_timeout_ms=55_000,
    )

    assert result.status == "succeeded"
    count_sql = next(call[0].lower() for call in cursor.calls if "count(*)" in call[0].lower())
    assert "created_at < %s - interval '180 days'" in count_sql
    assert "prune_business_diagnostics_events" not in count_sql
    assert not any("select public.prune_business_change_events" in call[0] for call in cursor.calls)


def test_locked_retention_fails_closed_when_migration_021_is_not_ready():
    asyncio.run(_locked_retention_migration_not_ready())


async def _locked_retention_migration_not_ready():
    cursor = LockedCursor(ready=False)
    worker = DiagnosticsRetentionWorker(lambda: _conn(cursor))

    result = await worker.run_locked(
        now=datetime(2026, 7, 11, tzinfo=UTC),
        dry_run=False,
        retention_days=180,
        advisory_lock_key=1234,
        statement_timeout_ms=55_000,
    )

    assert result.status == "migration_not_ready"
    assert not any("pg_try_advisory_lock" in call[0] for call in cursor.calls)


def test_scheduler_result_audit_uses_fixed_sanitized_fields():
    asyncio.run(_scheduler_result_audit())


async def _scheduler_result_audit():
    cursor = Cursor()
    worker = DiagnosticsRetentionWorker(lambda: _conn(cursor))
    now = datetime(2026, 7, 11, tzinfo=UTC)
    result = RetentionRunResult(
        status="failed",
        deleted=0,
        retention_days=180,
        dry_run=False,
        started_at=now,
        finished_at=now,
        next_run_at=now,
        error_code="retention_execution_failed",
    )

    await worker.record_scheduler_result(result)

    insert_call = cursor.calls[-1]
    assert "insert into business_diagnostics_events" in insert_call[0]
    context_param = insert_call[1][8]
    assert isinstance(context_param, Jsonb)
    assert context_param.obj["error_code"] == "retention_execution_failed"
    rendered = str(context_param.obj).lower()
    assert "password" not in rendered
    assert "postgresql://" not in rendered
