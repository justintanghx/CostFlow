"""Field-ID-projected Payment cells through the existing FLOW import contract.

The capture layer pins IDs and types before this mapper sees a record. Payment
Level selects one detail bundle using the same function as manual import. This
mapper never adds the detail amount to the request total or chooses an inactive
group. Source rows remain unpublished until staging and financial preparation
complete.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from costflow.constants import SOURCE_PAYMENT_LARK
from costflow.integrations import legacy_lark_ramp_transformer
from costflow.integrations.lark_business_mapping import lark_text_value
from costflow.integrations.payment_details import select_payment_details
from costflow.integrations.source_ingestion import (
    LEGACY_TOTAL_TO_FLOW,
    PAYMENT_LEVEL_TO_FLOW_TYPE,
    flow_row_from_legacy_total,
)
from costflow.services.source_delta import normalized_source_row

from .lark_source_identity import request_number

MAPPER_VERSION = "lark-payment-level-fields-v1"


def _text(value) -> str:
    if value is None:
        return ""
    try:
        return lark_text_value(value).strip()
    except ValueError:
        raise ValueError("payment_api_text_unreadable") from None


def _total(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("payment_api_total_unreadable")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("payment_api_total_unreadable") from None
    if not amount.is_finite() or len(amount.as_tuple().digits) > 24:
        raise ValueError("payment_api_total_unreadable")
    return format(amount, "f")


def map_payment_record(source_key: str, record: dict) -> dict:
    """Normalize one projected Base record; never infer a missing money cell."""
    if source_key != SOURCE_PAYMENT_LARK or not isinstance(record, dict):
        raise ValueError("payment_api_source_invalid")
    fields = record.get("fields")
    if not isinstance(fields, dict):
        raise ValueError("payment_api_fields_invalid")
    number = _text(fields.get("Request No."))
    if not request_number(number) or len(number.encode("utf-8")) > 256:
        raise ValueError("payment_api_number_missing")
    if "Confirm Total Amount" not in fields:
        raise ValueError("payment_api_total_missing")
    amount = _total(fields["Confirm Total Amount"])
    level = _text(fields.get("Level"))
    decoded = {}
    for key, value in fields.items():
        if key.startswith("Payment Details") or key == "Cost Code":
            decoded[key] = _text(value)
    try:
        selection = select_payment_details(level, decoded)
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    chosen = selection.fields
    project = chosen.get("project", "")
    reason = chosen.get("reason for payment", "")
    door = legacy_lark_ramp_transformer.get_door_address(project)
    fallback = legacy_lark_ramp_transformer.get_door(reason) if not door else ""
    values = {
        "request_no": number,
        "status": _text(fields.get("Status")),
        "desc_project": project,
        "desc_reason": reason,
        "desc_details": "",
        "desc_cost_code": selection.cost_code,
        "payer": "",
        "payee": _text(fields.get("Payee Name")),
        "amount": amount,
        "flow_split_amount": chosen.get("amount", ""),
        "d_door_numbers": door,
        "fg_door_numbers": fallback,
        "desc_project_addr": door or fallback,
    }
    raw = {header: values.get(key, "") for header, key in LEGACY_TOTAL_TO_FLOW.items()}
    row = flow_row_from_legacy_total(raw, source_key, "", 0, 0)
    row["source_sheet"] = "Payment Request 2026"
    row["flow_type"] = PAYMENT_LEVEL_TO_FLOW_TYPE.get(level.casefold(), "Payment Lark")
    row["raw_json"] = json.loads(row["raw_json"]) | {
        "__lark_source_level": level,
        "__payment_detail_selection": {
            "group": selection.group,
            "observed_groups": selection.observed_groups,
        },
    }
    return normalized_source_row(row)
