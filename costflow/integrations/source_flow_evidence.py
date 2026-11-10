"""One original-form evidence adapter for server, client, and export recognition."""

import json
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from costflow.integrations.payment_original_source import (
    PaymentOriginalAdapter,
    bind_existing_payment_source,
    verified_payment_contract_supplier,
)
from costflow.integrations.speed_original_source import (
    SpeedOriginalAdapter,
    bind_existing_speed_source,
)
from costflow.services.contract_source_allocation import money_minor
from costflow.services.source_flow_details import SourceFlowResult, adapt_source_transaction

ORIGINAL_FORM_SCHEMA = "costflow.original-form.v1"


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


@lru_cache(maxsize=4)
def _adapter(source_id):
    specs = json.loads(
        Path(__file__).with_name("original_form_whitelist.json").read_text(encoding="utf-8")
    )
    spec = specs[source_id]
    if source_id == "payment":
        return PaymentOriginalAdapter(spec["fields"], spec)
    return SpeedOriginalAdapter(spec["fields"], spec, source_id)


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
    identity = (str(source.get("source_key") or ""), str(source.get("source_record_id") or ""))
    try:
        total = money_minor(source.get("amount"))
    except ValueError:
        total = None

    def pending(reason):
        return SourceFlowResult(identity, total, (), (reason,), original, ())

    if not all(identity) or source.get("is_deleted", 0) not in (0, False, None):
        return pending("source_identity_missing_or_inactive")
    structured = None
    diagnostics = []
    supplier = None
    normalized = source
    channel = identity[0]
    if channel in {"payment_lark", "speed_lark"}:
        raw = source.get("raw_json")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return pending("source_raw_json_invalid")
        packet = source.get("original_form")
        if packet is None:
            packet = raw.get("_original_form") if isinstance(raw, dict) else None
        if not isinstance(packet, dict) or packet.get("schema") != ORIGINAL_FORM_SCHEMA:
            return pending("original_form_evidence_missing")
        if (
            packet.get("source_identity") != list(identity)
            or packet.get("unique_request_match") is not True
        ):
            return pending("original_form_binding_unverified")
        source_id = packet.get("source_id")
        allowed = {"payment"} if channel == "payment_lark" else {"speed_1", "speed_2", "speed_3"}
        if source_id not in allowed:
            return pending("original_form_source_mismatch")
        record = packet.get("record")
        if not isinstance(record, dict) or not record.get("record_id"):
            return pending("original_form_record_missing")
        try:
            decoded = (_adapter(source_id).decode(record, approval_evidence=packet.get("currency_evidence"))
                       if channel == "speed_lark" else _adapter(source_id).decode(record))
            if channel == "payment_lark":
                normalized = bind_existing_payment_source(decoded, source)
                # Payee Name is a recipient, not a substitute for missing Vendor Name.
                supplier = ""
                if packet.get("supplier_evidence") is not None:
                    try:
                        supplier = verified_payment_contract_supplier(
                            packet["supplier_evidence"], packet.get("index"), decoded.request_no
                        )
                    except ValueError as exc:
                        diagnostics.append(str(exc))
            else:
                normalized = bind_existing_speed_source(decoded, source)
                structured = decoded.structured_details
        except (KeyError, TypeError, ValueError) as exc:
            return pending("original_form:" + str(exc))
    elif channel != "ramp":
        return pending("source_channel_unsupported")
    result = adapt_source_transaction(
        normalized,
        project_resolver=project_resolver,
        vendor_resolver=vendor_resolver,
        code_index=code_index,
        structured_details=structured,
        contract_supplier=supplier,
    )
    return replace(
        result,
        raw_source=original,
        diagnostics=tuple(dict.fromkeys((*result.diagnostics, *diagnostics))),
    )
