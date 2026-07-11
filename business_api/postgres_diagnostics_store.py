"""Postgres diagnostics store and retention worker, composed by W-I later."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from .diagnostics_events import DiagnosticsEvent, sanitize_event


class PostgresDiagnosticsEventStore:
    def __init__(self, connection_factory: Callable[[], Awaitable[Any]]) -> None:
        self._connection_factory = connection_factory

    async def record(self, event: DiagnosticsEvent) -> DiagnosticsEvent:
        clean = sanitize_event(diagnostics_id=event.diagnostics_id, event_type=event.event_type, severity=event.severity, message=event.message, context=event.context, request_id=event.request_id, operation_id=event.operation_id, user_id=event.user_id, session_id=event.session_id)
        conn = await self._connection_factory()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("""insert into business_diagnostics_events (diagnostics_id,request_id,operation_id,user_id,session_id,event_type,severity,message,context,created_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", (clean.diagnostics_id, clean.request_id, clean.operation_id, clean.user_id, clean.session_id, clean.event_type, clean.severity, clean.message, clean.context, clean.created_at))
        return clean

    async def related(self, diagnostics_id: str, *, user_id: str = "", limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        conn = await self._connection_factory()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("""select e.diagnostics_id,e.event_type,e.severity,e.message,e.context,e.request_id,e.operation_id,e.user_id,e.session_id,e.created_at,m.audit_id,j.job_id,r.run_id from business_diagnostics_events e left join business_mutations m on m.diagnostics_id=e.diagnostics_id left join business_compute_jobs j on j.diagnostics_id=e.diagnostics_id left join file_import_runs r on r.run_id::text=e.context->>'run_id' where e.diagnostics_id=%s and (%s='' or e.user_id=%s) order by e.created_at desc limit %s offset %s""", (diagnostics_id, user_id, user_id, max(1, min(limit, 100)), max(0, offset)))
                return list(await cur.fetchall())

    async def audit_admin(self, *, diagnostics_id: str, actor_id: str, action: str, target: str, context: dict[str, Any] | None = None) -> DiagnosticsEvent:
        return await self.record(sanitize_event(diagnostics_id=diagnostics_id, event_type="security", severity="info", message=f"admin.{action}", user_id=actor_id, context={"audit_category": "admin", "target": target, **(context or {})}))


class DiagnosticsRetentionWorker:
    _lock = asyncio.Lock()

    def __init__(self, connection_factory: Callable[[], Awaitable[Any]]) -> None:
        self._connection_factory = connection_factory

    async def run(self, *, now: datetime | None = None, dry_run: bool = False) -> dict[str, Any]:
        async with self._lock:
            conn = await self._connection_factory()
            async with conn:
                async with conn.cursor() as cur:
                    if dry_run:
                        await cur.execute("select count(*) as deleted from business_diagnostics_events where created_at < %s - interval '180 days'", (now or datetime.now(UTC),))
                    else:
                        await cur.execute("select public.prune_business_diagnostics_events(%s) as deleted", (now or datetime.now(UTC),))
                    row = await cur.fetchone()
        return {"dry_run": dry_run, "deleted": int(row["deleted"] if isinstance(row, dict) else row[0])}
