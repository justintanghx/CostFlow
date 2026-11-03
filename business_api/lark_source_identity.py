"""Server-owned Lark parent/version authority; desktop wire parity is tested."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime

TIMES = "__lark_source_times"
VERSIONS = "__lark_source_versions"
CONFLICT = "__lark_identity_conflict"
CONTRACT = "__lark_identity_contract"
PROTOCOL = "lark.parent.v1"
LARK_SOURCES = frozenset({"speed_lark", "payment_lark"})
_FACT_FIELDS = ("flow_type request_no status desc_project has_attachment url attachment_count "
    "desc_reason desc_details desc_cost_code sw_cost_code payer payee amount flow_split_amount "
    "sw_split_amount d_door_numbers fg_door_numbers desc_project_addr sw_project_addr "
    "split_row_type split_basis remark").split()
_META = frozenset({TIMES, VERSIONS, CONFLICT, CONTRACT, "__lark_source_version", "currency",
    "__api_provider_identity", "__api_mapper_version", "__api_origin", "__lark_source_form",
    "imported_at", "updated_at", "source_artifact_path", "source_batch_id", "source_row", "source_sheet",
    "__lark_parent_project_origin"})


def request_number(value):
    value = str(value or "").strip().casefold()
    return "" if value in {"", "0", "0.0", "none", "null", "nan"} else value


def raw_values(row):
    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise ValueError("Lark source raw content must be an object")
    return dict(raw)


def business_signature(row):
    """Identity/provenance/time differ without creating another business parent."""
    values = {k: str(row.get(k) or "").strip() for k in _FACT_FIELDS}
    raw = {k: v for k, v in raw_values(row).items() if k not in _META}
    return json.dumps([values, raw], ensure_ascii=False, sort_keys=True, default=str)


def _instant(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return ("naive", parsed) if parsed.tzinfo is None else ("aware", parsed.astimezone(UTC))


def _latest(rows, field, *, allow_blank=False):
    source = [raw_values(row).get(TIMES, {}).get(field) for row in rows]
    values = [_instant(value) for value in source]
    if any(value not in (None, "") and instant is None for value, instant in zip(source, values, strict=True)):
        return None
    present = [value for value in values if value is not None]
    if not present or (not allow_blank and len(present) != len(rows)):
        return None
    if len({value[0] for value in present}) != 1:
        return None
    latest = max(present)
    return [row for row, value in zip(rows, values, strict=True) if value == latest]


def select_version(rows):
    """Whole source rows only; never resolve conflicting ties by physical order."""
    times = [raw_values(row).get(TIMES, {}) for row in rows]
    if not all(isinstance(value, dict) for value in times):
        raise ValueError("Lark source times must be an object")
    for value in times:
        submitted, completed = _instant(value.get("submitted_at")), _instant(value.get("completed_at"))
        if submitted and completed and (submitted[0] != completed[0] or completed < submitted):
            return None
    if any(value.get("updated_at") for value in times):
        candidates = _latest(rows, "updated_at")
        if candidates is None:
            return None
    elif any(value.get("submitted_at") for value in times):
        candidates = _latest(rows, "submitted_at")
        if candidates is None:
            return None
        if any(raw_values(row).get(TIMES, {}).get("completed_at") for row in candidates):
            candidates = _latest(candidates, "completed_at", allow_blank=True)
            if candidates is None:
                return None
    else:
        candidates = rows
    if len({business_signature(row) for row in candidates}) != 1:
        return None
    return candidates[0]


def source_versions(row, *, strict_batch=False):
    """Carry original candidates for the server's independent continuity check."""
    versions = raw_values(row).get(VERSIONS)
    if versions is None:
        return [row]
    if not isinstance(versions, list) or not versions:
        raise ValueError("Lark source versions must be a nonempty list")
    for version in versions:
        if (not isinstance(version, dict)
                or request_number(version.get("request_no")) != request_number(row.get("request_no"))
                or version.get("source_key") != row.get("source_key")
                or VERSIONS in raw_values(version)):
            raise ValueError("Lark source version identity mismatch")
    contradictory = strict_batch and len({business_signature(item) for item in versions}) > 1
    if contradictory:
        if not any(business_signature(item) == business_signature(row)
                   and raw_values(item).get(TIMES) == raw_values(row).get(TIMES) for item in versions):
            raise ValueError("Lark selected content does not match its source versions")
        return versions
    selected = select_version(versions)
    if selected is not None and (business_signature(selected) != business_signature(row)
            or raw_values(selected).get(TIMES) != raw_values(row).get(TIMES)):
        raise ValueError("Lark selected content does not match its source versions")
    return versions


def coalesce_lark_parents(rows, *, canonical_keys=True, strict_batch=False):
    groups, others = defaultdict(list), []
    for row in rows:
        number = request_number(row.get("request_no"))
        if row.get("source_key") in LARK_SOURCES and number:
            groups[(row["source_key"], number)].extend(source_versions(row, strict_batch=strict_batch))
        else:
            others.append(row)
    for (source, number), members in groups.items():
        contradictory = strict_batch and len({business_signature(item) for item in members}) > 1
        winner = None if contradictory else select_version(members)
        # The server keeps an already unique input's physical identity and wire
        # representation. Parent continuity is checked independently by number.
        if not canonical_keys and len(members) == 1 and winner is not None:
            others.append(dict(winner))
            continue
        selected = dict(winner or members[0])
        if canonical_keys:
            selected["record_key"] = f"{source}:request:{number}"
            selected["source_record_id"] = ""
        raw = raw_values(selected)
        raw[CONTRACT] = PROTOCOL
        raw.pop(CONFLICT, None)
        if len(members) > 1:
            # Transport timestamps change at every parse and are not source
            # version evidence. Keep original source values/locations intact.
            raw[VERSIONS] = [{key: value for key, value in member.items() if key not in {
                "imported_at", "updated_at", "source_artifact_path", "source_batch_id"}}
                for member in members]
        if winner is None:
            raw[CONFLICT] = {"request_no": number, "reason": "source_version_ambiguous", "input_rows": len(members)}
        selected["raw_json"] = json.dumps(raw, ensure_ascii=False, default=str)
        others.append(selected)
    return others
