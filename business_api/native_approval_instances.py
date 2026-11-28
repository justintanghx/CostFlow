"""Persist a verified native response independently of its financial projection."""
from datetime import UTC, datetime
from uuid import UUID

from psycopg.types.json import Jsonb

from costflow.integrations.lark_read_transport import LarkReadError, LarkReadTransport


async def capture_page(repository, user, period, check_actor):
    """One provider page. A retry updates the same organization/tenant instances."""
    if not 0 <= period.start_time < period.end_time or period.end_time - period.start_time > 30 * 86400000:
        raise ValueError("native_approval_period_invalid")
    template = str(period.approval_code)
    params = {"approval_code": template, "start_time": str(period.start_time),
              "end_time": str(period.end_time), "page_size": period.page_size}
    if period.page_token:
        params["page_token"] = period.page_token
    path = "/open-apis/approval/v4/instances"
    async with LarkReadTransport() as transport:
        settings = transport.provider.settings
        if settings.org_id != user.org_id:
            raise ValueError("native_approval_org_mismatch")
        page = (await transport.request("GET", path, params=params))["data"]
        codes = page.get("instance_code_list")
        more, token = page.get("has_more"), page.get("page_token")
        if (not isinstance(codes, list) or len(codes) > period.page_size
                or not isinstance(more, bool)
                or (more and (not token or token == period.page_token))):
            raise ValueError("native_approval_pagination_invalid")
        unique_codes = list(dict.fromkeys(str(UUID(code)) for code in codes))
        changed = 0
        failed = []
        for code in unique_codes:
            await check_actor()
            observed = datetime.now(UTC)
            try:
                data = (await transport.request("GET", f"{path}/{code}", params={"locale": "en-US"}))["data"]
            except LarkReadError as exc:
                failed.append({"instance_code": code, "reason": str(exc)})
                continue
            if UUID(data["approval_code"]) != period.approval_code:
                raise ValueError("native_approval_template_mismatch")
            await check_actor()
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    changed += await save_instance(cur, org_id=user.org_id, tenant_key=settings.tenant_key,
                                                   code=code, instance=data, observed_at=observed)
    return {"listed": len(codes), "distinct": len(unique_codes), "read": len(unique_codes)-len(failed),
            "changed": changed, "failed": failed, "has_more": more, "page_token": token if more else None}

async def save_instance(cur, *, org_id, tenant_key, code, instance, observed_at):
    if (not tenant_key or not isinstance(instance, dict)
            or UUID(instance["instance_code"]) != UUID(code)):
        raise ValueError("native_approval_identity_mismatch")
    identity = (org_id, tenant_key, UUID(code))
    template = UUID(instance["approval_code"])
    document = Jsonb(instance)
    serial = str(instance.get("serial_number") or "")
    await cur.execute("""
        insert into public.business_native_approval_instances
            (org_id, tenant_key, instance_code, approval_code, serial_number, instance, observed_at)
        values (%s,%s,%s,%s,%s,%s,%s)
        on conflict (org_id, tenant_key, instance_code) do nothing
        """, (*identity, template, serial, document, observed_at))
    if cur.rowcount:
        return True
    await cur.execute("""
        select approval_code, observed_at, instance is distinct from %s as changed
        from public.business_native_approval_instances
        where (org_id,tenant_key,instance_code)=(%s,%s,%s) for update
        """, (document, *identity))
    previous = await cur.fetchone()
    if previous["approval_code"] != template:
        raise ValueError("native_approval_template_changed")
    if observed_at <= previous["observed_at"]:
        return False
    if previous["changed"]:
        await cur.execute("""
            update public.business_native_approval_instances
            set instance=%s,serial_number=%s,observed_at=%s
            where (org_id,tenant_key,instance_code)=(%s,%s,%s)
            """, (document, serial, observed_at, *identity))
    else:
        # Keep the later read watermark without rewriting the complete document.
        await cur.execute("""
            update public.business_native_approval_instances set observed_at=%s
            where (org_id,tenant_key,instance_code)=(%s,%s,%s)
            """, (observed_at, *identity))
    return previous["changed"]
