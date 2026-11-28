"""Native approvals use the existing per-source configuration, claim and worker."""

import asyncio
from datetime import UTC, datetime, time
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .api_source_nightly_schedule import require_original_import_config_authority
from .api_source_nightly_worker import ApiSourceNightlyWorker, SourceRetryableError
from .api_source_staging import digest
from .lark_provider import LarkSettings
from .native_approval_instances import capture_page
from .source_refresh_router import NativeApprovalPage


async def process_window_page(repo, user, session, period, check_actor, *, scheduled_claim=None):
    from psycopg.types.json import Jsonb

    settings = LarkSettings.from_env()
    if settings.org_id != user.org_id:
        raise ValueError("native_approval_org_mismatch")
    key = (
        user.org_id,
        settings.tenant_key,
        period.approval_code,
        period.start_time,
        period.end_time,
    )
    predicate = "where (org_id,tenant_key,approval_code,start_ms,end_ms)=(%s,%s,%s,%s,%s)"
    await check_actor()
    async with repo._pool.connection() as conn:
        await conn.execute(
            """insert into business_native_approval_windows
            (org_id,tenant_key,approval_code,start_ms,end_ms) values (%s,%s,%s,%s,%s) on conflict do nothing""",
            key,
        )
        row = await (
            await conn.execute(
                "select page_token,complete,listing_complete,failed,last_read,observed_digest from business_native_approval_windows "
                + predicate,
                key,
            )
        ).fetchone()
    if period.page_token and period.page_token != row["page_token"]:
        raise ValueError("native_approval_window_cursor_changed")
    if row["complete"]:
        return {
            "complete": True,
            "observed_digest": row["observed_digest"],
            "has_more": False,
            "page_token": None,
            "listed": 0,
            "read": 0,
            "failed": [],
        }
    current = row["page_token"]
    pending = {f["instance_code"]: f for f in row["failed"]}
    retry = list(pending)[: period.page_size] if row["listing_complete"] else None
    result = await capture_page(
        repo,
        user,
        period.model_copy(update={"page_token": current}),
        check_actor,
        session_id=session,
        scheduled_claim=scheduled_claim,
        retry_codes=retry,
        with_digest=True,
    )
    # A successful provider read and a committed business row are distinct.
    # Keep both stages under the original window cursor, including retries
    # after an identity conflict or an incomplete provider form is corrected.
    already_read = set()
    for code in retry or ():
        previous = pending.pop(code)
        if previous.get("provider_read"):
            already_read.add(code)
    read_failures = {f["instance_code"]: dict(f) for f in result["failed"]}
    for code in already_read.intersection(read_failures):
        read_failures[code]["provider_read"] = True
    pending.update(read_failures)
    business_errors = result.get("processing_errors", {})
    pending.update(
        (code, {"instance_code": code, "reason": reason, "provider_read": True})
        for code, reason in business_errors.items()
    )
    new_reads = result["read"] - len(already_read.difference(read_failures))
    listing_complete = not result["has_more"]
    next_token = result["page_token"] or ""
    complete = listing_complete and not pending
    observed_digest = digest([row["observed_digest"], result["page_digest"]])
    await check_actor()
    async with repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            if scheduled_claim is not None:
                schedule, claim = scheduled_claim
                await schedule.require_backend_import_authorization(
                    claim.source_id, user=user, claim=claim, cursor=cur
                )
            await cur.execute(
                """update business_native_approval_windows set page_token=%s,complete=%s,last_read=now(),
                listing_complete=%s,failed=%s,observed_digest=%s,listed=listed+%s,read_count=read_count+%s """
                + predicate
                + " and page_token=%s and last_read is not distinct from %s and not complete",
                (
                    next_token,
                    complete,
                    listing_complete,
                    Jsonb(list(pending.values())),
                    observed_digest,
                    result["listed"],
                    new_reads,
                    *key,
                    current,
                    row["last_read"],
                ),
            )
            if not cur.rowcount:
                raise ValueError("native_approval_window_cursor_changed")
    return {
        **result,
        "page_token": next_token or None,
        "has_more": not complete,
        "pending_reads": len(pending),
        "observed_digest": observed_digest,
        "retry_failed": bool(retry and (read_failures or business_errors)),
        "complete": complete,
    }


class NativeScheduleConfig(BaseModel):
    enabled: bool
    time_zone: str
    local_time: time
    expected_config_revision: int = Field(ge=0)


def install_native_schedule(app, authenticate, source_id, template):
    schedule = app.state.scheduled_original_import_authorizer.__self__
    repo = app.state.repository

    async def resolve():
        return await schedule.configured_import_actor(source_id)

    async def collect(claim):
        actor = await resolve()
        await schedule.require_backend_import_authorization(source_id, user=actor, claim=claim)
        settings = LarkSettings.from_env()
        if settings.org_id != actor.org_id:
            raise ValueError("native_approval_org_mismatch")
        # A full completed UTC day for new instances. Revisit previously scanned
        # creation windows as well, since approval status can change much later.
        end = int(datetime.combine(claim.slot_date, time(), tzinfo=UTC).timestamp() * 1000)
        recent = (end - 86400000, end)
        async with repo._pool.connection() as conn:
            old = await (
                await conn.execute(
                    """select start_ms,end_ms,complete from business_native_approval_windows
                where org_id=%s and tenant_key=%s and approval_code=%s and (start_ms,end_ms)<>(%s,%s)
                order by last_read nulls first,complete,start_ms limit 1""",
                    (actor.org_id, settings.tenant_key, template, *recent),
                )
            ).fetchone()
            # Fill missed schedule days from the first recorded coverage. A
            # later successful day must not advance past an unvisited gap.
            gap = await (
                await conn.execute(
                    """with w as (select start_ms,end_ms from business_native_approval_windows
                    where org_id=%s and tenant_key=%s and approval_code=%s),
                    spans as (select start_ms,end_ms,max(end_ms) over(order by start_ms,end_ms
                        rows between unbounded preceding and current row) as stop from w),
                    gaps as (select stop,lead(start_ms,1,%s::bigint) over(order by start_ms,end_ms) as next
                        from spans)
                    select stop as start_ms,least(next,stop+86400000) as end_ms from gaps
                    where stop<next and stop<%s order by stop limit 1""",
                    (actor.org_id, settings.tenant_key, template, recent[0], recent[0]),
                )
            ).fetchone()
        windows = list(
            dict.fromkeys([recent, *((r["start_ms"], r["end_ms"]) for r in (gap, old) if r)])
        )
        # Capture pages under the worker's renewable capture deadline. Each
        # committed page is resumable; only the small completion receipt uses
        # the shorter publication deadline.
        user = actor

        async def check():
            await schedule.require_backend_import_authorization(source_id, user=user, claim=claim)

        await check()
        settings = LarkSettings.from_env()
        unresolved = False
        proofs = []
        for start, end in windows:
            # Reopen a previously completed historical window once per run.
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await schedule.require_backend_import_authorization(
                        source_id, user=user, claim=claim, cursor=cur
                    )
                    await cur.execute(
                        """update business_native_approval_windows set complete=false,listing_complete=false,page_token='',
                        listed=0,read_count=0,observed_digest='' where org_id=%s and tenant_key=%s and approval_code=%s
                        and start_ms=%s and end_ms=%s and complete and last_read < %s""",
                        (
                            user.org_id,
                            settings.tenant_key,
                            template,
                            start,
                            end,
                            datetime.combine(claim.slot_date, time(), tzinfo=UTC),
                        ),
                    )
            period = NativeApprovalPage(
                approval_code=template, start_time=start, end_time=end, page_size=25
            )
            while True:
                page = await process_window_page(
                    repo, user, "", period, check, scheduled_claim=(schedule, claim)
                )
                if page.get("retry_failed"):
                    unresolved = True
                    break
                if page["complete"]:
                    proofs.append((start, end, page["observed_digest"]))
                    break
        if unresolved:
            raise SourceRetryableError("capture_failed")
        return {
            "source_id": source_id,
            "claim_id": claim.claim_id,
            "batch_id": claim.run_id,
            "source_hash": digest(proofs),
            "base_version": str(claim.config_revision),
            "dependency_versions": {"template": template},
        }

    async def publish(*, claim, captured, receipt, user, mark_published):
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await schedule.require_backend_import_authorization(
                    source_id, user=user, claim=claim, cursor=cur
                )
                await mark_published(cur, claim, user=user, receipt=receipt)

    worker = ApiSourceNightlyWorker(
        repo,
        user=None,
        source_id=source_id,
        collector=collect,
        publisher=publish,
        schedule=schedule,
        actor_resolver=resolve,
    )
    stop = asyncio.Event()
    task = None

    async def start():
        nonlocal task
        task = asyncio.create_task(worker.run(stop), name=f"native-approval-{source_id}")

    async def shutdown():
        stop.set()
        if task is not None:
            await task

    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)
    router = APIRouter(prefix=f"/api-sources/{source_id}/native-approvals/nightly")

    async def session(request, user):
        return await require_original_import_config_authority(
            app,
            user=user,
            source_id=source_id,
            session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""),
        )

    @router.get("")
    async def status(request: Request, user=Depends(authenticate)):
        await session(request, user)
        settings = LarkSettings.from_env()
        if user.org_id != settings.org_id:
            raise ValueError("native_approval_org_mismatch")
        state = await schedule.status(source_id, user=user)
        async with repo._pool.connection() as conn:
            scope = (user.org_id, settings.tenant_key, template)
            counts = await (
                await conn.execute(
                    """select count(*) as archived,
                count(*) filter(where applied) as applied,
                count(*) filter(where not applied and processing_error is not null) as pending_review
                from business_native_approval_instances where org_id=%s and tenant_key=%s and approval_code=%s""",
                    scope,
                )
            ).fetchone()
            windows = await (
                await conn.execute(
                    """select start_ms,end_ms,complete,listed,read_count,
                jsonb_array_length(failed) as unread from business_native_approval_windows
                where org_id=%s and tenant_key=%s and approval_code=%s order by start_ms,end_ms""",
                    scope,
                )
            ).fetchall()
        return {
            **state,
            "instances": dict(counts),
            "windows": windows,
            "worker_state": "running" if task is not None and not task.done() else "stopped",
            "worker_result": worker.last_result,
        }

    @router.put("")
    async def configure(body: NativeScheduleConfig, request: Request, user=Depends(authenticate)):
        active = await session(request, user)
        if body.enabled and (task is None or task.done()):
            from fastapi import HTTPException

            raise HTTPException(503, detail={"code": "native_approval_worker_not_running"})
        await schedule.configure(
            source_id,
            user=user,
            actor_session_id=active,
            bind_import_actor=True,
            **body.model_dump(),
        )
        return await schedule.status(source_id, user=user)

    @router.post("/runs/{request_id}", status_code=202)
    async def trigger(request_id: UUID, request: Request, user=Depends(authenticate)):
        active = await session(request, user)
        actor = await resolve()
        await schedule.require_backend_import_authorization(source_id, user=actor)
        return await schedule.request_update(
            source_id, str(request_id), user=actor, requested_by=user, actor_session_id=active
        )

    app.include_router(router)
    return worker
