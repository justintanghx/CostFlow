"""Native approvals use the existing per-source configuration, claim and worker."""

import asyncio
from datetime import UTC, datetime, time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .api_source_nightly_schedule import require_original_import_config_authority
from .api_source_nightly_worker import CAPTURE_SECONDS, ApiSourceNightlyWorker, SourceRetryableError
from .api_source_staging import digest
from .lark_provider import LarkSettings
from .native_approval_instances import capture_page
from .source_refresh_router import NativeApprovalPage

_EVIDENCE_LIMIT = 1000


async def _evidence_gaps(conn, settings, template, as_of, *, run_id=None):
    """Prefer missing originals, then rotate unresolved approvals by last successful read."""
    from costflow.integrations.native_approval_source import CHANNELS, SCHEMA

    channel = CHANNELS[str(template)]
    params = dict(org=settings.org_id, tenant=settings.tenant_key, template=str(template),
                  source=channel, schema=SCHEMA, today=as_of, probe=_EVIDENCE_LIMIT + 1, run_id=run_id)
    rows = await (await conn.execute("""
        with bound as materialized (
            select s.record_key, s.request_no, nullif(btrim(s.url),'') is null as no_link,
                   (lower(btrim(coalesce(s.desc_cost_code,''))) in ('','na','n/a','-','none','not applicable')
                    and btrim(coalesce(s.sw_cost_code,''),' |')<>'') as check_code,
                   (nullif(btrim(s.desc_project),'') is null
                    and btrim(coalesce(s.sw_project_addr,''),' |')<>'') as check_project,
                   s.raw_json::jsonb->'_original_form' packet
            from source_transactions s
            where s.org_id=%(org)s and s.source_key=%(source)s and coalesce(s.is_deleted,0)=0
              and nullif(btrim(s.request_no),'') is not null
        ), candidates as (
            select b.*, a.observed_at, a.applied, a.processing_error,
                (%(source)s='payment_lark' and not (b.packet ? 'payment_controls')) as needs_controls,
                -- A signed file reference does not prove its worksheet was read.
                -- An explicit refresh can retry an unresolved table once, even
                -- on the same day. Normal unresolved rows keep their rotation.
                (%(source)s='payment_lark'
                 and lower(left(btrim(b.packet#>>'{native_details,0,project}'),5))='multi'
                 and b.packet#>'{native_details,1}' is null
                 and b.packet#>'{native_details,0,site_schedule}' is null
                 and ((b.packet->'approval_files')::text ilike '%%.xlsx%%'
                      or (b.packet->'approval_files')::text ~* '(time[ _-]?sheet|crew[ _-]?calendar)[^"]*[.](jpe?g|png)')
                 and a.observed_at < (select created_at from business_api_source_schedule_slots
                     where org_id=%(org)s and source_id='payment' and run_id=%(run_id)s::uuid
                       and trigger_kind='request' and state='running')) is true as retry_table,
                (jsonb_typeof(b.packet->'native_details') is distinct from 'array'
                 or b.packet->'native_details'='[]'::jsonb
                 or (%(source)s='payment_lark' and not (b.packet ? 'payment_controls'))
                 or ((b.check_code or b.check_project) and exists(
                       select 1 from jsonb_array_elements(case when jsonb_typeof(b.packet->'native_details')='array'
                           then b.packet->'native_details' else '[]'::jsonb end) d
                       where (b.check_code and lower(btrim(coalesce(d->>'code','')))
                                  not in ('','na','n/a','-','none','not applicable'))
                          or (b.check_project and btrim(coalesce(d->>'project',d->>'header_project',''))<>'')))
                 -- A prior guess on a single placeholder line can hide a missing schedule.
                 or (lower(left(btrim(b.packet#>>'{native_details,0,project}'),5))='multi'
                     and b.packet#>'{native_details,1}' is null
                     and b.packet#>'{native_details,0,site_schedule}' is null
                     and (not (b.packet ? 'approval_files')
                          or (b.packet->'approval_files')::text ~* '(time[ _-]?sheet|crew[ _-]?calendar)[^"]*[.](jpe?g|png)'))
                 or (b.no_link and b.packet->'approval_files' is distinct from '[]'::jsonb)) as missing
            from bound b left join business_native_approval_instances a
              on a.org_id=%(org)s and a.tenant_key=%(tenant)s and a.approval_code=%(template)s::text::uuid
              and a.instance_code::text=b.packet->>'instance_code' and a.serial_number=b.request_no
            where b.packet->>'schema'=%(schema)s and b.packet->>'tenant_key'=%(tenant)s
              and b.packet->>'approval_code'=%(template)s::text and b.packet->>'request_no'=b.request_no
              and b.packet->>'instance_code' ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
              and (a.applied_record_key is null or a.applied_record_key=b.record_key)
        )
        select packet->>'instance_code' as code, request_no, needs_controls from candidates c
        -- A committed capture can outlive its lease before the source import
        -- commits. Resume that exact binding even on the day of observation.
        where needs_controls or retry_table or observed_at is null
            or (not applied and processing_error is null)
            or (observed_at<%(today)s and (missing or not applied or
            (observed_at < %(today)s - interval '7 days' and (
              exists (select 1 from business_flow_projection_leaf_rows l
                      where l.org_id=%(org)s and l.source_key=%(source)s and l.record_key=c.record_key
                        and l.is_leaf and (
                          (coalesce(l.recognized_project_state,'') not in ('user','manual_override','ignored')
                            and lower(btrim(coalesce(l.recognized_project_name,''))) in
                                ('','all project','all projects','multiple project','multiple projects'))
                          or (coalesce(l.recognized_cost_code_state,'') not in ('user','manual_override','ignored')
                            and nullif(btrim(l.recognized_cost_code),'') is null)))
              or exists (select 1 from business_vendor_resolution_rows v
                         where v.org_id=%(org)s and v.source_key=%(source)s and v.record_key=c.record_key
                             and not coalesce(v.is_user_override,false)
                             and nullif(btrim(v.recognized_vendor_name),'') is null)))))
        order by (applied is false and processing_error is null) desc,
                 needs_controls desc, retry_table desc, (observed_at is null or missing or not applied) desc,
                 observed_at nulls first,md5(record_key || %(today)s::text)
        limit %(probe)s
        """, params)).fetchall()
    return ({row["code"]: row["request_no"] for row in rows[:_EVIDENCE_LIMIT]},
            {row["code"] for row in rows if row["needs_controls"]})


async def _continue_payment_backfill(cur, claim, org_id):
    """Commit the next bounded batch with its predecessor's receipt, under the same config.

    A new claim renews its own lease and checks the current actor. Never reuse a
    user's session, reset attempt counters, or consume the next nightly slot.
    """
    if claim.source_id != "payment" or not claim.run_id:
        return
    key = "payment-controls:" + str(claim.run_id)
    await cur.execute("""
        insert into business_api_source_schedule_slots
          (org_id,source_id,run_id,slot_date,config_revision,state,generation,claim_id,lease_until,
           trigger_key,trigger_kind,request_hash,created_at)
        select org_id,source_id,%s,slot_date,config_revision,'ready',0,%s,clock_timestamp(),
               %s,'nightly',%s,clock_timestamp()
          from business_api_source_schedule_slots parent
         where org_id=%s and source_id='payment' and run_id=%s and config_revision=%s
           and state='published' and claim_id=%s and generation=%s
           and not exists (select 1 from business_api_source_schedule_slots pending
                           where pending.org_id=parent.org_id and pending.source_id=parent.source_id
                             and pending.config_revision=parent.config_revision
                             and pending.state in ('ready','running','retry_wait'))
        on conflict (org_id,source_id,trigger_key) do nothing
        """, (str(uuid4()), str(uuid4()), key, digest([org_id, claim.source_id, key]),
              org_id, claim.run_id, claim.config_revision, claim.claim_id, claim.generation))


async def _missing_creation_window(conn, settings, template, before_ms):
    """For a legacy request without an instance ID, search by date only, never bind by date."""
    from costflow.integrations.native_approval_source import CHANNELS

    rows = await (await conn.execute("""
        select distinct left(s.request_no,8) as day from source_transactions s
        where s.org_id=%s and s.source_key=%s and coalesce(s.is_deleted,0)=0
          and s.request_no ~ '^20[0-9]{10}$'
          and nullif(s.raw_json::jsonb#>>'{_original_form,instance_code}','') is null
          and coalesce(s.raw_json::jsonb#>>'{_original_form,tenant_key}',%s)=%s
          and not exists (select 1 from business_native_approval_windows w
              where w.org_id=s.org_id and w.tenant_key=%s and w.approval_code=%s
                and to_char(to_timestamp(w.start_ms/1000) at time zone 'UTC','YYYYMMDD')=left(s.request_no,8)
                and w.end_ms-w.start_ms=86400000
                -- A completely read day with only ambiguous legacy parents
                -- has no further IDs to discover. Keep its failed instances
                -- on the historical retry rotation, without starving later days.
                and (w.complete or (w.listing_complete and w.listed=w.read_count
                     and jsonb_array_length(w.failed)>0
                     and not exists (select 1 from jsonb_array_elements(w.failed) failure
                         where failure->'provider_read' is distinct from 'true'::jsonb
                            or failure->>'reason' is distinct from 'native_approval_legacy_identity_conflict'))))
        order by day
        """, (settings.org_id, CHANNELS[str(template)], settings.tenant_key, settings.tenant_key,
              settings.tenant_key, template))).fetchall()
    for row in rows:
        try:
            start = int(datetime.strptime(row["day"], "%Y%m%d").replace(tzinfo=UTC).timestamp()*1000)
        except ValueError:
            continue
        if start + 86400000 <= before_ms:
            return start, start + 86400000
    return None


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
        # Reserve time to complete the last audited page. The archive read
        # watermark rotates unvisited requests to the front of the next run.
        loop = asyncio.get_running_loop()
        evidence_deadline = loop.time() + CAPTURE_SECONDS * 0.85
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
            missing = await _missing_creation_window(conn, settings, template, recent[0])
            old = await (
                await conn.execute(
                    """select start_ms,end_ms,complete from business_native_approval_windows
                where org_id=%s and tenant_key=%s and approval_code=%s and (start_ms,end_ms)<>(%s,%s)
                order by (not complete and listing_complete and exists(
                    select 1 from jsonb_array_elements(failed) f
                      join business_native_approval_instances a
                        on a.org_id=business_native_approval_windows.org_id
                       and a.tenant_key=business_native_approval_windows.tenant_key
                       and a.approval_code=business_native_approval_windows.approval_code
                       and a.instance_code::text=f->>'instance_code'
                    where f->>'reason'='native_approval_currency_requires_review'
                      and a.usd_confirmation is not null and not a.applied)) desc,
                    last_read nulls first,complete,start_ms limit 1""",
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
            dict.fromkeys([recent, *((r["start_ms"], r["end_ms"]) for r in (gap, old) if r),
                           *([missing] if missing else [])])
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
        # Reuse the scheduled claim, transport, archive and audited source delta.
        # Fetch by exact instance only after ordinary windows have had a chance
        # to refresh those rows. No network operation holds the database cursor.
        await check()
        async with repo._pool.connection() as conn:
            serials, needs_controls = await _evidence_gaps(
                conn, settings, template, datetime.combine(claim.slot_date, time(), tzinfo=UTC), run_id=claim.run_id)
        codes = list(serials)
        advanced = False
        for start in range(0, len(codes), 100):
            if loop.time() >= evidence_deadline:
                break
            batch = {code: serials[code] for code in codes[start:start + 100]}
            page = await capture_page(
                repo, user, NativeApprovalPage(approval_code=template, start_time=recent[0],
                                               end_time=recent[1], page_size=100),
                check, session_id="", scheduled_claim=(schedule, claim), retry_codes=list(batch),
                with_digest=True, expected_serials=batch,
            )
            unresolved |= bool(page["failed"] or page.get("processing_errors"))
            # The presence of the control packet, even an empty object, records
            # a successful read. A genuinely blank project or code is not work
            # for an immediate loop. Leave those to the normal rotation.
            if needs_controls.intersection(batch) and page.get("changed_record_keys"):
                advanced = True
            needs_controls.difference_update(batch)
            proofs.append(("evidence", len(batch), page["page_digest"]))
            if page["failed"]:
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
            "continue_payment_controls": advanced and bool(needs_controls),
        }

    async def publish(*, claim, captured, receipt, user, mark_published):
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await schedule.require_backend_import_authorization(
                    source_id, user=user, claim=claim, cursor=cur
                )
                await mark_published(cur, claim, user=user, receipt=receipt)
                if captured.get("continue_payment_controls"):
                    await _continue_payment_backfill(cur, claim, user.org_id)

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
