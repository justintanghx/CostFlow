"""Durable PostgreSQL change-event query and LISTEN/NOTIFY wake-up port."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from anyio import CancelScope

from .event_delivery import DELIVERY_BATCH_SIZE, publish_event_batch
from .models import ChangeEventItem, ChangeEventPage
from .postgres_pool import AsyncPostgresPool

ORG_SCOPE_KEY = "__org__"


async def _run_cancellation_safe_db_operation[T](operation: Awaitable[T]) -> T:
    """Finish driver cleanup before propagating the caller's first cancellation."""
    operation_task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(operation_task)
    except asyncio.CancelledError:
        with CancelScope(shield=True):
            while not operation_task.done():
                try:
                    await asyncio.shield(operation_task)
                except asyncio.CancelledError:
                    continue
            if not operation_task.cancelled():
                try:
                    operation_task.result()
                except Exception:
                    pass
        raise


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


def projection_completion_payload(
    job: Mapping[str, Any],
    *,
    output_revision: int,
) -> dict[str, Any]:
    """Build the canonical durable payload for one projection completion."""

    def clean_values(value: Any) -> list[Any]:
        if isinstance(value, list):
            return list(value)
        if isinstance(value, tuple):
            return list(value)
        if isinstance(value, str):
            parsed = json.loads(value or "[]")
            return list(parsed) if isinstance(parsed, list) else []
        return []

    request_scope = job.get("request_scope")
    request_scope = dict(request_scope) if isinstance(request_scope, Mapping) else {}
    source_records = clean_values(request_scope.get("source_records"))

    payload = {
        "event_kind": "projection_job_completed",
        "job_id": str(job.get("job_id") or "").strip(),
        "job_type": str(job.get("job_type") or "").strip(),
        "status": "succeeded",
        "output_revision": int(output_revision),
        "source_key": str(job.get("source_key") or "").strip(),
        "source_batch_id": str(job.get("source_batch_id") or "").strip(),
        "cache_scopes": sorted(
            {
                str(scope or "").strip()
                for scope in clean_values(job.get("cache_scopes"))
                if str(scope or "").strip()
            }
        ),
        "project_ids": sorted(
            {
                str(project_id or "").strip()
                for project_id in clean_values(job.get("project_ids"))
                if str(project_id or "").strip()
            }
        ),
    }
    if (request_scope.get("scope_version") == 2 and request_scope.get("work_counts_version") == 1
            and request_scope.get("financial_scope_pending") is False):
        counts = {"write_project_count": len(payload["project_ids"])}
        comparisons = request_scope.get("comparison_project_ids")
        if isinstance(comparisons, (list, tuple)):
            counts["comparison_project_count"] = len({str(item).strip() for item in comparisons if str(item).strip()})
        if "financial_changed_leaf_rows" in request_scope:
            changed = request_scope["financial_changed_leaf_rows"]
            if type(changed) is not int or changed < 0:
                raise ValueError("projection financial change count is invalid")
            counts["financial_changed_leaf_rows"] = changed
        payload["work_counts"] = counts
    if "source_records" in request_scope:
        payload["source_records"] = sorted(
            (
                {
                    "source_key": str(item.get("source_key") or "").strip(),
                    "record_key": str(item.get("record_key") or "").strip(),
                }
                for item in source_records
                if isinstance(item, Mapping)
                and str(item.get("source_key") or "").strip()
                and str(item.get("record_key") or "").strip()
            ),
            key=lambda item: (item["source_key"], item["record_key"]),
        )
    return payload


def projection_completion_event_id(
    *,
    job_id: str,
    output_revision: int,
    scope_key: str,
) -> str:
    """Return the immutable event id shared by producer and evidence validator."""

    identity = json.dumps(
        [
            str(job_id or "").strip(),
            int(output_revision),
            str(scope_key or "").strip(),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return "projection-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def normalize_scope_key(scope_key: str) -> str:
    clean = str(scope_key or "").strip()
    return clean or ORG_SCOPE_KEY


class ChangeEventStore(Protocol):
    async def list_events(
        self,
        *,
        scope_key: str,
        scope_keys: Sequence[str] = (),
        after_event_id: int = 0,
        limit: int = 200,
    ) -> ChangeEventPage:
        """Return one durable event page in ascending sequence order."""

    async def latest_event_sequence(
        self, *, scope_key: str, scope_keys: Sequence[str] = ()
    ) -> int:
        """Return the current durable sequence for one scope."""

    async def wait_for_change(
        self,
        *,
        after_event_id: int,
        timeout: float,
        scope_keys: Sequence[str] = (),
    ) -> bool:
        """Wait for PostgreSQL NOTIFY (or a test-store equivalent)."""


class InMemoryChangeEventStore:
    def __init__(self, items: Sequence[ChangeEventItem] = ()) -> None:
        self.items = list(items)
        self._condition = asyncio.Condition()

    async def gap_is_outside_scope(self, *, after: int, before: int, scope_keys: Sequence[str]) -> bool:
        if not 0 < before - after - 1 <= 1000:
            return False
        missing = [item for item in self.items if after < item.event_sequence < before]
        return (len({item.event_sequence for item in missing}) == before - after - 1
                and all(item.scope_key not in scope_keys for item in missing))

    async def list_events(
        self,
        *,
        scope_key: str,
        scope_keys: Sequence[str] = (),
        after_event_id: int = 0,
        limit: int = 200,
    ) -> ChangeEventPage:
        scope = normalize_scope_key(scope_key)
        visible_scopes = _normalized_scope_keys(scope, scope_keys)
        bounded = max(1, min(int(limit), 500))
        visible = [
            item
            for item in self.items
            if item.scope_key in visible_scopes and item.event_sequence > int(after_event_id)
        ]
        selected = visible[:bounded]
        return ChangeEventPage(
            scope_key=scope,
            items=selected,
            last_event_id=(selected[-1].event_sequence if selected else int(after_event_id)),
            has_more=len(visible) > bounded,
        )

    async def latest_event_sequence(
        self, *, scope_key: str, scope_keys: Sequence[str] = ()
    ) -> int:
        scope = normalize_scope_key(scope_key)
        visible_scopes = _normalized_scope_keys(scope, scope_keys)
        return max(
            (item.event_sequence for item in self.items if item.scope_key in visible_scopes),
            default=0,
        )

    async def wait_for_change(
        self,
        *,
        after_event_id: int,
        timeout: float,
        scope_keys: Sequence[str] = (),
    ) -> bool:
        visible_scopes = _normalized_scope_keys(ORG_SCOPE_KEY, scope_keys)
        if max(
            (item.event_sequence for item in self.items if item.scope_key in visible_scopes),
            default=0,
        ) > int(after_event_id):
            return True
        try:
            async with asyncio.timeout(max(0.01, float(timeout))):
                async with self._condition:
                    await self._condition.wait()
            return True
        except TimeoutError:
            return False


class PostgresChangeEventStore:
    def __init__(self, dsn: str, *, connection_pool: AsyncPostgresPool | None = None) -> None:
        self._dsn = str(dsn or "").strip()
        self._pool = connection_pool or AsyncPostgresPool(self._dsn)

    async def gap_is_outside_scope(self, *, after: int, before: int, scope_keys: Sequence[str]) -> bool:
        """Prove a bounded global sequence gap contains only other scopes.

        Retention holes, rolled-back/uncommitted sequence allocations and any
        visible event prevent this proof and retain normal client reconciliation.
        """
        if not 0 < before - after - 1 <= 1000:
            return False

        async def query():
            await publish_event_batch(self._pool)
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """select count(*) as total,count(*) filter(where scope_key=any(%s)) as visible
                        from business_change_events where delivery_sequence>%s and delivery_sequence<%s""",
                        (list(scope_keys), after, before),
                    )
                    return dict(await cur.fetchone() or {})

        row = await _run_cancellation_safe_db_operation(query())
        return row.get("total") == before - after - 1 and row.get("visible") == 0

    async def list_events(
        self,
        *,
        scope_key: str,
        scope_keys: Sequence[str] = (),
        after_event_id: int = 0,
        limit: int = 200,
    ) -> ChangeEventPage:
        scope = normalize_scope_key(scope_key)
        visible_scopes = _normalized_scope_keys(scope, scope_keys)
        bounded = max(1, min(int(limit), 500))

        async def query() -> tuple[list[dict[str, Any]], bool]:
            published = await publish_event_batch(self._pool)
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        select events.delivery_sequence as event_sequence,events.previous_scope_sequence,events.event_id,events.scope_key,
                               events.audit_id,events.operation_id,events.diagnostics_id,
                               coalesce(mutation.client_mutation_id,'') as client_mutation_id,
                               events.operation,events.entity_type,events.entity_id,
                               events.field_key,events.revision_scope,events.revision,
                               events.actor_id,events.actor_display_name,
                               events.authoritative_result,events.content_hash,
                               events.is_deleted,events.created_at
                        from business_change_events events
                        left join business_mutations mutation
                          on mutation.audit_id=events.audit_id
                        where events.scope_key=any(%s) and events.delivery_sequence>%s
                        order by events.delivery_sequence
                        limit %s
                        """,
                        (list(visible_scopes), max(0, int(after_event_id)), bounded + 1),
                    )
                    return [dict(row) for row in await cur.fetchall()], published == DELIVERY_BATCH_SIZE

        rows, delivery_pending = await _run_cancellation_safe_db_operation(query())
        items = [_event_item(row) for row in rows[:bounded]]
        return ChangeEventPage(
            scope_key=scope,
            items=items,
            last_event_id=(items[-1].event_sequence if items else max(0, int(after_event_id))),
            has_more=len(rows) > bounded or delivery_pending,
        )

    async def latest_event_sequence(
        self, *, scope_key: str, scope_keys: Sequence[str] = ()
    ) -> int:
        scope = normalize_scope_key(scope_key)
        visible_scopes = _normalized_scope_keys(scope, scope_keys)

        async def query() -> Mapping[str, Any] | None:
            await publish_event_batch(self._pool)
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "select coalesce(max(delivery_sequence),0) as value "
                        "from business_change_events where scope_key=any(%s)",
                        (list(visible_scopes),),
                    )
                    return await cur.fetchone()

        row = await _run_cancellation_safe_db_operation(query())
        return int((row or {}).get("value") or 0)

    async def wait_for_change(
        self,
        *,
        after_event_id: int,
        timeout: float,
        scope_keys: Sequence[str] = (),
    ) -> bool:
        """Use NOTIFY only as a wake-up; durable rows remain the source of truth."""
        del scope_keys

        stop_requested = asyncio.Event()

        async def bounded_wait() -> bool:
            # LISTEN is a long-lived wait.  It must not occupy the bounded pool
            # shared by manifests, sessions, and mutations for the whole SSE
            # heartbeat window.
            connection_factory = getattr(
                self._pool,
                "dedicated_connection",
                self._pool.connection,
            )
            async with connection_factory() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("listen costflow_business_events")
                await conn.commit()
                loop = asyncio.get_running_loop()
                deadline = loop.time() + max(0.01, float(timeout))
                while (
                    not stop_requested.is_set()
                    and (remaining := deadline - loop.time()) > 0
                ):
                    notifications = tuple(
                        [
                            notification
                            async for notification in conn.notifies(
                                timeout=min(0.5, remaining),
                                stop_after=1,
                            )
                        ]
                    )
                    # NOTIFY contains a source allocation, not a delivered
                    # cursor. Even a lower number can be a later commit.
                    if notifications:
                        return True
                return False

        wait_task = asyncio.create_task(bounded_wait())
        try:
            return bool(await asyncio.shield(wait_task))
        except asyncio.CancelledError:
            stop_requested.set()
            with CancelScope(shield=True):
                while not wait_task.done():
                    try:
                        await asyncio.shield(wait_task)
                    except asyncio.CancelledError:
                        continue
                if not wait_task.cancelled():
                    try:
                        wait_task.result()
                    except Exception:
                        pass
            raise


def _scope_flow_receipts(authoritative, scope, authorized_project_ids):
    """Organization receipts contain totals outside a project subscriber's scope."""
    prepared = authoritative.get("source_flow_prepared")
    if isinstance(prepared, dict):
        selected = set(prepared.get("project_ids") or ())
        if ((scope == ORG_SCOPE_KEY and not selected.issubset(authorized_project_ids))
                or (scope != ORG_SCOPE_KEY and (prepared.get("scope_key") != scope or selected - {scope}))):
            authoritative = {**authoritative, "source_flow_prepared": None}
    source_delta = authoritative.get("source_flow_delta")
    if isinstance(source_delta, dict):
        kept = []
        for patch in source_delta.get("patches", []):
            selected = patch["target_context"]["payload_metadata"]["presentation"]["metadata"]["scope_status_summary"]["scope"]["authorized_project_ids"]
            if scope == ORG_SCOPE_KEY:
                if not set(selected).issubset(authorized_project_ids):
                    continue
            elif patch.get("scope_key") != scope or set(selected) - {scope}:
                continue
            kept.append(patch)
        authoritative = {**authoritative, "source_flow_delta": {**source_delta, "patches": kept}}
    delta = authoritative.get("committed_delta")
    if not isinstance(delta, dict):
        return authoritative
    projects = {}
    for project, item in delta.get("projects", {}).items():
        patches = item.get("flow_scope_patches")
        if not patches:
            projects[project] = item
            continue
        kept = []
        for patch in patches:
            if patch.get("scope_key") == ORG_SCOPE_KEY:
                selected = patch["target_context"]["payload_metadata"]["presentation"]["metadata"]["scope_status_summary"]["scope"]["authorized_project_ids"]
                if scope != ORG_SCOPE_KEY or not set(selected).issubset(authorized_project_ids):
                    continue
            kept.append(patch)
        updated = {key: value for key, value in item.items() if key != "flow_scope_patches"}
        if kept:
            updated["flow_scope_patches"] = kept
        projects[project] = updated
    return {**authoritative, "committed_delta": {**delta, "projects": projects}}


async def sse_event_stream(
    store: ChangeEventStore,
    *,
    scope_key: str,
    authorized_project_ids: Sequence[str] = (),
    after_event_id: int,
    through_event_id: int | None = None,
    heartbeat_seconds: float = 15.0,
    event_enricher: Callable[[ChangeEventItem], Awaitable[Mapping[str, Any]]] | None = None,
    authorization_check: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """Yield replayable SSE frames; comments keep proxies and clients alive."""
    cursor = max(0, int(after_event_id))
    scope = normalize_scope_key(scope_key)
    scope_keys = (
        _normalized_scope_keys(scope, (ORG_SCOPE_KEY, *authorized_project_ids))
        if scope == ORG_SCOPE_KEY
        else _normalized_scope_keys(scope, (scope, ORG_SCOPE_KEY))
    )
    while True:
        if authorization_check is not None and not await authorization_check():
            return
        page = await store.list_events(
            scope_key=scope,
            scope_keys=scope_keys,
            after_event_id=cursor,
            limit=200,
        )
        # Finite replay is one response. Authorize each bounded network write
        # immediately before yielding it, including the final partial page.
        frames = []
        frame_size = 0
        reached_end = False
        for item in page.items:
            if through_event_id is not None and item.event_sequence > through_event_id:
                reached_end = True
                break
            previous = cursor
            cursor = item.event_sequence
            payload = item.model_dump(mode="json")
            prove_gap = getattr(store, "gap_is_outside_scope", None)
            if (cursor > previous + 1 and callable(prove_gap)
                    and await prove_gap(after=previous, before=cursor, scope_keys=scope_keys)):
                payload["previous_visible_sequence"] = previous
            payload["sequence"] = payload.pop("event_sequence")
            payload["event_type"] = "business-change"
            payload["payload"] = _scope_flow_receipts(payload.pop("authoritative"), scope, authorized_project_ids)
            if payload["payload"] != item.authoritative:
                from .postgres_repository import _authoritative_content_hash

                payload["content_hash"] = _authoritative_content_hash(payload["payload"])
            if event_enricher is not None:
                enriched = dict(await event_enricher(item))
                if enriched:
                    payload["payload"] = {**payload["payload"], **enriched}
            payload["previous_content_hash"] = ""
            frame = (
                f"id: {cursor}\n"
                "event: business-change\n"
                f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
            )
            if through_event_id is not None:
                frames.append(frame)
                frame_size += len(frame.encode("utf-8"))
                if frame_size < 256 * 1024:
                    continue
                frame = "".join(frames)
                frames.clear()
                frame_size = 0
            if authorization_check is not None and not await authorization_check():
                return
            yield frame
        if frames:
            if authorization_check is not None and not await authorization_check():
                return
            yield "".join(frames)
        if through_event_id is not None and (reached_end or cursor >= through_event_id or not page.has_more):
            return
        if page.has_more:
            continue
        changed = await store.wait_for_change(
            after_event_id=cursor,
            timeout=heartbeat_seconds,
            scope_keys=scope_keys,
        )
        if not changed:
            if authorization_check is not None and not await authorization_check():
                return
            yield ": heartbeat\n\n"


def _event_item(row: dict[str, Any]) -> ChangeEventItem:
    authoritative = row.get("authoritative_result")
    if isinstance(authoritative, str):
        authoritative = json.loads(authoritative or "{}")
    return ChangeEventItem(
        event_sequence=int(row.get("event_sequence") or 0),
        previous_scope_sequence=row.get("previous_scope_sequence"),
        event_id=str(row.get("event_id") or ""),
        scope_key=normalize_scope_key(str(row.get("scope_key") or "")),
        audit_id=str(row.get("audit_id") or ""),
        operation_id=str(row.get("operation_id") or ""),
        diagnostics_id=str(row.get("diagnostics_id") or ""),
        client_mutation_id=str(row.get("client_mutation_id") or ""),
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


def _normalized_scope_keys(scope_key: str, scope_keys: Sequence[str]) -> tuple[str, ...]:
    values = tuple(
        dict.fromkeys(
            normalize_scope_key(value)
            for value in scope_keys
            if str(value or "").strip()
        )
    )
    return values or (normalize_scope_key(scope_key),)


def _json_default(value: Any) -> Any:
    from costflow.services.flow_column_values import FlowColumnValues, flow_json_default

    if isinstance(value, FlowColumnValues):
        return flow_json_default(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return str(value)
