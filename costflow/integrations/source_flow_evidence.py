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


_PAY_TO_LINE = re.compile(
    r"^(?:pay(?:ee| to)|to pay|supplier|vendor|sub(?:contractor)?|收款(?:人|单位)|供应商)\s*[:：]\s*(.+)$", re.I)
_OTHER_PARTY = re.compile(
    r"^(?:bill(?:ed)? to|ship to|customer|insured|beneficiary|remit to|owner|project(?: address)?|"
    r"contact|architect|prepared (?:by|for)|attention|address|email)\b", re.I)
_INVOICE_LINE = re.compile(
    r"^\s*(?:(?:invoice|contract|payment) (?:amount|price|no\.?|number)|contract|amount due|"
    r"scope of work(?:\s*(?:&|and)\s*contract)?|payment details)\s*[:：]", re.I)


def _numeric_merchant(source, name):
    """A processor's named merchant is distinct from an approval's numeric amount."""
    if source.get("source_key") != "ramp" or not str(name or "").strip().isdecimal():
        return False
    raw = source.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    metadata = (raw.get("canonical_fields") or raw.get("canonical") or {}) if isinstance(raw, dict) else {}
    values = raw.get("raw_values") if isinstance(raw, dict) else None
    return (isinstance(values, dict) and str(values.get("Merchant Name") or "").strip() == str(name).strip()
            and isinstance(metadata, dict) and str(metadata.get("merchant_name") or "").strip() == str(name).strip()
            and bool(str(metadata.get("ramp_category") or "").strip())
            and str(metadata.get("ramp_category")).strip().casefold() not in {"other", "uncategorized", "unknown"})


def _project_used_as_supplier(name, bound):
    """An abbreviated number/street needs independent project evidence."""
    from costflow.project_map import _PAYEE_ORGANIZATION, _name_key

    key = _name_key(name)
    if (not re.fullmatch(r"\d+[a-z]?\s+[a-z]+(?:\s+[a-z]+){0,3}", key)
            or _PAYEE_ORGANIZATION.search(key) or bound.reasons):
        return False
    return any(key == _name_key(line) for detail in bound.structured_details or ()
               if isinstance(detail, dict) for field in ("project", "header_project")
               for line in str(detail.get(field) or "").splitlines())


def invoice_supplier_name(bound, resolver):
    """Read only role-bound or corroborated supplier lines from authenticated details."""
    if not bound.native_instance or bound.reasons or not bound.structured_details or resolver is None:
        return ""
    from costflow.project_map import _name_key, non_supplier_label

    observations = {}
    for detail in bound.structured_details:
        if not isinstance(detail, dict):
            return ""
        found = {}
        header = detail.get("header_text") or {}
        fields = [detail.get("project"), detail.get("work_description")]
        if isinstance(header, dict):
            fields.extend(value for key, value in header.items() if str(key).strip().casefold() == "reason for payment")
        for field in fields:
            lines = [line.strip() for line in str(field or "").splitlines() if line.strip()]
            if not lines:
                continue
            invoice_context = any(_INVOICE_LINE.match(line) for line in lines)
            for i, line in enumerate(lines):
                explicit = _PAY_TO_LINE.fullmatch(line)
                label = explicit[1].strip() if explicit else line
                if (not label or len(label) > 150 or non_supplier_label(label) or _OTHER_PARTY.match(label)
                        or _INVOICE_LINE.match(label) or _project_used_as_supplier(label, bound)
                        or re.search(r"[:：@\n]|https?://", label, re.I)):
                    continue
                if not explicit:
                    # Issuer at top, or directly below a job address/payment header.
                    after_context = (i == 1 and (non_supplier_label(lines[0]) or _project_used_as_supplier(lines[0], bound)
                                                  or re.match(r"^\d+(?:\.\d+)?\s*%", lines[0])))
                    named_crew = bool(after_context and re.fullmatch(r"[\u3400-\u9fff]{2,25}(?:工队|施工队)", label))
                    if not named_crew:
                        if not invoice_context or not (i == 0 or after_context):
                            continue
                        contact = re.sub(r"\s+\([^()]+\)$", "", label)
                        literal_names = getattr(getattr(resolver, "index", None), "by_name_lower", {})
                        match = resolver.resolve(label)
                        # Some invoices give a trade name followed by its named contact.
                        issuer, dash, person = label.partition(" - ")
                        issuer_contact = (dash and _name_key(person) in literal_names
                            and re.fullmatch(r"[^\W\d_]+(?:[ '-][^\W\d_]+){1,4}", person)
                            and re.search(r"\b(?:electrical|construction|builders?|plumbing|roofing|engineering)\b",
                                          issuer, re.I))
                        legal_name = re.fullmatch(r"[\w '&.,’()/-]+\b(?:inc\.?|llc\.?|corp\.?|ltd\.?|incorporated)", label, re.I)
                        if not (_name_key(label) in literal_names or _name_key(contact) in literal_names
                                or match.state == "confirmed" and match.method in {"exact_name", "normalized"}
                                or legal_name or issuer_contact):
                            continue
                found[_name_key(label)] = label
        if len(found) != 1:
            return ""
        observations.update(found)
    return next(iter(observations.values())) if len(observations) == 1 else ""


def _bound_supplier_fallback(source, bound, resolver):
    from costflow.project_map import _name_key, non_supplier_label

    issuer = invoice_supplier_name(bound, resolver)
    linked = str(source.get("linked_supplier_name") or "").strip()
    if (bound.reasons or not bound.native_instance or source.get("source_key") != "speed_lark"
            or non_supplier_label(linked) or _project_used_as_supplier(linked, bound)):
        return issuer
    if issuer and _name_key(issuer) != _name_key(linked):
        return ""
    return linked


def observed_supplier_name(source, resolver):
    """Prefer the actual recipient and consult native evidence for an invalid entry."""
    from costflow.project_map import non_supplier_label

    name = source_supplier_name(source)
    if source.get("source_key") in {"payment_lark", "speed_lark"}:
        # Parsing a bound packet is necessary for a short address only.
        if non_supplier_label(name) or re.match(r"^\s*\d+\s+", str(name or "")):
            bound = bind_original_form_input(source)
            if non_supplier_label(name) or _project_used_as_supplier(name, bound):
                supplier = bound.contract_supplier
                if supplier and not non_supplier_label(supplier) and not _project_used_as_supplier(supplier, bound):
                    return supplier
                return _bound_supplier_fallback(source, bound, resolver)
    if non_supplier_label(name) and not _numeric_merchant(source, name):
        return ""
    if source.get("source_key") == "ramp" and resolver is not None:
        from .ramp_supplier_evidence import ramp_observed_supplier

        return ramp_observed_supplier(source, resolver, name)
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

        if non_supplier_label(supplier) or _project_used_as_supplier(supplier, bound):
            supplier = _bound_supplier_fallback(source, bound, vendor_resolver)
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
