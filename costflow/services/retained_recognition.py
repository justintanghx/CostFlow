"""Preserve pre-retirement codes while the original recognition inputs agree."""

import hashlib
import json
from dataclasses import replace

# Amount-only refreshes do not change the meaning of an existing recognized code.
RECOGNITION_INPUT_FIELDS = (
    "source_key", "record_key", "flow_type", "request_no", "payee", "payer",
    "desc_project", "desc_project_addr", "sw_project_addr", "d_door_numbers", "fg_door_numbers",
    "desc_cost_code", "sw_cost_code", "desc_reason", "desc_details", "split_row_type", "split_basis",
)


def recognition_input_hash(source):
    values = [str(source.get(field) or "").strip() for field in RECOGNITION_INPUT_FIELDS]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def apply_retained_recognition(source, rows, *, cost_code_index):
    """A one-time saved result may fill a blank, never override new or user data."""
    pins = source.get("_retained_recognition") or {}
    if not pins:
        return rows
    basis = recognition_input_hash(source)
    result = []
    for row in rows:
        pin = pins.get(row.row_id)
        if (not pin or not row.is_leaf or row.recognized_cost_code
                or row.recognized_cost_code_state in {"user", "manual_override"}
                or "split_amount_mapping_unresolved" in row.warning_flags
                or pin["input_hash"] != basis or pin["project_id"] != row.recognized_project_id):
            result.append(row)
            continue
        entry = cost_code_index.get(pin["cost_code"])
        if entry is None or not str(entry.description or "").strip():
            result.append(row)
            continue
        result.append(replace(row, recognized_cost_code=entry.code, recognized_cost_code_state="confirmed",
                              recognized_cost_code_desc=entry.desc_zh or entry.description))
    return result
