"""Durable PostgreSQL change-event query and LISTEN/NOTIFY wake-up port."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from .models import ChangeEventItem, ChangeEventPage

ORG_SCOPE_KEY = "__org__"


def canonical_content_hash(payload: Any) -> str:
    """Hash exactly the JSON payload consumed by desktop cache verification."""
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_scope_key(scope_key: str) -> str:
    clean = str(scope_key or "").strip()
    return clean or ORG_SCOPE_KEY


class ChangeEventStore(Protocol):
    async def list_events(
        self,
        *,
        scope_key: str,
        after_event_id: int = 0,
        limit: int = 200,
    ) -> ChangeEventPage:
        """Return one durable event page in ascending sequence order."""

    async def latest_event_sequence(self, *, scope_key: str) -> int:
        """Return the current durable sequence for one scope."""

    async def wait_for_change(self, *, after_event_id: int, timeout: float) -> bool:
        """Wait for PostgreSQL NOTIFY (or a test-store equivalent)."""


class InMemoryChangeEventStore:
    def __init__(self, items: Sequence[ChangeEventItem] = ()) -> None:
        self.items = list(items)
        self._condition = asyncio.Condition()

    async def list_events(
        self,
        *,
        scope_key: str,
        after_event_id: int = 0,
        limit: int = 200,
    ) -> ChangeEventPage:
        scope = normalize_scope_key(scope_key)
        bounded = max(1, min(int(limit), 500))
        visible = [
            item
            for item in self.items
            if item.scope_key == scope and item.event_sequence > int(after_event_id)
        ]
        selected = visible[:bounded]
        return ChangeEventPage(
            scope_key=scope,
            items=selected,
            last_event_id=(selected[-1].event_sequence if selected else int(after_event_id)),
            has_more=len(visible) > bounded,
        )

    async def latest_event_sequence(self, *, scope_key: str) -> int:
        scope = normalize_scope_key(scope_key)
        return max(
            (item.event_sequence for item in self.items if item.scope_key == scope),
            default=0,
        )

    async def wait_for_change(self, *, after_event_id: int, timeout: float) -> bool:
        if max((item.event_sequence for item in self.items), default=0) > int(after_event_id):
            return True
        try:
            async with asyncio.timeout(max(0.01, float(timeout))):
                async with self._condition:
                    await self._condition.wait()
            return True
        except TimeoutError:
            return False


class PostgresChangeEventStore:
    def __init__(self, dsn: str) -> None:
        self._dsn = str(dsn or "").strip()

    async def list_events(
        self,
        *,
        scope_key: str,
        after_event_id: int = 0,
        limit: int = 200,
    ) -> ChangeEventPage:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        scope = normalize_scope_key(scope_key)
        bounded = max(1, min(int(limit), 500))
        async with await AsyncConnection.connect(self._dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select event_sequence,event_id,scope_key,audit_id,operation_id,
                           diagnostics_id,operation,entity_type,entity_id,field_key,
                           revision_scope,revision,actor_id,actor_display_name,
                           authoritative_result,content_hash,is_deleted,created_at
                    from business_change_events
                    where scope_key=%s and event_sequence>%s
                    order by event_sequence
                    limit %s
                    """,
                    (scope, max(0, int(after_event_id)), bounded + 1),
                )
                rows = [dict(row) for row in await cur.fetchall()]
        items = [_event_item(row) for row in rows[:bounded]]
        return ChangeEventPage(
            scope_key=scope,
            items=items,
            last_event_id=(items[-1].event_sequence if items else max(0, int(after_event_id))),
            has_more=len(rows) > bounded,
        )

    async def latest_event_sequence(self, *, scope_key: str) -> int:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        scope = normalize_scope_key(scope_key)
        async with await AsyncConnection.connect(self._dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select coalesce(max(event_sequence),0) as value "
                    "from business_change_events where scope_key=%s",
                    (scope,),
                )
                row = await cur.fetchone()
        return int((row or {}).get("value") or 0)

    async def wait_for_change(self, *, after_event_id: int, timeout: float) -> bool:
        """Use NOTIFY only as a wake-up; durable rows remain the source of truth."""
        from psycopg import AsyncConnection

        conn = await AsyncConnection.connect(self._dsn, autocommit=True)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("listen costflow_business_events")

            async def first_notification() -> bool:
                async for notification in conn.notifies():
                    try:
                        if int(notification.payload or 0) > int(after_event_id):
                            return True
                    except ValueError:
                        return True
                return False

            try:
                return bool(
                    await asyncio.wait_for(
                        first_notification(),
                        timeout=max(0.01, float(timeout)),
                    )
                )
            except TimeoutError:
                return False


async def sse_event_stream(
    store: ChangeEventStore,
    *,
    scope_key: str,
    after_event_id: int,
    heartbeat_seconds: float = 15.0,
) -> AsyncIterator[str]:
    """Yield replayable SSE frames; comments keep proxies and clients alive."""
    cursor = max(0, int(after_event_id))
    scope = normalize_scope_key(scope_key)
    while True:
        page = await store.list_events(
            scope_key=scope,
            after_event_id=cursor,
            limit=200,
        )
        for item in page.items:
            cursor = item.event_sequence
            payload = item.model_dump(mode="json")
            yield (
                f"id: {cursor}\n"
                "event: business-change\n"
                f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
            )
        if page.has_more:
            continue
        changed = await store.wait_for_change(
            after_event_id=cursor,
            timeout=heartbeat_seconds,
        )
        if not changed:
            yield ": heartbeat\n\n"


def _event_item(row: dict[str, Any]) -> ChangeEventItem:
    authoritative = row.get("authoritative_result")
    if isinstance(authoritative, str):
        authoritative = json.loads(authoritative or "{}")
    return ChangeEventItem(
        event_sequence=int(row.get("event_sequence") or 0),
        event_id=str(row.get("event_id") or ""),
        scope_key=normalize_scope_key(str(row.get("scope_key") or "")),
        audit_id=str(row.get("audit_id") or ""),
        operation_id=str(row.get("operation_id") or ""),
        diagnostics_id=str(row.get("diagnostics_id") or ""),
        operation=str(row.get("operation") or ""),
        entity_type=str(row.get("entity_type") or ""),
        entity_id=str(row.get("entity_id") or ""),
        field_key=str(row.get("field_key") or ""),
        revision_scope=str(row.get("revision_scope") or "row"),
        revision=int(row.get("revision") or 0),
        actor_id=str(row.get("actor_id") or ""),
        actor_display_name=str(row.get("actor_display_name") or ""),
        authoritative=dict(authoritative or {}),
        content_hash=str(row.get("content_hash") or ""),
        is_deleted=bool(row.get("is_deleted")),
        created_at=str(row.get("created_at") or ""),
    )


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return str(value)
