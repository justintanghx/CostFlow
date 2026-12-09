"""One original-form evidence adapter for server, client, and export recognition."""

import json
import re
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


def invoice_supplier_name(bound, resolver):
    """Read an issuer line from a source-bound native invoice detail.

    The first line may be a job address followed by the supplier on its own
    line. A directory spelling corroborates the observation only; the normal
    resolver still decides whether an identity can be assigned.
    """
    if not bound.native_instance or bound.reasons or not bound.structured_details or resolver is None:
        return ""
    from costflow.project_map import non_supplier_label

    observations = {}
    for detail in bound.structured_details:
        if not isinstance(detail, dict):
            return ""
        found = {}
        for field in ("project", "work_description"):
            lines = [line.strip() for line in str(detail.get(field) or "").splitlines() if line.strip()]
            if len(lines) < 2 or not re.search(
                r"(?im)^\s*(?:(?:invoice|contract|payment) amount|invoice (?:no\.?|number))\s*:", "\n".join(lines)
            ):
                continue
            label = lines[0]
            if field == "project" and re.match(r"^\d+(?:\s*[-&/]\s*\d+)*\s+[^\W\d_]", label):
                label = lines[1]
            if (not label or len(label) > 150 or non_supplier_label(label)
                    or re.search(r"(?i)^(?:bill(?:ed)? to|ship to|customer|insured|beneficiary|remit to)\b", label)):
                continue
            # A contact's parenthetical trade name is part of the observation.
            contact = re.sub(r"\s+\([^()]+\)$", "", label)
            literal_names = getattr(getattr(resolver, "index", None), "by_name_lower", {})
            match = resolver.resolve(label)
            if (label.casefold() in literal_names or
                    (contact != label and contact.casefold() in literal_names) or
                    (match.state == "confirmed" and match.method in {"exact_name", "normalized"})):
                found[label.casefold()] = label
        if len(found) != 1:
            return ""
        observations.update(found)
    return next(iter(observations.values())) if len(observations) == 1 else ""


def observed_supplier_name(source, resolver):
    """Use native invoice evidence only when the normal supplier field lacks a name."""
    from costflow.project_map import non_supplier_label

    name = source_supplier_name(source)
    if (source.get("source_key") in {"payment_lark", "speed_lark"}
            and (not str(name or "").strip() or non_supplier_label(name))):
        return invoice_supplier_name(bind_original_form_input(source), resolver) or name
    return name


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
    supplier = bound.contract_supplier
    if bound.native_instance:
        from costflow.project_map import non_supplier_label

        if not supplier or non_supplier_label(supplier):
            supplier = invoice_supplier_name(bound, vendor_resolver) or supplier
    result = adapt_source_transaction(
        bound.normalized_source,
        project_resolver=project_resolver,
        vendor_resolver=vendor_resolver,
        code_index=code_index,
        structured_details=bound.structured_details,
        contract_supplier=supplier,
        native_instance=bound.native_instance,
    )
    return replace(
        result,
        raw_source=original,
        diagnostics=tuple(dict.fromkeys((*result.diagnostics, *bound.diagnostics))),
    )
