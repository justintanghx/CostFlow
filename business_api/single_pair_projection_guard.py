"""Quarantine source-shape drift for the narrowly marked single-pair repair.

This is separate from user deletion. Only an unchanged promoted automatic
amount root qualifies; later manual money/code/overlays/topology stay protected.
Neither source dictionaries nor persisted input dictionaries are mutated.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation

MARKER = "single_pair_repair_v1"
SHAPE_CHANGED = "single_pair_source_shape_changed"
UNRESOLVED = "split_amount_mapping_unresolved"
MANUAL_STATES = frozenset({"user", "manual_override"})


def _mapping(value):
    try:
        result = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return None
    return result if isinstance(result, dict) else None


def _text(value):
    return "" if value is None else str(value)


def _finite_amount(value):
    if isinstance(value, bool):
        return None
    try:
        amount = Decimal(_text(value).replace(",", "").replace("$", "").strip())
        return amount if amount.is_finite() and math.isfinite(float(amount)) else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _same_shape(source, marker):
    if not isinstance(marker, dict) or type(marker.get("amount_slots")) is not int:
        return False
    projects = list(dict.fromkeys(token.strip() for token in _text(source.get("sw_project_addr")).split("|")
                                 if token.strip()))
    codes = [token.strip() for token in _text(source.get("sw_cost_code")).split("|")]
    amounts = _text(source.get("flow_split_amount")).split("|")
    return (marker.get("project_tokens") == projects and marker.get("code_tokens") == codes
            and marker["amount_slots"] == 1 and len(amounts) == 1
            and _finite_amount(amounts[0]) is not None)


def quarantine_single_pair_source(source, retained_rows):
    """Return a singleton input projection only for a marked, still automatic root.

    A malformed or unavailable source total fails visibly rather than inventing
    an amount. A deleted root and any later active manual child never qualify.
    """
    from .manual_source_amounts import enabled

    if not enabled():
        return None
    active = [row for row in retained_rows if not row.get("is_deleted")]
    if len(active) != 1:
        return None
    root = active[0]
    raw = _mapping(root.get("raw_json"))
    if (not raw or MARKER not in raw or root.get("level") != 0
            or root.get("parent_row_id") not in (None, "")
            or _mapping(root.get("leaf_overrides_json")) != {"__amount_origin_v1": "auto"}
            or root.get("recognized_cost_code_state") in MANUAL_STATES
            or root.get("has_manual_contract_override")
            or any(root.get(key) not in (None, "") for key in
                   ("remark", "note", "attributed_contract", "recognized_vendor_name"))):
        return None
    if _same_shape(source, raw[MARKER]):
        return None
    amount = _finite_amount(source.get("amount"))
    if amount is None:
        raise ValueError("single_pair_repair_source_total_invalid")
    manual_project = root.get("recognized_project_state") in MANUAL_STATES
    guarded = dict(root, level=0, parent_row_id=None,
                   project_name=_text(source.get("sw_project_addr")),
                   cost_code=_text(source.get("sw_cost_code")),
                   split_amount=float(amount), split_basis="",
                   recognized_cost_code="", recognized_cost_code_state="unmatched",
                   recognized_cost_code_desc="", warning_flags=[UNRESOLVED, SHAPE_CHANGED])
    if not manual_project:
        guarded.update(recognized_project_id="", recognized_project_state="ambiguous",
                       recognized_project_name="")
    return [guarded]


def quarantined_single_pair_projection(manual_rows):
    """Keep the review total isolated from both old tombstones and new siblings."""
    if len(manual_rows) != 1:
        return None
    root = manual_rows[0]
    if (root.level == 0 and root.parent_row_id is None and root.is_leaf
            and {UNRESOLVED, SHAPE_CHANGED} <= set(root.warning_flags)):
        return [root]
    return None
