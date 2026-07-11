from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from business_api.diagnostics_events import sanitize_event
from business_api.postgres_diagnostics_store import (
    DiagnosticsRetentionWorker,
    PostgresDiagnosticsEventStore,
)


class Cursor:
    def __init__(self): self.calls=[]
    async def __aenter__(self): return self
    async def __aexit__(self,*_): pass
    async def execute(self, sql, params): self.calls.append((sql,params))
    async def fetchone(self): return {"deleted": 2}
    async def fetchall(self): return [{"diagnostics_id":"d1","audit_id":"a1","job_id":"j1","run_id":"r1"}]
class Conn:
    def __init__(self,c): self.c=c
    async def __aenter__(self): return self
    async def __aexit__(self,*_): pass
    def cursor(self): return self.c

def test_store_redacts_and_queries_parameterized():
    asyncio.run(_store_redacts_and_queries_parameterized())


async def _store_redacts_and_queries_parameterized():
    c = Cursor()
    store = PostgresDiagnosticsEventStore(lambda: _conn(c))
    event = await store.record(sanitize_event(diagnostics_id="d1", event_type="error", severity="error", message="x", context={"token": "secret"}))
    assert event.context["token"] == "[redacted]" and "%s" in c.calls[0][0]
    assert (await store.related("d1", user_id="u1"))[0]["audit_id"] == "a1"


def test_retention_dry_run_and_apply_use_function():
    asyncio.run(_retention())


async def _retention():
    c = Cursor()
    worker = DiagnosticsRetentionWorker(lambda: _conn(c))
    assert (await worker.run(now=datetime(2026, 1, 1, tzinfo=UTC), dry_run=True))["deleted"] == 2
    assert "count" in c.calls[0][0]
    assert (await worker.run(now=datetime(2026, 1, 1, tzinfo=UTC)))["deleted"] == 2
    assert "prune_business_diagnostics_events" in c.calls[1][0]


async def _conn(c):
    return Conn(c)
