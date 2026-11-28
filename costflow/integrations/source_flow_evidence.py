"""One original-form evidence adapter for server, client, and export recognition."""

import json
from copy import deepcopy
from dataclasses import replace

from costflow.integrations.original_form_input_status import (
    ORIGINAL_FORM_SCHEMA,
    bind_original_form_input,
)
from costflow.integrations.original_form_input_status import (
    original_form_adapter as _adapter,
)
from costflow.integrations.payment_original_source import verified_payment_contract_supplier
from costflow.services.contract_source_allocation import money_minor
from costflow.services.source_flow_details import SourceFlowResult, adapt_source_transaction


def source_currency_blocking_reason(source):
    """Only a source-bound observed non-USD/ambiguous currency blocks USD.

    Missing evidence, project/code recognition failures and missing suppliers
    are not evidence of another currency. Never alter source or manual cells.
    """
    if source.get("source_key") != "speed_lark" or source.get("is_deleted", 0) not in (0, False, None):
        return ""
    raw = source.get("raw_json") or {}
    try:
        if isinstance(raw, str):
            raw = json.loads(raw)
        packet = source.get("original_form")
        if packet is None and isinstance(raw, dict):
            packet = raw.get("_original_form")
        identity = ["speed_lark", str(source.get("source_record_id") or "")]
        if (not identity[1] or not isinstance(packet, dict) or packet.get("schema") != ORIGINAL_FORM_SCHEMA
                or packet.get("source_identity") != identity or packet.get("unique_request_match") is not True
                or packet.get("source_id") not in {"speed_1", "speed_2", "speed_3"}):
            return ""
        record = packet["record"]
        decoded = _adapter(packet["source_id"]).decode(record)
        if (decoded.request_no != str(source.get("request_no") or "").strip()
                or money_minor(decoded.normalized_fields.get("amount")) != money_minor(source.get("amount"))):
            return ""
        if "source_currency_unsupported_or_ambiguous" not in decoded.reasons:
            return ""
        if packet.get("currency_evidence") is not None:
            from costflow.integrations.speed_original_source import verified_speed_currency
            try:
                verified_speed_currency(packet["currency_evidence"], record=record,
                    table_id=decoded.source_table, request_no=decoded.request_no,
                    amount=decoded.normalized_fields.get("amount"))
                return ""
            except ValueError:
                pass
        return "source_currency_unsupported_or_ambiguous"
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""


def source_supplier_name(source):
    """Return the observed supplier for shared recognition, not a new payee.

    Payment evidence is bound to the source identity and exact approval number.
    A present but invalid packet never falls back to a different recipient.
    """
    if source.get("source_key") != "payment_lark":
        return source.get("payee") or ""
    raw = source.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    packet = source.get("original_form")
    if packet is None and isinstance(raw, dict):
        packet = raw.get("_original_form")
    if packet is None:
        return source.get("payee") or ""
    from .native_approval_source import SCHEMA
    if isinstance(packet, dict) and packet.get("schema") == SCHEMA:
        return bind_original_form_input(source).contract_supplier or ""
    if (not isinstance(packet, dict) or packet.get("schema") != ORIGINAL_FORM_SCHEMA
            or packet.get("source_id") != "payment" or packet.get("unique_request_match") is not True
            or packet.get("source_identity") != ["payment_lark", str(source.get("source_record_id") or "")]):
        return ""
    try:
        return verified_payment_contract_supplier(
            packet.get("supplier_evidence"), packet.get("index"), str(source.get("request_no") or "")
        )
    except (TypeError, ValueError, KeyError):
        return ""


def source_form_flow_result(source, *, project_resolver, vendor_resolver, code_index):
    """Use original observations, never old generated split rows or manual totals.

    A Lark cache is accepted only for its exact source identity and a unique
    request binding established over the complete source capture. API-only rows
    do not create new flows. Invalid evidence retains a pending original total.
    """
    original = deepcopy(source)
    bound = bind_original_form_input(source)
    if bound.reasons:
        return SourceFlowResult(bound.source_identity, bound.total_minor, (), bound.reasons, original, ())
    result = adapt_source_transaction(
        bound.normalized_source,
        project_resolver=project_resolver,
        vendor_resolver=vendor_resolver,
        code_index=code_index,
        structured_details=bound.structured_details,
        contract_supplier=bound.contract_supplier,
        native_instance=bound.native_instance,
    )
    return replace(
        result,
        raw_source=original,
        diagnostics=tuple(dict.fromkeys((*result.diagnostics, *bound.diagnostics))),
    )
