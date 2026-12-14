"""Resolve a Speed payment's explicit link to an approved vendor onboarding."""

import json
from collections import defaultdict
from uuid import UUID

SPEED = "ea761c59-6afc-4c28-80e0-ebbbcc799443"
PAYMENT = "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
ONBOARDING = "c9a9dd5d-4258-4553-aeda-4ebbab004d88"
_CONNECT = {
    SPEED: ("widget17688752080430001", "Link approved vendor info"),
    PAYMENT: ("widget17678306027200001", "Approved Vendor Info"),
}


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


def supplier_links(instance):
    control = _CONNECT.get(_uuid(instance.get("approval_code")))
    if not control:
        return ()
    refs = _values(instance, *control, "connect")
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
    from costflow.integrations.native_approval_source import native_payment_recipient
    from costflow.integrations.original_form_input_status import bind_original_form_input

    sources = defaultdict(lambda: defaultdict(list))
    for row in rows:
        packet = row.get("original_form")
        if row.get("source_key") not in {"payment_lark", "speed_lark"} or not isinstance(packet, dict):
            continue
        tenant, code, template = packet.get("tenant_key"), _uuid(packet.get("instance_code")), _uuid(packet.get("approval_code"))
        if not (tenant and code and template in _CONNECT and packet.get("request_no") == row.get("request_no")):
            continue
        bound = bind_original_form_input(row)
        if bound.native_instance and not bound.reasons:
            sources[tenant, template][code].append(row)

    for (tenant, template), by_code in sources.items():
        control, label = _CONNECT[template]
        # Send only the specified supplier and recipient controls.
        # Older provider responses encode the form array inside a JSON string.
        await cur.execute("""
            select instance_code,serial_number,jsonb_path_query_array(
                case when instance->>'form' is json array then (instance->>'form')::jsonb else '[]'::jsonb end,
                '$[*] ? ((@.id == $id && @.name == $label && @.type == "connect")
                           || ($payment == true && @.name == "Payee Name" && @.type == "input"))',
                jsonb_build_object('id',%s::text,'label',%s::text,'payment',%s::boolean)) as controls
            from business_native_approval_instances where org_id=%s and tenant_key=%s
            and approval_code=%s and instance_code=any(%s::uuid[])
            """, (control, label, template == PAYMENT, org_id, tenant, template, list(by_code)))
        targets = defaultdict(list)
        for record in await cur.fetchall():
            code = str(record["instance_code"])
            matched = [row for row in by_code[code] if row["request_no"] == record["serial_number"]]
            if template == PAYMENT and (recipient := native_payment_recipient(record["controls"])):
                for row in matched:
                    row["observed_payment_recipient"] = recipient
            for ref in supplier_links({"approval_code": template, "form": record["controls"]}):
                targets[ref].extend(matched)
        if targets:
            await cur.execute("""
                select instance_code,instance from business_native_approval_instances
                where org_id=%s and tenant_key=%s and approval_code=%s and instance_code=any(%s::uuid[])
                """, (org_id, tenant, ONBOARDING, list(targets)))
            for record in await cur.fetchall():
                name = _approved_name(record["instance"])
                if name:
                    for row in targets[str(record["instance_code"])]:
                        row["linked_supplier_name"] = name
