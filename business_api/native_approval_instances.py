"""Persist a verified native response independently of its financial projection."""

from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from psycopg.types.json import Jsonb

from costflow.integrations.lark_read_transport import LarkReadError, LarkReadTransport

from .linked_supplier import PAYMENT, SPEED, supplier_links


async def current_attachment_links(row, org_id):
    """Resolve a current signed file set for one authorized and already bound source."""
    from costflow.integrations.native_approval_source import CHANNELS, SCHEMA
    from costflow.integrations.native_attachments import approval_files, approval_link

    packet = row["raw_fields"]["_original_form"]
    channel = row["source_type"]
    code = str(UUID(packet["instance_code"]))
    if (packet["schema"] != SCHEMA or CHANNELS[packet["approval_code"]] != channel
            or packet["source_identity"] != [channel, row["provenance"]["source_record_id"]]
            or row["canonical_fields"]["request_no"] != packet["request_no"]
            or row["url"] != approval_link(code) or not packet.get("approval_files")):
        raise ValueError("native_attachment_binding_invalid")
    async with LarkReadTransport() as transport:
        settings = transport.provider.settings
        if settings.org_id != org_id or settings.tenant_key != packet["tenant_key"]:
            raise ValueError("native_attachment_tenant_mismatch")
        instance = (await transport.request("GET", f"/open-apis/approval/v4/instances/{code}",
                                            params={"locale": "en-US"}))["data"]
    files = list(approval_files(instance["form"]))
    if (str(UUID(instance["instance_code"])) != code
            or str(UUID(instance["approval_code"])) != packet["approval_code"]
            or str(instance["serial_number"]) != packet["request_no"]
            or [meta for meta, _ in files] != packet["approval_files"]):
        raise ValueError("native_attachment_source_changed")
    return {"url": row["url"], "files": [dict(meta, url=url) for meta, url in files]}


def payment_vendor_links(instance):
    from .original_form_approval import _controls

    controls = _controls(instance.get("form"))
    links = [
        c
        for c in controls
        if c.get("control_id") == "widget17678306027200001"
        and c["name"] == "Approved Vendor Info"
        and c["type"] == "connect"
    ]
    direct = [
        c for c in controls if c.get("control_id") == "widget17700109661140001" and c.get("value")
    ]
    if direct or len(links) != 1 or len(links[0]["instance_codes"]) != 1:
        return ()
    return (str(UUID(links[0]["instance_codes"][0])),)


async def reproject_archived_page(repository, user, session_id, period, check_actor):
    """Use the authorized import path on a bounded selection of already captured forms."""
    from costflow.integrations.native_approval_source import CHANNELS

    from .lark_provider import LarkSettings
    from .native_approval_import import import_archived_page

    await check_actor()
    settings = LarkSettings.from_env()
    template = str(period.approval_code)
    codes = list(dict.fromkeys(period.archived_instance_codes))
    if settings.org_id != user.org_id or template not in CHANNELS:
        raise ValueError("native_approval_archive_scope_invalid")
    if (not codes or len(codes) > period.page_size or period.page_token or
            not 0 < period.end_time - period.start_time <= 30 * 86400000):
        raise ValueError("native_approval_archive_selection_invalid")
    async with repository._pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("""select instance_code,instance->>'start_time' as started
            from business_native_approval_instances where org_id=%s and tenant_key=%s
            and approval_code=%s and instance_code=any(%s::uuid[])""",
            (user.org_id, settings.tenant_key, period.approval_code, codes))
        stored = await cur.fetchall()
    if len(stored) != len(codes) or any(
            not str(row["started"] or "").isdigit()
            or not period.start_time <= int(row["started"]) <= period.end_time for row in stored):
        raise ValueError("native_approval_archive_selection_changed")
    result = await import_archived_page(repository, user, session_id, settings.tenant_key,
                                        template, [str(code) for code in codes], check_actor)
    return {"archived": len(stored), "source_batch_id": result.source_batch_id,
            "changed_record_keys": result.changed_record_keys, "queued_jobs": result.queued_jobs,
            "processing_errors": result.authoritative_readback.get("native_approval_failures", {})}


async def capture_page(
    repository,
    user,
    period,
    check_actor,
    *,
    session_id=None,
    scheduled_claim=None,
    retry_codes=None,
    with_digest=False,
    expected_serials=None,
    read_transport=None,
):
    """One provider page. A retry updates the same organization/tenant instances."""
    if (
        not 0 <= period.start_time < period.end_time
        or period.end_time - period.start_time > 30 * 86400000
    ):
        raise ValueError("native_approval_period_invalid")
    template = str(period.approval_code)
    params = {"page_size": period.page_size}
    body = {
        "approval_code": template.upper(),
        "instance_start_time_from": str(period.start_time),
        "instance_start_time_to": str(period.end_time),
        "with_revoked_instance": True,
    }
    if period.page_token:
        params["page_token"] = period.page_token
    path = "/open-apis/approval/v4/instances"
    async with (read_transport if read_transport is not None else LarkReadTransport()) as transport:
        settings = transport.provider.settings
        if settings.org_id != user.org_id:
            raise ValueError("native_approval_org_mismatch")
        if retry_codes is None:
            page = (await transport.request("POST", path + "/query", params=params, body=body))[
                "data"
            ]
            items = page.get("instance_list", [] if page.get("count") == 0 else None)
            more, token = page.get("has_more"), page.get("page_token")
            if (
                not isinstance(items, list)
                or len(items) > period.page_size
                or not isinstance(more, bool)
                or (more and (not token or token == period.page_token))
            ):
                raise ValueError("native_approval_pagination_invalid")
            try:
                unique_codes = list(
                    dict.fromkeys(str(UUID(item["instance"]["code"])) for item in items)
                )
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise ValueError("native_approval_list_identity_invalid") from exc
            listed = len(items)
        else:
            unique_codes = [str(UUID(code)) for code in retry_codes]
            if not 0 < len(unique_codes) <= period.page_size:
                raise ValueError("native_approval_retry_scope_invalid")
            listed, more, token = 0, False, None
        changed = 0
        read_codes = []
        read_links = set()
        observed_hashes = []
        from .api_source_staging import digest

        failed = []
        schedules = {}
        for code in unique_codes:
            await check_actor()
            observed = datetime.now(UTC)
            try:
                data = (
                    await transport.request("GET", f"{path}/{code}", params={"locale": "en-US"})
                )["data"]
            except LarkReadError as exc:
                failed.append({"instance_code": code, "reason": str(exc)})
                continue
            if UUID(data["approval_code"]) != period.approval_code:
                raise ValueError("native_approval_template_mismatch")
            if expected_serials is not None and (
                code not in expected_serials or str(data.get("serial_number") or "") != expected_serials[code]
            ):
                failed.append({"instance_code": code, "reason": "native_approval_serial_mismatch"})
                continue
            await check_actor()
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    changed += await save_instance(
                        cur,
                        org_id=user.org_id,
                        tenant_key=settings.tenant_key,
                        code=code,
                        instance=data,
                        observed_at=observed,
                    )
            if template in {PAYMENT, SPEED}:
                required = payment_vendor_links(data) if template == PAYMENT else ()
                try:
                    for ref in required or supplier_links(data):
                        if ref in read_links:
                            continue
                        await check_actor()
                        read_at = datetime.now(UTC)
                        linked = (
                            await transport.request(
                                "GET", f"{path}/{ref}", params={"locale": "en-US"}
                            )
                        )["data"]
                        await check_actor()
                        async with repository._pool.connection() as conn:
                            async with conn.cursor() as cur:
                                await save_instance(
                                    cur,
                                    org_id=user.org_id,
                                    tenant_key=settings.tenant_key,
                                    code=ref,
                                    instance=linked,
                                    observed_at=read_at,
                                )
                        read_links.add(ref)
                        if with_digest:
                            observed_hashes.append((ref, digest(linked)))
                except LarkReadError as exc:
                    failed.append({"instance_code": code, "reason": str(exc)})
                    # A Speed form is independently usable. Keep its payment
                    # visible while the existing retry queue recovers the link.
                    if required:
                        continue
            if template in {PAYMENT, SPEED}:
                from costflow.integrations.approval_site_schedule import instance_site_schedule

                previous = partial(_previous_schedule_source, repository, settings, template, code)
                if schedule := await instance_site_schedule(data, settings.tenant_key, previous=previous):
                    schedules[code] = {"digest": digest(data), "schedule": schedule}
            if with_digest:
                observed_hashes.append((code, digest(data)))
            read_codes.append(code)
    business = {}
    from costflow.integrations.native_approval_source import CHANNELS

    if template in CHANNELS and read_codes:
        from .native_approval_import import NativeSchedulePage, import_archived_page

        schedule_page = (
            NativeSchedulePage(
                *scheduled_claim, template, settings.tenant_key, tuple(sorted(read_codes))
            )
            if scheduled_claim is not None
            else None
        )
        result = await import_archived_page(
            repository,
            user,
            session_id,
            settings.tenant_key,
            template,
            read_codes,
            check_actor,
            schedule_page=schedule_page,
            schedules=schedules,
        )
        business = {
            "source_batch_id": result.source_batch_id,
            "changed_record_keys": result.changed_record_keys,
            "queued_jobs": result.queued_jobs,
            "processing_errors": result.authoritative_readback.get("native_approval_failures", {}),
        }
    if with_digest:
        business["page_digest"] = digest([unique_codes, observed_hashes, failed])
    return {
        **business,
        "listed": listed,
        "distinct": len(unique_codes),
        "read": len(unique_codes) - len(failed),
        "changed": changed,
        "failed": failed,
        "has_more": more,
        "page_token": token if more else None,
    }


async def _previous_schedule_source(repository, settings, template, code):
    """Only look up an existing schedule on the same tenant, form and bound source."""
    async with repository._pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("""
            select s.raw_json::jsonb->'_original_form' packet from business_native_approval_instances a
            join source_transactions s on s.org_id=a.org_id and s.record_key=a.applied_record_key
                and s.request_no=a.serial_number and coalesce(s.is_deleted,0)=0
                and s.raw_json::jsonb#>>'{_original_form,instance_code}'=a.instance_code::text
                and s.raw_json::jsonb#>>'{_original_form,tenant_key}'=a.tenant_key
            where a.org_id=%s and a.tenant_key=%s and a.approval_code=%s::uuid and a.instance_code=%s::uuid
                and s.raw_json::jsonb#>'{_original_form,native_details,0,site_schedule}' is not null
        """, (settings.org_id, settings.tenant_key, template, code))
        rows = await cur.fetchall()
    return rows[0]["packet"] if len(rows) == 1 else None


async def save_instance(cur, *, org_id, tenant_key, code, instance, observed_at):
    if (
        not tenant_key
        or not isinstance(instance, dict)
        or UUID(instance["instance_code"]) != UUID(code)
    ):
        raise ValueError("native_approval_identity_mismatch")
    identity = (org_id, tenant_key, UUID(code))
    template = UUID(instance["approval_code"])
    document = Jsonb(instance)
    serial = str(instance.get("serial_number") or "")
    await cur.execute(
        """
        insert into business_native_approval_instances
            (org_id, tenant_key, instance_code, approval_code, serial_number, instance, observed_at)
        values (%s,%s,%s,%s,%s,%s,%s)
        on conflict (org_id, tenant_key, instance_code) do nothing
        """,
        (*identity, template, serial, document, observed_at),
    )
    if cur.rowcount:
        return True
    await cur.execute(
        """
        select approval_code, observed_at, instance is distinct from %s as changed
        from business_native_approval_instances
        where (org_id,tenant_key,instance_code)=(%s,%s,%s) for update
        """,
        (document, *identity),
    )
    previous = await cur.fetchone()
    if previous["approval_code"] != template:
        raise ValueError("native_approval_template_changed")
    if observed_at <= previous["observed_at"]:
        return False
    if previous["changed"]:
        await cur.execute(
            """
            update business_native_approval_instances
            set instance=%s,serial_number=%s,observed_at=%s,applied=false,processing_error=null
            where (org_id,tenant_key,instance_code)=(%s,%s,%s)
            """,
            (document, serial, observed_at, *identity),
        )
    else:
        # Keep the later read watermark without rewriting the complete document.
        await cur.execute(
            """
            update business_native_approval_instances set observed_at=%s
            where (org_id,tenant_key,instance_code)=(%s,%s,%s)
            """,
            (observed_at, *identity),
        )
    return previous["changed"]
