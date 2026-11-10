"""Read original source transactions into conserved, source-bound flow details.

This adapter never loads split_rows or inferred prior allocations. A caller may
supply structured rows only after decoding a verified upstream detail schema.
"""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from costflow.project_map import expanded_address_cores
from costflow.services.budget_recognition import recognize_split_cost_code
from costflow.services.contract_source_allocation import FlowDetail, money_minor
from costflow.services.cost_code_utils import (
    dictionary_cost_code,
    source_cost_code_items,
    source_has_code,
)


@dataclass(frozen=True)
class SourceFlowResult:
    source_identity: tuple[str, str]
    total_minor: int | None
    details: tuple[FlowDetail, ...]
    reasons: tuple[str, ...]
    raw_source: dict[str, Any]
    raw_details: tuple[dict[str, Any], ...]
    diagnostics: tuple[str, ...] = ()

    @property
    def ready(self):
        return not self.reasons


def _positions(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    if value is None or value == "":
        return []
    return str(value).split("|")


def adapt_source_transaction(
    source,
    *,
    project_resolver,
    vendor_resolver,
    code_index,
    structured_details=None,
    supplier_from_raw=None,
    contract_supplier=None,
):
    """Return source evidence plus FlowDetail rows or explicit pending reasons.

    structured_details, when supplied, is an ordered sequence of dictionaries
    with source_item_id, project, code, work_description, amount, and optional
    supplier. It is supplied by a verified source-schema decoder, not discovered
    by probing arbitrary JSON keys. Missing structured values do not fall back
    to an old generated split or distribute the transaction total.

    contract_supplier is a separately verified supplier name from an original
    approval or linked vendor form. It is not the payment recipient and never
    replaces source.payee. A supplied empty/invalid name remains unresolved.
    """
    raw = deepcopy(source)
    channel = str(source.get("source_key") or "").strip()
    identity = str(source.get("source_record_id") or "").strip()
    # No row number, date, or display description is an alternate identity.
    reasons = []
    diagnostics = []
    if not channel or not identity:
        reasons.append("source_identity_missing")
    try:
        total = money_minor(source.get("amount"))
    except ValueError:
        total = None
        reasons.append("source_total_missing_or_invalid")
    vendor_raw = source.get("payee") or ""
    if not vendor_raw and supplier_from_raw is not None:
        vendor_raw = supplier_from_raw(raw)
    if contract_supplier is not None:
        if not isinstance(contract_supplier, str):
            reasons.append("contract_supplier_invalid")
            vendor_raw = ""
        else:
            vendor_raw = contract_supplier.strip()

    if structured_details is not None:
        if not isinstance(structured_details, (list, tuple)) or not structured_details:
            reasons.append("structured_details_empty_or_invalid")
            entries = []
        elif not all(isinstance(item, dict) for item in structured_details):
            reasons.append("structured_detail_not_object")
            entries = []
        else:
            entries = deepcopy(list(structured_details))
    else:
        amounts = _positions(source.get("flow_split_amount"))
        if not amounts:
            amounts = [source.get("amount")]
        codes = source_cost_code_items(source.get("sw_cost_code"), preserve_empty=True)
        projects = _positions(source.get("sw_project_addr"))
        work = _positions(source.get("desc_details"))
        if not work:
            work = _positions(source.get("desc_reason"))
        count = len(amounts)
        for name, values in (("codes", codes), ("projects", projects)):
            if len(values) not in (0, 1, count):
                reasons.append(name + "_amount_position_conflict")
        if count == 1 and (len(codes) > 1 or len(projects) > 1):
            reasons.append("multiple_items_without_real_amounts")

        # Descriptions cannot create additional rows or displace explicit amounts.
        def at(values, pos):
            return values[pos] if len(values) == count else (values[0] if len(values) == 1 else "")

        entries = [
            {
                "source_item_id": str(pos),
                "project": at(projects, pos),
                "code": at(codes, pos),
                "work_description": at(work, pos),
                "amount": amount,
            }
            for pos, amount in enumerate(amounts)
        ]
        if len(work) not in (0, 1, count):
            reasons.append("description_amount_position_conflict")
    details = []
    item_ids = set()
    for pos, entry in enumerate(entries):
        item_id = str(entry.get("source_item_id") or "")
        if not item_id or item_id in item_ids:
            reasons.append(f"item:{pos}:identity_missing_or_duplicate")
        item_ids.add(item_id)
        try:
            amount = money_minor(entry.get("amount"))
        except ValueError:
            reasons.append(f"item:{pos}:amount_missing_or_invalid")
            continue
        project_raw = str(entry.get("project") or "")
        variants = expanded_address_cores(project_raw)
        probes = variants if len(variants) > 1 else [project_raw]
        resolved = [project_resolver.resolve_token(probe) for probe in probes]
        project_ids = {
            result.project_id
            for result in resolved
            if result.state in {"confirmed", "suggested"} and result.project_id
        }
        complete = all(
            result.state in {"confirmed", "suggested"} and result.project_id for result in resolved
        )
        project_id = next(iter(project_ids)) if len(project_ids) == 1 and complete else ""
        if len(project_ids) > 1:
            reasons.append(f"item:{pos}:multiple_projects_without_item_amounts")
        if not project_id:
            reasons.append(f"item:{pos}:project_unresolved")
        vendor = vendor_resolver.resolve(str(entry.get("supplier") or vendor_raw))
        vendor_id = vendor.vendor_id if vendor.state == "confirmed" else ""
        if not vendor_id:
            diagnostics.append(f"item:{pos}:supplier_unresolved")
        original_code = entry.get("code") or ""
        work = str(entry.get("work_description") or "")
        if source_has_code(original_code):
            code = dictionary_cost_code(original_code, code_index)
            if not code:
                if len(source_cost_code_items(original_code)) > 1:
                    reasons.append(f"item:{pos}:multiple_codes_without_item_amounts")
                else:
                    diagnostics.append(f"item:{pos}:code_unrecognized")
        else:
            code, _, _ = recognize_split_cost_code(original_code, work, code_index)
        details.append(
            FlowDetail(
                f"{channel}:{identity}:{item_id}",
                project_id,
                vendor_id,
                amount,
                code,
                work,
            )
        )
    if total is not None and sum(item.amount_minor for item in details) != total:
        reasons.append("detail_total_mismatch")
    return SourceFlowResult(
        (channel, identity),
        total,
        tuple(details),
        tuple(dict.fromkeys(reasons)),
        raw,
        tuple(deepcopy(entries)),
        tuple(diagnostics),
    )
