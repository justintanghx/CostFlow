"""Normalize the three Speed forms through the existing FLOW import contract."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from costflow.constants import SOURCE_SPEED_LARK
from costflow.integrations import legacy_lark_ramp_transformer
from costflow.integrations.source_ingestion import (
    LEGACY_TOTAL_TO_FLOW,
    flow_row_from_legacy_total,
)
from costflow.services.source_delta import normalized_source_row

from .lark_payment_mapper import _text, _total

MAPPER_VERSION = "lark-speed-shared-flow-v4-parent-project"
SOURCE_SHEETS = {
    "speed_1": "Construction Cost Request",
    "speed_2": "Construction Cost Request（1）",
    "speed_3": "Construction Cost Request（1）（2）",
}


def _first(fields: dict, *names: str) -> str:
    for name in names:
        value = _text(fields.get(name))
        if value and value.casefold() not in {"n/a", "na"}:
            return value
    return ""


def _money(fields: dict, *names: str) -> str:
    """Keep an absent source total blank, as the shared workbook import does."""
    saw_zero = False
    for name in names:
        if name in fields:
            value = fields[name]
            if value in (None, "", []) or (isinstance(value, str) and not value.strip()):
                continue
            result = _total(value)
            if result not in {"0", "0.0"}:
                return result
            saw_zero = True
    if saw_zero:
        return "0"
    return ""


def _source_time(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("speed_api_source_time_invalid")
    try:
        return datetime.fromtimestamp(value / 1000, UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        raise ValueError("speed_api_source_time_invalid") from None


def map_speed_record(source_key: str, record: dict, *, source_id: str) -> dict:
    """Project a pinned Base record; money aliases follow the manual forms."""
    if source_key != SOURCE_SPEED_LARK or source_id not in SOURCE_SHEETS:
        raise ValueError("speed_api_source_invalid")
    fields = record.get("fields") if isinstance(record, dict) else None
    if not isinstance(fields, dict):
        raise ValueError("speed_api_fields_invalid")
    number = _first(fields, "Request No.")
    if len(number.encode("utf-8")) > 256:
        raise ValueError("speed_api_number_bound")
    if source_id == "speed_1":
        project = _first(fields, "Project", "Project (Street #+Street Name Only)")
        reason = _first(fields, "Reason for payment")
        details = _first(fields, "Details-Work Schedule", "Details-Breakdown/Detail")
        code = ""
        payee = _first(fields, "Payee's full name (who will receive the payment)",
                       "Payee's full name")
        amount = _money(fields, "Amount(Please enter)", "Amount")
        split = ""
    elif source_id == "speed_2":
        project = _first(fields, "Project (Street #+Street Name Only)", "Project")
        reason = _first(fields, "Reason for payment")
        details = _first(fields, "Details-Memo", "Details-Breakdown/Detail")
        code = _first(fields, "Cost Code Detail", "Cost Code Level 3",
                      "Cost Code Level 2", "Cost Code Level 1")
        payee = _first(fields, "Payee's full name (who will receive the payment)",
                       "Payee's full name")
        amount = _money(fields, "Amount(Please enter)", "Amount")
        split = ""
    else:
        project = _first(fields,
                         "Project (Street #+Street Name Only) If it's for ADU, need to specific ADU",
                         "Project Name",
                         "Project (Street #+Street Name Only)", "Project")
        reason = _first(fields, "Reason for payment", "Payment Details-Reason for payment")
        details = _first(fields, "Details-Memo")
        code = _first(fields, "Payment Details-Hard Cost Cost Code",
                      "Cost Code Level 3", "Cost Code Level 2", "Cost Code Level 1",
                      "Payment Details-Cost Code Level 3",
                      "Payment Details-Cost Code Level 2",
                      "Payment Details-Cost Code Level 1")
        payee = _first(fields, "Payee's full name (who will receive the payment)",
                       "Vendor Name", "Payee's full name")
        amount = _money(fields, "Amount(Please enter)", "Amount", "Confirm Total Amount")
        split = _first(fields, "Payment Details-Amount")

    door = legacy_lark_ramp_transformer.get_door_address(project)
    fallback = legacy_lark_ramp_transformer.get_door(f"{reason} | {details}") if not door else ""
    values = {
        "request_no": number, "status": _first(fields, "Status"),
        "desc_project": project, "desc_reason": reason, "desc_details": details,
        "desc_cost_code": code, "payer": _first(fields, "Payment Company"),
        "payee": payee, "amount": amount, "flow_split_amount": split,
        "d_door_numbers": door, "fg_door_numbers": fallback,
        "desc_project_addr": door or fallback,
    }
    raw = {header: values.get(key, "") for header, key in LEGACY_TOTAL_TO_FLOW.items()}
    if "Currency" in fields:
        raw["currency"] = fields["Currency"]
        raw["__lark_currency_raw_cell"] = fields["Currency"]
    row = flow_row_from_legacy_total(raw, source_key, "", 0, 0)
    row["source_sheet"] = SOURCE_SHEETS[source_id]
    row["raw_json"] = json.loads(row["raw_json"]) | {
        "__lark_amount_presence": "empty" if amount == "" else "value",
        "__lark_source_times": {
            "submitted_at": _source_time(fields.get("Submitted at")),
            "completed_at": _source_time(fields.get("Completed at")),
        },
        "__lark_source_form": source_id,
        **({"__lark_parent_project_origin": fields["__api_parent_project_ref"]}
           if isinstance(fields.get("__api_parent_project_ref"), str) else {}),
    }
    return normalized_source_row(row)
