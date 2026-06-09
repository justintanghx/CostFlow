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


def project_recognition_row(leaf, engine):
    """两层: 项目识别落在取数叶子(无需拆分行 L0 / 拆分科目行 L3)自身。
    兼容遗留三层(L3 自身无识别、父拆分项目行 L2 有识别) → 叶子自身无识别 id/state 时爬到父行。
    ``engine`` 提供 all_rows 查父(无则原样返回)。"""
    level = getattr(leaf, "level", None)
    if level in (0, 2):
        return leaf
    if level == 3 and (
        getattr(leaf, "recognized_project_id", "")
        or getattr(leaf, "recognized_project_state", "")
    ):
        return leaf
    parent_id = getattr(leaf, "parent_row_id", None)
    if parent_id and engine is not None:
        parent = getattr(engine, "all_rows", {}).get(parent_id)
        if parent is not None:
            return parent
    return leaf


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
    """已发生成本（动态成本大改造 II, R16）。

    口径在「每个合同 × Cost Code」粒度上**取大**:
    每 ``(contract_id, code)`` 已发生 = ``max(该合同该码的台账拆分额, 归属该合同该码的
    流程拆分额之和)``——合同金额(台账承诺额)< 实际归属流程额时以流程为准(实际已超付),
    反之以合同金额为准。各 (合同,码) 取大后求和, 再加无合同付款(没归属任何合同的叶子拆分)。

    ``bucket`` 为(单一或父码 rollup 的)取数叶子; ``contracts_by_row`` 把叶子映射到其归属
    合同(其中 ``amount`` = 该合同在该叶子码的台账拆分额, ``cost_code`` = 叶子码)。"""
    ledger_by_key: Dict[Tuple[str, str], float] = {}
    flow_by_key: Dict[Tuple[str, str], float] = {}
    uncontracted = 0.0
    for _rec, sr in leaf_items(bucket):
        split = to_float(getattr(sr, "split_amount", 0.0))
        contract = contracts_by_row.get(getattr(sr, "row_id", ""))
        cid = str(contract.get("contract_id") or "") if contract else ""
        if contract and cid:
            key = (cid, str(contract.get("cost_code") or ""))
            # 台账拆分额对同一 (合同,码) 恒定; 流程额按叶子累加。
            ledger_by_key[key] = to_float(contract.get("amount"))
            flow_by_key[key] = flow_by_key.get(key, 0.0) + split
        else:
            uncontracted += split
    total = uncontracted
    for key, ledger in ledger_by_key.items():
        total += max(ledger, flow_by_key.get(key, 0.0))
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
