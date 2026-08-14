"""Postgres diagnostics store and retention worker, composed by W-I later."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from .diagnostics_events import DiagnosticsEvent, sanitize_event
from .diagnostics_retention_scheduler import RetentionExecution, RetentionRunResult


class PostgresDiagnosticsEventStore:
    def __init__(self, connection_factory: Callable[[], Awaitable[Any]]) -> None:
        self._connection_factory = connection_factory

    async def record(self, event: DiagnosticsEvent) -> DiagnosticsEvent:
        clean = sanitize_event(diagnostics_id=event.diagnostics_id, event_type=event.event_type, severity=event.severity, message=event.message, context=event.context, request_id=event.request_id, operation_id=event.operation_id, user_id=event.user_id, session_id=event.session_id)
        conn = await self._connection_factory()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("""insert into business_diagnostics_events (diagnostics_id,request_id,operation_id,user_id,session_id,event_type,severity,message,context,created_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", (clean.diagnostics_id, clean.request_id, clean.operation_id, clean.user_id, clean.session_id, clean.event_type, clean.severity, clean.message, Jsonb(clean.context), clean.created_at))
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
                    if dry_run:
                        await cur.execute(
                            "select count(*) as deleted from business_change_events where created_at < %s",
                            ((now or datetime.now(UTC)) - timedelta(days=180),),
                        )
                    else:
                        await cur.execute(
                            "select public.prune_business_change_events(%s) as deleted",
                            ((now or datetime.now(UTC)) - timedelta(days=180),),
                        )
                    await cur.fetchone()
        return {"dry_run": dry_run, "deleted": int(row["deleted"] if isinstance(row, dict) else row[0])}

    async def run_locked(
        self,
        *,
        now: datetime,
        dry_run: bool,
        retention_days: int,
        advisory_lock_key: int,
        statement_timeout_ms: int,
    ) -> RetentionExecution:
        if retention_days != 180:
            raise ValueError("migration 021 retention boundary is fixed at 180 days")
        conn = await self._connection_factory()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select (
                        to_regclass('public.business_diagnostics_events') is not null
                        and to_regprocedure(
                            'public.prune_business_diagnostics_events(timestamp with time zone)'
                        ) is not null
                        and to_regclass('public.business_change_events') is not null
                        and to_regprocedure(
                            'public.prune_business_change_events(timestamp with time zone)'
                        ) is not null
                    ) as ready
                    """,
                    (),
                )
                readiness = await cur.fetchone()
                if not bool(_row_value(readiness, "ready", 0)):
                    return RetentionExecution(status="migration_not_ready")
                await cur.execute(
                    "select pg_try_advisory_lock(%s) as acquired",
                    (advisory_lock_key,),
                )
                lock_row = await cur.fetchone()
                if not bool(_row_value(lock_row, "acquired", 0)):
                    return RetentionExecution(status="concurrent_skip")
                try:
                    await cur.execute(
                        "select set_config('statement_timeout', %s, true)",
                        (f"{statement_timeout_ms}ms",),
                    )
                    if dry_run:
                        await cur.execute(
                            """
                            select count(*) as deleted
                            from business_diagnostics_events
                            where created_at < %s - interval '180 days'
                            """,
                            (now,),
                        )
                    else:
                        await cur.execute(
                            "select public.prune_business_diagnostics_events(%s) as deleted",
                            (now,),
                        )
                    row = await cur.fetchone()
                    deleted = int(_row_value(row, "deleted", 0) or 0)
                    if dry_run:
                        await cur.execute(
                            """
                            select count(*) as deleted
                            from business_change_events
                            where created_at < %s - interval '180 days'
                            """,
                            (now,),
                        )
                    else:
                        await cur.execute(
                            "select public.prune_business_change_events(%s) as deleted",
                            (now - timedelta(days=180),),
                        )
                    await cur.fetchone()
                    return RetentionExecution(status="succeeded", deleted=max(0, deleted))
                finally:
                    try:
                        await cur.execute(
                            "select pg_advisory_unlock(%s) as released",
                            (advisory_lock_key,),
                        )
                    except Exception:
                        pass

    async def record_scheduler_result(self, result: RetentionRunResult) -> None:
        severity = "error" if result.status == "failed" else "info"
        event = sanitize_event(
            diagnostics_id="",
            event_type="maintenance",
            severity=severity,
            message=f"diagnostics.retention.{result.status}",
            context=result.to_public_dict(),
        )
        await PostgresDiagnosticsEventStore(self._connection_factory).record(event)


def _row_value(row: Any, key: str, index: int) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    return row[index]
