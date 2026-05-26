"""Shared cost rollup helpers for all v2 grid views.

The functions in this module operate on presenter buckets of
``(Record, SplitRow)`` pairs and intentionally avoid any Qt dependency. Views
should format the returned numbers, not recalculate them independently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence, Set, Tuple


def to_float(value) -> float:
    try:
        return float(str(value or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def leaf_items(bucket: Sequence[Tuple[object, object]]) -> List[Tuple[object, object]]:
    """Return leaf split rows from a bucket, excluding visible parents."""
    child_parent_ids = {
        getattr(sr, "parent_row_id", None)
        for _rec, sr in bucket
        if getattr(sr, "parent_row_id", None)
    }
    seen_rows: Set[str] = set()
    out: List[Tuple[object, object]] = []
    for rec, sr in bucket:
        row_id = str(getattr(sr, "row_id", "") or "")
        if not row_id or row_id in seen_rows or row_id in child_parent_ids:
            continue
        seen_rows.add(row_id)
        out.append((rec, sr))
    return out


def flow_amount(bucket: Sequence[Tuple[object, object]]) -> float:
    """Sum source flow Amount once per record."""
    seen: Set[int] = set()
    total = 0.0
    for rec, _sr in bucket:
        record_id = int(getattr(rec, "record_id", -1))
        if record_id in seen:
            continue
        seen.add(record_id)
        getter = getattr(rec, "get", None)
        total += to_float(getter("amount") if getter else "")
    return round(total, 2)


def split_amount(bucket: Sequence[Tuple[object, object]]) -> float:
    """Sum leaf split amounts once."""
    return round(sum(to_float(getattr(sr, "split_amount", 0.0)) for _rec, sr in leaf_items(bucket)), 2)


def contract_incurred_amount(
    bucket: Sequence[Tuple[object, object]],
    contracts_by_row: Dict[str, dict],
) -> float:
    """已发生成本 = signed contract amount + uncontracted leaf split amount.

    Contract amounts are counted once per contract. Leaf rows without a
    contract contribute their split amount.
    """
    total = 0.0
    seen_contracts: Set[str] = set()
    for _rec, sr in leaf_items(bucket):
        contract = contracts_by_row.get(getattr(sr, "row_id", ""))
        if contract:
            cid = str(contract.get("contract_id") or "")
            if cid and cid in seen_contracts:
                continue
            if cid:
                seen_contracts.add(cid)
            total += to_float(contract.get("amount"))
        else:
            total += to_float(getattr(sr, "split_amount", 0.0))
    return round(total, 2)


def paid_amount(bucket: Sequence[Tuple[object, object]], contracts_by_row: Dict[str, dict]) -> float:
    """Payment total uses the actual leaf split rows."""
    return split_amount(bucket)


@dataclass
class DynamicCost:
    incurred: float
    unincurred: float
    dynamic: float


def dynamic_cost(incurred: float, budget: float = 0.0, override_unincurred=None) -> DynamicCost:
    if override_unincurred not in (None, ""):
        unincurred = to_float(override_unincurred)
    elif budget:
        unincurred = max(0.0, to_float(budget) - to_float(incurred))
    else:
        unincurred = 0.0
    incurred_value = round(to_float(incurred), 2)
    unincurred_value = round(unincurred, 2)
    return DynamicCost(
        incurred=incurred_value,
        unincurred=unincurred_value,
        dynamic=round(incurred_value + unincurred_value, 2),
    )
