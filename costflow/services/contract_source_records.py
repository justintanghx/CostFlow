"""Persistable source-contract evidence shared by import and cost consumers.

The payload is stored in the existing ledger raw_json, alongside the untouched
provider record. It does not perform writes or authorize a ledger replacement.
"""

import hashlib
import json
from copy import deepcopy
from dataclasses import asdict, replace
from uuid import NAMESPACE_URL, uuid5

from costflow.services.contract_award_status import is_awarded
from costflow.services.contract_source_allocation import (
    ContractDetail,
    ContractEligibility,
    SourceContract,
    assess_contract,
    billing_part,
    money_minor,
    source_supplier_name_key,
)
from costflow.services.contract_source_dedup import classify_source_duplicates

SOURCE_CONTRACT_SCHEMA = "costflow.source-contract.v1"


def source_contract_id(identity, *, line=False, source_item_id=None):
    """Reuse the existing import's source-bound UUID5 namespace and digest.

    A single detail retains the historical line ID. Multiple real details need
    provider item identities, not row order, amounts, or a transaction date.
    """
    if (
        not isinstance(identity, (list, tuple))
        or len(identity) != 5
        or any(not isinstance(value, str) or not value.strip() for value in identity)
    ):
        raise ValueError("contract_source_identity_invalid")
    key = list(identity)
    if source_item_id is not None:
        if not line or not isinstance(source_item_id, str) or not source_item_id:
            raise ValueError("contract_source_item_identity_invalid")
        key.append(source_item_id)
    digest = hashlib.sha256(
        json.dumps(
            key, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()
    kind = "contract_ledger_line" if line else "contract_ledger"
    return str(uuid5(NAMESPACE_URL, f"costflow:local:{kind}:{digest}"))


def _observed_supplier(evidence, raw_record):
    if evidence is None:
        return "", False
    if (type(evidence) is not dict or set(evidence) != {"name", "field", "match_review"}
            or type(evidence["field"]) is not str or not evidence["field"]
            or type(evidence["match_review"]) is not bool
            or not source_supplier_name_key(evidence["name"])):
        raise ValueError("contract_source_supplier_invalid")
    raw_fields = raw_record.get("fields") if isinstance(raw_record, dict) else None
    source_cell = raw_fields.get(evidence["field"]) if isinstance(raw_fields, dict) else None
    if not isinstance(source_cell, str) or source_cell.strip() != evidence["name"]:
        raise ValueError("contract_source_supplier_not_observed")
    return evidence["name"], evidence["match_review"]


def source_contract_packet(mapped, duplicate, dictionary):
    """Keep every mapped source, with explicit eligibility and duplicate state."""
    identity = tuple(mapped["source_identity"])
    if duplicate.source_identity != identity:
        raise ValueError("contract_duplicate_decision_identity_mismatch")
    cid = source_contract_id(identity)
    reasons = [
        str(issue)
        for issue in mapped.get("issues", ())
        if not str(issue).startswith(("date:", "proposals:", "contract_attachments:"))
    ]
    if mapped.get("eligible") is not True:
        reasons.append("source_mapping_ineligible")
    if mapped.get("raw_record", {}).get("record_id") != identity[-1]:
        raise ValueError("contract_source_raw_identity_mismatch")
    total = None
    try:
        total = money_minor(mapped.get("amount"))
    except ValueError:
        reasons.append("contract_total_missing_or_invalid")
    details = []
    observed = mapped.get("details", ())
    for detail in observed:
        item_id = detail.get("source_item_id") if len(observed) > 1 else None
        if len(observed) > 1 and not item_id:
            reasons.append("detail_source_item_identity_missing")
            line_id = ""
        else:
            line_id = source_contract_id(identity, line=True, source_item_id=item_id)
        try:
            amount = money_minor(detail.get("amount"))
        except ValueError:
            amount = None
        details.append(
            ContractDetail(
                line_id,
                str(detail.get("project_id") or ""),
                str(detail.get("code") or ""),
                amount,
                str(detail.get("basis") or ""),
                str(detail.get("description") or ""),
            )
        )
    supplier_evidence = mapped.get("source_supplier")
    observed_name, match_review = _observed_supplier(supplier_evidence, mapped["raw_record"])
    contract = SourceContract(
        cid,
        "|".join(identity[:-1]),
        identity[-1],
        str(mapped.get("vendor_id") or ""),
        total,
        mapped.get("awarded"),
        tuple(str(project.get("project_id") or "") for project in mapped.get("projects", ())),
        tuple(mapped.get("codes", ())),
        tuple(details),
        bool(details) and not any(reason.startswith("details:") for reason in reasons),
        " | ".join(mapped.get("scope", ())),
        str(mapped.get("date_utc") or ""),
        mapped.get("change_order"),
        observed_name,
        match_review,
    )
    assessment = assess_contract(contract, frozenset(dictionary))
    reasons.extend(assessment.reasons)
    if duplicate.state in {"duplicate", "conflict"}:
        reasons.append("source_duplicate:" + duplicate.reason)
    packet_contract = asdict(contract)
    # Do not invalidate the bytes and reviewed hashes of existing ID-bound packets.
    packet_contract.pop("source_supplier_name")
    packet_contract.pop("source_supplier_match_review")
    packet_contract.pop("source_supplier_display_name")
    return {
        "schema": SOURCE_CONTRACT_SCHEMA,
        "source_identity": list(identity),
        "source_contract": packet_contract,
        **({"source_supplier": deepcopy(supplier_evidence)} if supplier_evidence is not None else {}),
        "pending_reasons": list(dict.fromkeys(reasons)),
        "duplicate": asdict(duplicate),
        "raw_record": deepcopy(mapped["raw_record"]),
        "display": {
            "vendor_name": mapped.get("vendor_name") or mapped.get("vendor_raw") or "",
            "project_names": {
                item["project_id"]: item.get("project_name", "")
                for item in mapped.get("projects", ())
            },
            "contracting_method": mapped.get("method", ""),
            "scope": deepcopy(mapped.get("scope", [])),
            **({"source_project_lot": mapped["source_project_lot"]} if mapped.get("source_project_lot") else {}),
            "proposals": deepcopy(mapped.get("proposals", [])),
            **({"preview_url": mapped["preview_url"]} if mapped.get("preview_url") else {}),
            "contract_attachments": deepcopy(mapped.get("contract_attachments", [])),
        },
    }


def mapped_contract_packets(mapped_rows, dictionary, *, reviewed_lots=None, current_source_hash=None):
    """Classify once across the complete capture; never drop pending records."""
    decisions = {item.source_identity: item for item in classify_source_duplicates(mapped_rows)}
    original = tuple(source_contract_packet(row, decisions[tuple(row["source_identity"])], dictionary)
                     for row in mapped_rows)
    if reviewed_lots is None:
        return original
    from .reviewed_contract_lots import ReviewedLotRegistry
    from .reviewed_contract_lots import digest as evidence_digest
    if type(reviewed_lots) is not ReviewedLotRegistry:
        raise ValueError("reviewed_lot_registry_type")
    evidence = reviewed_lots.partition(mapped_rows, original, current_source_hash=current_source_hash)
    # Only complete independently reviewed business groups are split. Remaining
    # rows retain the original complete-capture duplicate decisions unchanged.
    for row in mapped_rows:
        key = tuple(row["source_identity"])
        if key in evidence:
            decisions[key] = replace(classify_source_duplicates([row])[0],
                                     reason="reviewed_distinct_obligation")
    result = []
    for row in mapped_rows:
        key = tuple(row["source_identity"])
        packet = source_contract_packet(row, decisions[key], dictionary)
        if key in evidence:
            packet["reviewed_obligation"] = deepcopy(evidence[key])
            packet["reviewed_obligation_sha256"] = evidence_digest(evidence[key])
        result.append(packet)
    return tuple(result)


def source_contract_packet_from_raw(raw):
    """Return None only for absent source markers, never malformed evidence.

    Empty historical raw values mean no metadata. Nonempty invalid JSON and
    non-object metadata cannot safely prove that a source marker is absent.
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        if not raw.strip():
            return None
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ValueError("contract_source_raw_json_invalid") from exc
    if not isinstance(raw, dict):
        raise ValueError("contract_source_raw_object_required")
    if "_source_contract" not in raw:
        return None
    packet = raw["_source_contract"]
    if not isinstance(packet, dict):
        raise ValueError("contract_source_packet_schema_invalid")
    return packet


def assess_source_contract_packet(packet, *, contract_id, dictionary):
    """Revalidate stored source evidence against the current code dictionary."""
    if not isinstance(packet, dict) or packet.get("schema") != SOURCE_CONTRACT_SCHEMA:
        raise ValueError("contract_source_packet_schema_invalid")
    from .reviewed_contract_lots import validate_persisted_obligation
    validate_persisted_obligation(packet)
    identity = packet.get("source_identity")
    if source_contract_id(identity) != contract_id:
        raise ValueError("contract_source_packet_id_mismatch")
    data = packet.get("source_contract")
    if not isinstance(data, dict):
        raise ValueError("contract_source_packet_contract_invalid")
    try:
        data = deepcopy(data)
        data["details"] = tuple(ContractDetail(**line) for line in data["details"])
        data["projects"] = tuple(data["projects"])
        data["codes"] = tuple(data["codes"])
        if {"source_supplier_name", "source_supplier_match_review", "source_supplier_display_name"} & data.keys():
            raise ValueError("contract_source_supplier_duplicate_evidence")
        supplier_name, match_review = _observed_supplier(packet.get("source_supplier"), packet.get("raw_record"))
        if data.get("supplier_key") and match_review:
            raise ValueError("contract_source_supplier_conflicting_evidence")
        display = packet.get("display") or {}
        display_name = display.get("vendor_name") if data.get("supplier_key") and isinstance(display, dict) else ""
        # An ID-bound row competes for name uniqueness, but is never assigned by name.
        contract = SourceContract(**data, source_supplier_name=supplier_name,
            source_supplier_match_review=match_review,
            source_supplier_display_name=display_name if isinstance(display_name, str) else "")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("contract_source_packet_contract_invalid") from exc
    if (
        contract.contract_id != contract_id
        or contract.source_table != "|".join(identity[:-1])
        or contract.source_record_id != identity[-1]
    ):
        raise ValueError("contract_source_packet_identity_mismatch")
    retained = packet.get("pending_reasons")
    if not isinstance(retained, list) or any(
        not isinstance(reason, str) or not reason for reason in retained
    ):
        raise ValueError("contract_source_packet_reasons_invalid")
    assessed = assess_contract(contract, frozenset(dictionary))
    # Use the actual scope of work, never an attachment URL, price or ID.
    raw = packet.get("raw_record")
    fields = raw.get("fields") if isinstance(raw, dict) else None
    sow = fields.get("SOW") if isinstance(fields, dict) else None
    if isinstance(sow, list):
        sow = " ".join(p["text"] for p in sow if isinstance(p, dict) and isinstance(p.get("text"), str))
    part = billing_part(sow, scope=True) if isinstance(sow, str) and sow else ""
    return ContractEligibility(contract, tuple(dict.fromkeys((*retained, *assessed.reasons))), part)


def cost_eligible_contract_rows(rows, dictionary, *, complete_contract_rows=None):
    """Validate requested rows, and optionally their complete physical contracts.

    The complete input is read from storage, not reconstructed from the packet.
    A valid complete body cannot excuse a changed or duplicated requested slice.
    """
    rows = [dict(row) for row in rows]
    accepted = _cost_eligible_contract_rows(rows, dictionary)
    if complete_contract_rows is None:
        return accepted
    complete = _cost_eligible_contract_rows(complete_contract_rows, dictionary, require_complete=True)
    complete_by_id = {}
    for row in complete:
        cid = str(row.get("contract_id") or row.get("id") or "")
        complete_by_id.setdefault(cid, {})[str(row.get("line_id") or "")] = row
    result = []
    for row in accepted:
        cid = str(row.get("contract_id") or row.get("id") or "")
        physical = complete_by_id.get(cid, {}).get(str(row.get("line_id") or ""))
        if physical is None:
            continue
        # Both passes validated each row against its packet. Require the same
        # packet as well, so an alternative valid slice is not current evidence.
        packet = source_contract_packet_from_raw(row.get("contract_raw_json"))
        if packet != source_contract_packet_from_raw(physical.get("contract_raw_json")):
            continue
        if packet is None:
            keys = ("contract_id", "line_id", "contract_project_id", "project_id", "line_project_id",
                    "vendor_id", "award_status", "scope_cost_code", "contract_amount", "split_amount")
            if any(row.get(key) != physical.get(key) for key in keys):
                continue
        result.append(row)
    return result


def source_contract_paused_payment_lines(rows, dictionary, *, complete_contract_rows=None):
    """Verify old payment shares against physical lines of a currently paused award.

    These lines authenticate retained payment splits only. They cannot authorize
    a commitment or automatic attribution.
    """
    def paused(records):
        for row in records:
            if "award_status" not in row:
                continue
            try:
                packet = source_contract_packet_from_raw(row.get("contract_raw_json"))
            except ValueError:
                continue
            if packet is not None and not is_awarded(row["award_status"], row.get("contract_raw_json")):
                # Original packet and the complete physical ledger still have to agree.
                yield {**row, "award_status": True}

    complete = None if complete_contract_rows is None else list(paused(complete_contract_rows))
    return cost_eligible_contract_rows(list(paused(rows)), dictionary, complete_contract_rows=complete)


def strict_complete_physical_contract_lines(rows, dictionary):
    """Validate the whole physical obligation without fabricating a provider packet."""
    if not rows:
        return ()
    def exact(value):
        return isinstance(value, str) and bool(value) and value == value.strip()

    first = rows[0]
    cid = first.get("contract_id") or first.get("id")
    header = first.get("contract_project_id", first.get("project_id"))
    vendor = first.get("vendor_id")
    if not exact(cid) or not exact(vendor) or (header and (not exact(header) or header.startswith("raw:"))):
        return ()
    lines = set()
    projects = set()
    allocated = 0
    try:
        total = money_minor(first.get("contract_amount"))
        if total <= 0:
            return ()
        for row in rows:
            line, project, code = (row.get(k) for k in ("line_id", "line_project_id", "scope_cost_code"))
            if ((row.get("contract_id") or row.get("id")) != cid or row.get("vendor_id") != vendor
                    or row.get("contract_project_id", row.get("project_id")) != header
                    or not is_awarded(row.get("award_status"), row.get("contract_raw_json"))
                    or any(not exact(k) for k in (line, project, code))
                    or project.startswith("raw:") or line in lines or code not in dictionary
                    or source_contract_packet_from_raw(row.get("contract_raw_json")) is not None
                    or money_minor(row.get("contract_amount")) != total):
                return ()
            amount = money_minor(row.get("split_amount"))
            if amount <= 0:
                return ()
            allocated += amount
            lines.add(line)
            projects.add(project)
    except ValueError:
        return ()
    if allocated != total or (header and header not in projects):
        return ()
    return rows


def ordinary_file_amounts_match(raw, rows):
    """An imported detail total must reconcile before becoming a cost input."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return True  # Existing callers qualify malformed source packets separately.
    if (not isinstance(raw, dict) or raw.get("_ordinary_contract_file") is not True
            or not raw.get("_contract_file_details_active", bool(raw.get("details")))):
        return True
    if not rows:
        return False
    try:
        total = money_minor(rows[0].get("contract_amount"))
        return sum(money_minor(row.get("split_amount")) for row in rows) == total
    except ValueError:
        return False


def strict_physical_singleton_line(rows, dictionary):
    if len(rows) != 1 or not strict_complete_physical_contract_lines(rows, dictionary):
        return None
    row = rows[0]
    return row if row.get("contract_project_id", row.get("project_id")) == row.get("line_project_id") else None


def _cost_eligible_contract_rows(rows, dictionary, *, require_complete=False):
    """Filter cost inputs, not the ledger, using complete source evidence.

    A project-scoped read need not contain other projects' lines. Every line of
    each included project must nevertheless agree with the complete packet.
    Legacy inputs remain unchanged until source-backed contracts are present.
    """
    rows = [dict(row) for row in rows]
    grouped = {}
    source_mode = False
    for row in rows:
        raw = row.get("contract_raw_json") or {}
        invalid = False
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw, invalid = {}, True
        packet = raw.get("_source_contract") if isinstance(raw, dict) else None
        source_mode = source_mode or invalid or isinstance(raw, dict) and "_source_contract" in raw
        cid = str(row.get("contract_id") or row.get("id") or "")
        grouped.setdefault(cid, []).append((row, packet))
    if not source_mode:
        eligible = set()
        for cid, items in grouped.items():
            physical = [row for row, _ in items]
            header = physical[0]
            if (is_awarded(header.get("award_status"), header.get("contract_raw_json"))
                    and ordinary_file_amounts_match(header.get("contract_raw_json"), physical)):
                eligible.add(cid)
        return [row for row in rows if str(row.get("contract_id") or row.get("id") or "") in eligible]
    accepted = set()
    for cid, items in grouped.items():
        packet = items[0][1]
        if packet is None:
            if strict_physical_singleton_line([row for row, _ in items], dictionary) is not None:
                accepted.add(cid)
            continue
        if any(other != packet for _, other in items):
            continue
        try:
            assessment = assess_source_contract_packet(packet, contract_id=cid, dictionary=dictionary)
            if not assessment.eligible or any(
                    "award_status" in row and not is_awarded(row["award_status"], {"_source_contract": packet})
                    for row, _ in items):
                continue
            contract = assessment.contract
            expected = {detail.line_id: detail for detail in contract.details}
            present = set()
            projects = set()
            valid = True
            for row, _ in items:
                line_id = str(row.get("line_id") or "")
                detail = expected.get(line_id)
                project = str(row.get("line_project_id") or row.get("contract_project_id") or "")
                expected_header = contract.projects[0] if len(contract.projects) == 1 else ""
                header = (row.get("contract_project_id") if "contract_project_id" in row
                          else row.get("project_id"))
                if (
                    detail is None or line_id in present
                    or detail.project_id != project
                    or detail.code != str(row.get("scope_cost_code") or "")
                    or detail.amount_minor != money_minor(row.get("split_amount"))
                    or contract.total_minor != money_minor(row.get("contract_amount"))
                    or contract.supplier_key != str(row.get("vendor_id") or "")
                    or (("contract_project_id" in row or "project_id" in row)
                        and str(header or "") != expected_header)
                ):
                    valid = False
                    break
                present.add(line_id)
                projects.add(project)
            if valid and present == {d.line_id for d in contract.details
                                     if require_complete or d.project_id in projects}:
                accepted.add(cid)
        except (ValueError, TypeError, KeyError):
            continue
    return [row for row in rows if str(row.get("contract_id") or row.get("id") or "") in accepted]
