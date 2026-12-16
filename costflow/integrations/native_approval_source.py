"""Project only financial observations from registered native approval templates."""

import json
import re
from decimal import Decimal
from uuid import UUID

from costflow.integrations.payment_original_source import native_payment_details
from costflow.integrations.speed_original_source import (
    missing_expense_code,
    native_speed_details,
    selected_expense_code,
)
from costflow.services.contract_source_allocation import money_minor

CHANNELS = {
    "bd3715b7-879f-4014-b3cb-43d3eff9fdb5": "payment_lark",
    "ea761c59-6afc-4c28-80e0-ebbbcc799443": "speed_lark",
}
SCHEMA = "costflow.native-approval.v1"
PAYMENT_RECIPIENT_FIELDS = frozenset({"Payee Name"})
STATES = {
    "PENDING": "Under Review",
    "APPROVED": "Approved",
    "REJECTED": "Rejected",
    "CANCELED": "Recalled",
    "REVERTED": "Recalled",
    "DELETED": "Recalled",
}


def native_payment_recipient(form):
    """Read a unique typed Payment recipient control."""
    names = {cell["value"].strip() for cell in form
             if isinstance(cell, dict) and cell.get("type") == "input"
             and cell.get("name") in PAYMENT_RECIPIENT_FIELDS
             and isinstance(cell.get("value"), str) and cell["value"].strip()}
    return next(iter(names)) if len(names) == 1 else ""


def _legacy_amount_controls(instance, form, control, channel):
    """Read the earlier flat Speed amount or the monetary rows on a Payment form."""
    total = control("Amount", "Amount(Please enter)")
    groups = [c for c in form if c.get("type") == "fieldList" and c.get("value")]
    # Earlier Speed templates have a separate, non-monetary payee-information table.
    if channel == "speed_lark":
        groups = [
            g for g in groups
            if " ".join(str(g.get("name") or "").split()) not in {
                "Payee's info (First payment, must offer the info)",
                "Payee's info (Only for New Vendors)",
            }
        ]
    if channel == "payment_lark" and any(g.get("id") == "widget16794530484870001" for g in groups):
        amounts = []
        details = native_payment_details(instance, amount_controls=amounts)
        if not details or (not total and len(amounts) != len(details)):
            raise ValueError("native_approval_total_requires_review")
        return total, details, [*amounts, *([total] if total else [])]
    if groups and all(g.get("name") == "Payment Details" for g in groups):
        details = native_speed_details(form)
        amounts = [
            cell
            for group in groups
            for row in group["value"]
            for cell in row
            if isinstance(cell, dict)
            and cell.get("name") == "Amount"
            and cell.get("value") not in ("", None)
        ]
        return total, details, [*amounts, *([total] if total else [])]
    if (
        channel != "speed_lark"
        or not total.get("id")
        or total.get("type") not in {"number", "amount"}
        or any(group.get("name") not in {"Details", "明细"} for group in groups)
    ):
        raise ValueError("native_approval_detail_layout_requires_review")
    descriptions = [control("Reason for payment").get("value")]
    # The original work schedule has no monetary rows. Only its description
    # belongs with the actual top-level amount, regardless of its row count.
    for group in groups:
        for row in group["value"]:
            if not isinstance(row, list):
                raise ValueError("native_approval_detail_layout_requires_review")
            for cell in row:
                if not isinstance(cell, dict):
                    raise ValueError("native_approval_detail_layout_requires_review")
                name = cell.get("name")
                if name in {"Work Schedule", "Breakdown/Detail", "Memo"}:
                    value = cell.get("value")
                    if isinstance(value, str) and value.strip():
                        descriptions.append(value.strip())
                elif name != "Type" and cell.get("value") not in (None, "", []):
                    raise ValueError("native_approval_detail_layout_requires_review")
    detail = {
        "source_item_id": total["id"],
        "amount": total["value"],
        "work_description": "\n".join(
            dict.fromkeys(x for x in descriptions if isinstance(x, str) and x.strip())
        ),
    }
    if original_code := selected_expense_code(form):
        detail["code"] = original_code
    # Earlier Speed approvals have no code picker. Preserve the distinction
    # between the header trade and the type(s) on its unpriced work schedule.
    types = []
    for cells in [form, *(row for group in groups for row in group["value"])]:
        for cell in cells:
            if (cell.get("name") == "Type" and cell.get("type") in {"radio", "radioV2"}
                    and isinstance(cell.get("value"), str) and cell["value"].strip()):
                types.append(cell["value"].strip())
    if types:
        detail["expense_types"] = list(dict.fromkeys(types))
    return total, [detail], [total]


def verified_detail_evidence(packet, instance):
    """Rehydrate an older packet only across an identical monetary schedule."""
    try:
        fresh = native_source_values(
            instance, packet["tenant_key"], usd_confirmation=packet.get("usd_confirmation")
        )["raw_json"]["_original_form"]
        if any(fresh.get(key) != packet.get(key) for key in (
                "instance_code", "approval_code", "request_no", "total_minor", "currency")):
            return {}

        def schedule(items):
            return [(item["source_item_id"], money_minor(item["amount"])) for item in items]

        items = fresh["native_details"]
        if schedule(items) != schedule(packet["native_details"]):
            return {}
        result = {item["source_item_id"]: item for item in items}
        return result if len(result) == len(items) else {}
    except (KeyError, ValueError, TypeError, AttributeError):
        return {}


def native_source_values(instance, tenant_key, previous=None, *, related_instances=(), site_schedule=None,
                         usd_confirmation=None):
    template = str(UUID(instance["approval_code"]))
    channel = CHANNELS[template]
    code = str(UUID(instance["instance_code"]))
    number = str(instance.get("serial_number") or "").strip()
    if not number or not tenant_key:
        raise ValueError("native_approval_identity_missing")
    form = instance["form"]
    if isinstance(form, str):
        form = json.loads(form)
    if not isinstance(form, list) or not all(isinstance(c, dict) for c in form):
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

    status = STATES.get(instance.get("status"))
    if not status:
        raise ValueError("native_approval_status_requires_review")
    total = control("Confirm Total Amount")
    legacy = not total
    if legacy:
        total, details, amount_controls = _legacy_amount_controls(instance, form, control, channel)
    else:
        details = (
            native_payment_details(instance)
            if channel == "payment_lark"
            else native_speed_details(form)
        )
        amount_controls = [total]
    if not details:
        raise ValueError("native_approval_detail_layout_requires_review")
    if total:
        cents = money_minor(total.get("value"))
    elif all(item.get("amount") not in (None, "") for item in details):
        cents = sum(money_minor(item["amount"]) for item in details)
    else:
        raise ValueError("native_approval_total_requires_review")
    declared = control("Currency").get("value") or []
    currencies = {
        str(value).strip().upper()
        for value in (declared if isinstance(declared, list) else [declared])
    }
    for cell in amount_controls:
        ext = cell.get("ext") or {}
        if not isinstance(ext, dict):
            raise ValueError("native_approval_currency_requires_review")
        currencies.add(str(ext.get("currency") or "").strip().upper())
        if (channel == "payment_lark" and cell.get("id") == "widget16413479611470001"
                and cell.get("name") == "Amount(USD)" and cell.get("type") == "number"):
            currencies.add("USD")
    currencies.discard("")
    currency = "USD" if currencies == {"USD"} else ""
    confirmed = None
    if not currency and currencies and usd_confirmation:
        # Bind a multi-select decision to the complete set, regardless of
        # checkbox order. Single-currency decisions retain their original shape.
        observed = next(iter(currencies)) if len(currencies) == 1 else sorted(currencies)
        expected = dict(tenant_key=tenant_key, approval_code=template, instance_code=code,
                        request_no=number, observed_currency=observed, total_minor=cents)
        if all(re.fullmatch(r"[A-Z]{3}", value) for value in currencies) and usd_confirmation == expected:
            # The owner confirmed the face amount in USD for this document.
            # Any change of amount, currency or binding requires a new decision.
            confirmed, currency = expected, "USD"
    # A declined or withdrawn historical form still belongs in FLOW. A bare
    # numeric control preserves its face amount without declaring a currency.
    unmarked_inactive = (
        legacy
        and not currencies
        and status in {"Rejected", "Recalled"}
        and bool(amount_controls)
        and all(c.get("type") == "number" for c in amount_controls)
    )
    if not currency and not unmarked_inactive:
        raise ValueError("native_approval_currency_requires_review")
    vendor = str(
        control("Vendor ID and name").get("value")
        or control("Vendor Name", "Vendor").get("value")
        or ""
    )
    vendor = re.sub(r"^VEN[0-9]+(?:\s*\|\s*|\s+|$)", "", vendor, flags=re.I).strip()
    payee = (
        control("Payee's full name", "Payee's full name (who will receive the payment)").get(
            "value"
        )
        if legacy and channel == "speed_lark"
        else ""
    )
    project_value = control(
        "Project Name",
        "Project ID and Name",
        "Project",
        "Project (Street #+Street Name Only)",
        "Project (Street #+Street Name Only) If it's for ADU, need to specific ADU",
    ).get("value")
    if isinstance(project_value, list) and all(isinstance(v, str) for v in project_value):
        project_value = " | ".join(project_value)
    if project_value is not None and not isinstance(project_value, str):
        raise ValueError("native_approval_project_requires_review")
    project = project_value or ""
    from costflow.project_addresses import form_project_text

    for item in details:
        if (channel == "speed_lark" and len(details) == 1
                and missing_expense_code(item.get("code"))
                and (selection := selected_expense_code(form))):
            item["code"] = selection
        if project and not item.get("project"):
            item["project"] = project
            if item.get("source_item_id") != "total":
                item["header_project"] = project
        if len(details) == 1 and (header_fields := form_project_text(form)):
            item["header_text"] = header_fields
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
        "contract_supplier": vendor or payee or "",
        "native_details": details,
    }
    if confirmed:
        packet["usd_confirmation"] = confirmed
    if channel == "payment_lark" and (recipient := native_payment_recipient(form)):
        packet["observed_payment_recipient"] = recipient
    if unmarked_inactive:
        packet["unmarked_inactive_amount"] = True
    raw = old.get("raw_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    existing = raw.get("_original_form") or {}
    if existing.get("schema") == SCHEMA and (
        existing.get("tenant_key") != tenant_key
        or existing.get("instance_code") not in {code, *related_instances}
    ):
        raise ValueError("native_approval_instance_conflict")
    projects = [str(i.get("project") or i.get("header_project") or "") for i in details]
    codes = [str(i.get("code") or "") for i in details]
    reasons = [str(i.get("work_description") or "") for i in details]
    from costflow.schema import PAYMENT_LARK_LABEL, SPEED_LARK_LABEL

    if channel == "payment_lark":
        from costflow.integrations.source_ingestion import PAYMENT_LEVEL_TO_FLOW_TYPE

        level = str(control("Level").get("value") or "").strip().casefold()
        flow_type = PAYMENT_LEVEL_TO_FLOW_TYPE.get(level)
        if not flow_type:
            # A client refund has its own detail group and is outside hard costs.
            flow_type = PAYMENT_LARK_LABEL if level == "client refund" else old.get("flow_type") or PAYMENT_LARK_LABEL
    else:
        flow_type = old.get("flow_type") or SPEED_LARK_LABEL
    values = {
        **old,
        "record_key": key,
        "source_key": channel,
        "source_record_id": physical_id,
        "request_no": number,
        "flow_type": flow_type,
        "status": status,
        "amount": format(Decimal(cents).scaleb(-2), "f"),
        "sw_project_addr": " | ".join(dict.fromkeys(projects)),
        "sw_cost_code": " | ".join(dict.fromkeys(codes)),
        "desc_details": "\n".join(reasons),
        "raw_json": {**raw, "_original_form": packet},
    }
    from costflow.integrations.native_attachments import apply_file_observations

    apply_file_observations(values, form, packet)
    if len(details) == 1 and packet.get("approval_files"):
        from costflow.services.source_flow_details import is_multiple_project_label

        item = details[0]
        if is_multiple_project_label(item.get("project")):
            if (not site_schedule and existing.get("instance_code") == code
                    and existing.get("total_minor") == cents
                    and existing.get("approval_files") == packet["approval_files"]
                    and len(existing.get("native_details") or []) == 1):
                former = existing["native_details"][0]
                if all(former.get(key) == item.get(key) for key in ("source_item_id", "project", "work_description", "amount")):
                    site_schedule = former.get("site_schedule")
            if site_schedule:
                item["site_schedule"] = site_schedule
    # Only mirror original controls, never classifications or debit accounts.
    # Retain independent nonempty legacy fields. Previously mirrored fields
    # follow edits to the same approval, including a correction of the code.
    prior_controls = existing.get("source_controls") or {}
    supplied = {"desc_cost_code": " | ".join(dict.fromkeys(c for c in codes if not missing_expense_code(c)))}
    if channel == "speed_lark":
        supplied.update(desc_project=" | ".join(dict.fromkeys(p for p in projects if p)),
                        desc_reason=str(control("Reason for payment").get("value") or "").strip())
    for field, value in supplied.items():
        mirrored = field in prior_controls and old.get(field) == prior_controls[field]
        if (value and missing_expense_code(old.get(field))) or mirrored:
            values[field] = value
            if value:
                packet.setdefault("source_controls", {})[field] = value
    if channel == "speed_lark":
        values["payee"] = packet["contract_supplier"] or old.get("payee", "")
    else:
        # Only refresh fields supplied by this adapter or not yet filled.
        # The named recipient can differ from the contract vendor.
        prior = existing.get("payment_controls", {})
        # Earlier native packets can predate the mirror ledger. Recover an
        # exact prior mirror only for this same approval. An independent
        # imported reason must never be replaced just because it is nonempty.
        if ("payment_controls" not in existing and existing.get("schema") == SCHEMA
                and existing.get("instance_code") == code and existing.get("request_no") == number
                and existing.get("source_identity") == packet["source_identity"]
                and (former_items := existing.get("native_details"))
                and isinstance(former_items, list) and all(isinstance(d, dict) for d in former_items)):
            prior = {"desc_reason": " | ".join(str(d.get("work_description") or "") for d in former_items
                                              if d.get("work_description"))}
        observed = {
            "payer": str(control("Payment Company").get("value") or "").strip(),
            "payee": packet.get("observed_payment_recipient") or vendor,
            "desc_reason": " | ".join(r for r in reasons if r),
            "desc_project": " | ".join(dict.fromkeys(p for p in projects if p)),
            "flow_split_amount": " | ".join(str(i["amount"]) for i in details)
            if all(i.get("amount") not in ("", None) for i in details) else "",
        }
        packet["payment_controls"] = {}
        for field, value in observed.items():
            if not str(old.get(field) or "").strip() or old.get(field) == prior.get(field):
                values[field] = value
                packet["payment_controls"][field] = value
    return values
