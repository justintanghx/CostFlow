"""Resolve a Speed payment's explicit link to an approved vendor onboarding."""

import json
from collections import defaultdict
from uuid import UUID

SPEED = "ea761c59-6afc-4c28-80e0-ebbbcc799443"
ONBOARDING = "c9a9dd5d-4258-4553-aeda-4ebbab004d88"


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        return ""


def _values(instance, control_id, name, kind):
    form = instance.get("form")
    if isinstance(form, str):
        try:
            form = json.loads(form)
        except ValueError:
            return []
    if not isinstance(form, list):
        return []
    return [c.get("value") for c in form if isinstance(c, dict)
            and (c.get("id"), c.get("name"), c.get("type")) == (control_id, name, kind)]


def speed_vendor_links(instance):
    if _uuid(instance.get("approval_code")) != SPEED:
        return ()
    refs = _values(instance, "widget17688752080430001", "Link approved vendor info", "connect")
    if len(refs) == 1 and isinstance(refs[0], list) and len(refs[0]) == 1:
        code = _uuid(refs[0][0])
        if code:
            return (code,)
    return ()


def _approved_name(instance):
    if (_uuid(instance.get("approval_code")) != ONBOARDING
            or instance.get("status") != "APPROVED" or instance.get("reverted") is True):
        return ""
    names = _values(instance, "widget17554183069430001", "Vendor Name", "input")
    return names[0].strip() if len(names) == 1 and isinstance(names[0], str) and len(names[0]) <= 500 else ""


async def enrich_sources(cur, org_id, rows):
    """Join by tenant, instance and request, without changing the stored source packet."""
    from costflow.integrations.original_form_input_status import bind_original_form_input
    from costflow.integrations.source_flow_evidence import _project_used_as_supplier
    from costflow.project_map import non_supplier_label

    sources = defaultdict(lambda: defaultdict(list))
    for row in rows:
        packet = row.get("original_form")
        if row.get("source_key") != "speed_lark" or not isinstance(packet, dict):
            continue
        payee = str(row.get("payee") or "").strip()
        invalid = non_supplier_label(payee)
        if not invalid and not payee[:1].isdigit():
            continue
        tenant, code = packet.get("tenant_key"), _uuid(packet.get("instance_code"))
        bound = bind_original_form_input(row)
        if (tenant and code and _uuid(packet.get("approval_code")) == SPEED
                and packet.get("request_no") == row.get("request_no")
                and bound.native_instance and not bound.reasons
                and (invalid or _project_used_as_supplier(payee, bound))):
            sources[tenant][code].append(row)

    async def archived(tenant, codes, template):
        await cur.execute("""
            select instance_code,serial_number,instance from business_native_approval_instances
            where org_id=%s and tenant_key=%s and approval_code=%s and instance_code=any(%s::uuid[])
            """, (org_id, tenant, template, list(codes)))
        return await cur.fetchall()

    for tenant, by_code in sources.items():
        targets = defaultdict(list)
        for record in await archived(tenant, by_code, SPEED):
            code = str(record["instance_code"])
            for ref in speed_vendor_links(record["instance"]):
                targets[ref].extend(r for r in by_code[code] if r["request_no"] == record["serial_number"])
        if targets:
            for record in await archived(tenant, targets, ONBOARDING):
                name = _approved_name(record["instance"])
                if name:
                    for row in targets[str(record["instance_code"])]:
                        row["linked_supplier_name"] = name
