"""Pure original-form input checks, shared by recognition and receipt reporting.

This is not import authority, a source-row mapper, or an edit restriction.
The existing source binders retain the persisted identity and total. A pending
input never makes an old manual value invalid or authorizes a replacement.
"""
import hashlib
import json
from dataclasses import dataclass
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
from costflow.services.original_form_input_summary import INPUT_CATEGORIES, TOTAL_CHANGED_REASONS

ORIGINAL_FORM_SCHEMA = "costflow.original-form.v1"


@lru_cache(maxsize=4)
def original_form_adapter(source_id):
    specs = json.loads(Path(__file__).with_name("original_form_whitelist.json").read_text(encoding="utf-8"))
    spec = specs[source_id]
    if source_id == "payment":
        return PaymentOriginalAdapter(spec["fields"], spec)
    return SpeedOriginalAdapter(spec["fields"], spec, source_id)


@dataclass(frozen=True)
class OriginalFormInput:
    source_identity: tuple[str, str]
    total_minor: int | None
    normalized_source: dict
    structured_details: tuple | None = None
    contract_supplier: str | None = None
    reasons: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    native_instance: bool = False

    @property
    def input_categories(self):
        categories = set()
        for reason in self.reasons:
            if reason in TOTAL_CHANGED_REASONS:
                categories.add("source_total_changed")
            elif reason in {"original_form:source_currency_unsupported_or_ambiguous",
                            "original_form:speed_approval_currency_unverified"}:
                categories.add("currency")
            elif not reason.startswith("original_form:") or reason in {
                    "original_form:payment_request_identity_mismatch", "original_form:speed_request_identity_mismatch"}:
                categories.add("binding")
            else:
                categories.add("source_fields")
        # A missing supplier is a separate observation. Recognition keeps its
        # existing unresolved-supplier behavior rather than inventing a payee.
        if not self.reasons and self.source_identity[0] == "payment_lark" and not self.contract_supplier:
            categories.add("supplier")
        return tuple(category for category in INPUT_CATEGORIES if category in categories)


def bind_original_form_input(source):
    """Use the existing decode/bind rules without resolving projects or writing."""
    identity = (str(source.get("source_key") or ""), str(source.get("source_record_id") or ""))
    try:
        total = money_minor(source.get("amount"))
    except ValueError:
        total = None

    def pending(reason):
        return OriginalFormInput(identity, total, source, reasons=(reason,))

    if not all(identity) or source.get("is_deleted", 0) not in (0, False, None):
        return pending("source_identity_missing_or_inactive")
    structured, supplier, normalized = None, None, source
    diagnostics = []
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
        from .native_approval_source import CHANNELS, SCHEMA
        if isinstance(packet, dict) and packet.get("schema") == SCHEMA:
            unmarked_inactive = (packet.get("unmarked_inactive_amount") is True and packet.get("currency") == ""
                                 and source.get("status") in {"Rejected", "Recalled"})
            if (packet.get("source_identity") != list(identity) or CHANNELS.get(packet.get("approval_code")) != channel
                    or packet.get("request_no") != source.get("request_no") or packet.get("total_minor") != total
                    or not packet.get("instance_code") or not packet.get("tenant_key")
                    or (packet.get("currency") != "USD" and not unmarked_inactive)):
                return pending("original_form_binding_unverified")
            return OriginalFormInput(identity, total, source, packet["native_details"], packet["contract_supplier"],
                                     native_instance=True)
        if not isinstance(packet, dict) or packet.get("schema") != ORIGINAL_FORM_SCHEMA:
            return pending("original_form_evidence_missing")
        if packet.get("source_identity") != list(identity) or packet.get("unique_request_match") is not True:
            return pending("original_form_binding_unverified")
        source_id = packet.get("source_id")
        allowed = {"payment"} if channel == "payment_lark" else {"speed_1", "speed_2", "speed_3"}
        if source_id not in allowed:
            return pending("original_form_source_mismatch")
        record = packet.get("record")
        if not isinstance(record, dict) or not record.get("record_id"):
            return pending("original_form_record_missing")
        try:
            decoded = (original_form_adapter(source_id).decode(record, approval_evidence=packet.get("currency_evidence"))
                       if channel == "speed_lark" else original_form_adapter(source_id).decode(record))
            if channel == "payment_lark":
                normalized = bind_existing_payment_source(decoded, source)
                if packet.get("native_detail_issue"):
                    return pending("original_form:native_payment_detail_requires_review")
                if packet.get("native_details"):
                    structured = packet["native_details"]
                if isinstance(raw, dict) and "__payment_capture_new_only" in raw:
                    # A manual capture file is a restrictive pending input, not
                    # official evidence. A later official capture must still be
                    # the exact original provider record and collected values.
                    file_input = raw.get("__payment_capture_file") or {}
                    if not isinstance(file_input, dict):
                        return pending("payment_capture_source_changed_repreview")
                    provider = file_input.get("provider_identity", ())
                    digest = hashlib.sha256(json.dumps(decoded.original_fields, ensure_ascii=False,
                        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                    if (not isinstance(provider, (list, tuple)) or len(provider) != 5
                            or tuple(provider[-2:]) != (decoded.source_table, decoded.api_record_id)
                            or file_input.get("record_sha256") != digest):
                        return pending("payment_capture_source_changed_repreview")
                supplier = ""
                if packet.get("supplier_evidence") is not None:
                    try:
                        supplier = verified_payment_contract_supplier(
                            packet["supplier_evidence"], packet.get("index"), decoded.request_no)
                    except ValueError as exc:
                        diagnostics.append(str(exc))
            else:
                normalized = bind_existing_speed_source(decoded, source)
                if packet.get("native_detail_issue"):
                    return pending("original_form:native_speed_detail_requires_review")
                structured = packet.get("native_details") or decoded.structured_details
        except (KeyError, TypeError, ValueError) as exc:
            return pending("original_form:" + str(exc))
    elif channel != "ramp":
        return pending("source_channel_unsupported")
    return OriginalFormInput(identity, total, normalized, structured, supplier, (), tuple(diagnostics))


def has_original_form_input(source):
    """Route official packets or restrictive pending-file inputs to validation.

    Malformed/present packets must be held by the shared binder, not fall back
    to legacy splitting. A new-only capture-file marker also requires official
    evidence; it never supplies that evidence. Other rows keep their legacy path.
    """
    if source.get("source_key") not in {"payment_lark", "speed_lark"}:
        return False
    if "original_form" in source:
        return True
    raw = source.get("raw_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return False
    return isinstance(raw, dict) and ("_original_form" in raw
        or source.get("source_key") == "payment_lark" and "__payment_capture_new_only" in raw)
