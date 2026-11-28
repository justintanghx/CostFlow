"""Project only financial observations from registered native approval templates."""

import json
import re
from decimal import Decimal
from uuid import UUID

from costflow.integrations.payment_original_source import native_payment_details
from costflow.integrations.speed_original_source import native_speed_details
from costflow.services.contract_source_allocation import money_minor

CHANNELS = {
    "bd3715b7-879f-4014-b3cb-43d3eff9fdb5": "payment_lark",
    "ea761c59-6afc-4c28-80e0-ebbbcc799443": "speed_lark",
}
SCHEMA = "costflow.native-approval.v1"
STATES = {
    "PENDING": "Under Review",
    "APPROVED": "Approved",
    "REJECTED": "Rejected",
    "CANCELED": "Recalled",
    "REVERTED": "Recalled",
    "DELETED": "Recalled",
}


def native_source_values(instance, tenant_key, previous=None):
    template = str(UUID(instance["approval_code"]))
    channel = CHANNELS[template]
    code = str(UUID(instance["instance_code"]))
    number = str(instance.get("serial_number") or "").strip()
    if not number or not tenant_key:
        raise ValueError("native_approval_identity_missing")
    form = instance["form"]
    if isinstance(form, str):
        form = json.loads(form)
    if not isinstance(form, list):
        raise ValueError("native_approval_form_invalid")

    def control(*names):
        matches = [
            cell
            for cell in form
            if cell.get("name") in names and cell.get("value") not in ("", None)
        ]
        if len(matches) > 1:
            raise ValueError("native_approval_control_ambiguous")
        return matches[0] if matches else {}

    total = control("Confirm Total Amount")
    cents = money_minor(total.get("value"))
    currency = (total.get("ext") or {}).get("currency") or ""
    if currency != "USD":
        raise ValueError("native_approval_currency_requires_review")
    if instance.get("status") not in STATES:
        raise ValueError("native_approval_status_requires_review")
    details = (
        native_payment_details(instance)
        if channel == "payment_lark"
        else native_speed_details(form)
    )
    if not details:
        # Another revision of the template may carry its money in different controls.
        raise ValueError("native_approval_detail_layout_requires_review")
    vendor = str(
        control("Vendor ID and name").get("value") or control("Vendor Name").get("value") or ""
    )
    vendor = re.sub(r"^VEN[0-9]+\s*\|\s*", "", vendor, flags=re.I).strip()
    project = str(control("Project Name", "Project ID and Name").get("value") or "")
    for item in details:
        if project and not item.get("project"):
            item["project"] = project
    old = previous or {}
    key = old.get("record_key") or f"{channel}:request:{number.casefold()}"
    physical_id = str(old.get("source_record_id") or code)
    packet = {
        "schema": SCHEMA,
        "source_identity": [channel, physical_id],
        "tenant_key": tenant_key,
        "instance_code": code,
        "approval_code": template,
        "request_no": number,
        "total_minor": cents,
        "currency": currency,
        "contract_supplier": vendor,
        "native_details": details,
    }
    raw = old.get("raw_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    existing = raw.get("_original_form") or {}
    if existing.get("schema") == SCHEMA and (
        existing.get("instance_code"),
        existing.get("tenant_key"),
    ) != (code, tenant_key):
        raise ValueError("native_approval_instance_conflict")
    projects = [str(i.get("project") or "") for i in details]
    codes = [str(i.get("code") or "") for i in details]
    reasons = [str(i.get("work_description") or "") for i in details]
    from costflow.schema import PAYMENT_LARK_LABEL, SPEED_LARK_LABEL

    if channel == "payment_lark":
        from costflow.integrations.source_ingestion import PAYMENT_LEVEL_TO_FLOW_TYPE

        level = str(control("Level").get("value") or "").strip().casefold()
        flow_type = (
            PAYMENT_LEVEL_TO_FLOW_TYPE.get(level) or old.get("flow_type") or PAYMENT_LARK_LABEL
        )
    else:
        flow_type = old.get("flow_type") or SPEED_LARK_LABEL
    values = {
        **old,
        "record_key": key,
        "source_key": channel,
        "source_record_id": physical_id,
        "request_no": number,
        "flow_type": flow_type,
        "status": STATES[instance["status"]],
        "amount": format(Decimal(cents).scaleb(-2), "f"),
        "sw_project_addr": " | ".join(dict.fromkeys(projects)),
        "sw_cost_code": " | ".join(dict.fromkeys(codes)),
        "desc_details": "\n".join(reasons),
        "raw_json": {**raw, "_original_form": packet},
    }
    if channel == "speed_lark" or not old:
        values["payee"] = vendor
    return values
