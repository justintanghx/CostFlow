"""Pure project-budget row normalization and contribution rules.

Project budget workbooks are persisted as versioned snapshot/recognition blobs.
This module is the single non-Qt interpretation of those blobs used by desktop
views and Business API projections.  Storage adapters remain responsible for
selecting the authoritative version (normally the current, non-deleted row).
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from costflow.services.cost_code_utils import normalise_cost_code

CostCodeResolver = Callable[[str], str]


@dataclass(frozen=True)
class BudgetAllocationResult:
    """One cost-code allocation reconciled to the workbook project total."""

    amounts: dict[str, float]
    source_declared_total: float
    authoritative_total: float
    allocated_total: float
    strategy: str
    state: str
    missing_requirements: tuple[str, ...] = ()


def field_index_map(column_label_map: Mapping[Any, Any]) -> dict[str, int]:
    """Map persisted workbook column indexes to canonical field indexes."""
    out: dict[str, int] = {}
    for key, field in (column_label_map or {}).items():
        try:
            out[field] = int(key)
        except (TypeError, ValueError):
            continue
    return out


def _value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(key, default)
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return default


def _json_value(value: Any, default: Any) -> Any:
    if isinstance(value, (Mapping, list)):
        return value
    if value in (None, ""):
        return default
    try:
        return json.loads(str(value))
    except (TypeError, ValueError):
        return default


def _cell(values: Sequence[Sequence[Any]], indexes: Mapping[str, int], row: int, field: str) -> Any:
    column = indexes.get(field)
    if column is None or not (0 <= row < len(values)):
        return ""
    cells = values[row]
    return cells[column] if 0 <= column < len(cells) else ""


def _outline_shadowed_budget_rows(
    values: Sequence[Sequence[Any]],
    outline: Sequence[Any],
    indexes: Mapping[str, int],
    recognized: Mapping[Any, Any],
    *,
    summary_index: int,
    summary_manual: bool,
) -> set[int]:
    """Return Excel outline parent totals replaced by their finest detail."""

    shadowed: set[int] = set()
    for parent_index, row in enumerate(values):
        if parent_index == summary_index or (
            summary_manual and 0 <= summary_index < parent_index
        ):
            continue
        recognition = recognized.get(str(parent_index)) or {}
        if not str(recognition.get("cost_code") or "").strip():
            continue
        try:
            parent_level = max(0, int(outline[parent_index]))
        except (IndexError, TypeError, ValueError):
            parent_level = 0
        budget_index = indexes.get("budget")
        parent_amount = amount_value(
            row[budget_index]
            if budget_index is not None and budget_index < len(row)
            else 0
        )
        if abs(parent_amount) <= 1e-9:
            continue
        immediate_count = 0
        for child_index in range(parent_index + 1, len(values)):
            if child_index == summary_index or (
                summary_manual and 0 <= summary_index < child_index
            ):
                break
            try:
                child_level = max(0, int(outline[child_index]))
            except (IndexError, TypeError, ValueError):
                child_level = 0
            if child_level <= parent_level:
                break
            if child_level == parent_level + 1:
                child_row = values[child_index]
                child_amount = amount_value(
                    child_row[indexes["budget"]]
                    if indexes.get("budget") is not None
                    and indexes["budget"] < len(child_row)
                    else 0
                )
                if abs(child_amount) > 1e-9:
                    immediate_count += 1
        # User authority: detail wins even when a workbook subtotal disagrees.
        # Once an amount-bearing immediate child exists, the parent is display
        # metadata only.  Deeper parents are evaluated independently so the
        # final contribution always comes from the finest available rows.
        if immediate_count:
            shadowed.add(parent_index)
    return shadowed


def budget_rows_by_project_and_code(
    versions: Iterable[Any],
    *,
    resolve_cost_code: CostCodeResolver | None = None,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Normalize selected workbook versions into ``project -> code -> rows``.

    ``resolve_cost_code`` maps a persisted recognized combined label to the
    canonical bare code.  The caller supplies the dictionary adapter so this
    pure function does not depend on a desktop database or Qt object.
    """
    out: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    resolver = resolve_cost_code or (lambda value: value)
    for version in versions:
        if bool(_value(version, "is_deleted", 0)):
            continue
        project_id = str(_value(version, "project_id", "") or "")
        if not project_id:
            continue
        grid = _json_value(
            _value(version, "snapshot_json", _value(version, "snapshot", {})), {}
        )
        recognized = _json_value(
            _value(version, "recognized_json", _value(version, "recognized", {})), {}
        )
        label_map = _json_value(
            _value(
                version,
                "column_label_map_json",
                _value(version, "column_label_map", {}),
            ),
            {},
        )
        values = (grid or {}).get("values") or []
        outline = (grid or {}).get("outline") or []
        indexes = field_index_map(label_map)
        summary_manual = bool(_value(version, "summary_row_manual", 0))
        try:
            summary_index = int(_value(version, "summary_row_index", -1))
        except (TypeError, ValueError):
            summary_index = -1
        outline_shadowed = _outline_shadowed_budget_rows(
            values,
            outline,
            indexes,
            recognized,
            summary_index=summary_index,
            summary_manual=summary_manual,
        )

        current_code: str | None = None
        current_rolled = False
        current_explicit = ""
        outline_anchors: dict[int, tuple[str, float, int]] = {}
        authoritative_total = amount_value(_value(version, "budget_amount", 0))
        for row_key, recognition in sorted(
            (recognized or {}).items(),
            key=lambda item: (
                int(item[0]) if str(item[0]).lstrip("-").isdigit() else 0
            ),
        ):
            try:
                row_index = int(row_key)
            except (TypeError, ValueError):
                continue
            if row_index == summary_index or (
                summary_manual and 0 <= summary_index < row_index
            ):
                continue
            combined = str((recognition or {}).get("cost_code") or "")
            if not combined:
                continue
            code = str(resolver(combined) or combined)
            raw_code = str(_cell(values, indexes, row_index, "cost_code") or "").strip()
            try:
                outline_level = max(0, int(outline[row_index]))
            except (IndexError, TypeError, ValueError):
                outline_level = 0
            for level in tuple(outline_anchors):
                if level >= outline_level:
                    outline_anchors.pop(level, None)
            budget_value = _cell(values, indexes, row_index, "budget")
            row_budget_amount = amount_value(budget_value)
            total_tolerance = max(0.01, abs(authoritative_total) * 1e-6)
            if (
                not raw_code
                and outline_level == 0
                and abs(authoritative_total) > 1e-9
                and abs(row_budget_amount - authoritative_total) <= total_tolerance
            ):
                # Manual summary selection is a cutoff, not necessarily the
                # physical Excel grand-total row. Older persisted recognition
                # can inherit the last cost code onto that uncoded total. The
                # version's authoritative total plus top-level/uncoded identity
                # distinguishes it from allocatable cost-code budget rows.
                continue
            shadowed_by_same_code_total = any(
                anchor_code == code
                and abs(anchor_amount) > 1e-9
                and anchor_index not in outline_shadowed
                for level, (
                    anchor_code,
                    anchor_amount,
                    anchor_index,
                ) in outline_anchors.items()
                if level < outline_level
            )
            if raw_code:
                token = raw_code.split()[0] if raw_code.split() else ""
                explicit = normalise_cost_code(token)
                current_code = code
                current_rolled = bool(explicit) and explicit != code
                current_explicit = explicit
                is_rolled = current_rolled
                row_explicit = explicit
            else:
                is_rolled = current_rolled if current_code == code else False
                row_explicit = current_explicit if current_code == code else ""
            out[project_id][code].append(
                {
                    "item": str(_cell(values, indexes, row_index, "item") or ""),
                    "description": str(
                        _cell(values, indexes, row_index, "description") or ""
                    ),
                    "quantity": _cell(values, indexes, row_index, "quantity"),
                    "unit": str(_cell(values, indexes, row_index, "unit") or ""),
                    "unit_price": _cell(values, indexes, row_index, "unit_price"),
                    "budget": _cell(values, indexes, row_index, "budget"),
                    "remark": str(_cell(values, indexes, row_index, "remark") or ""),
                    "project_id": project_id,
                    "is_breakdown": not bool(raw_code),
                    "is_rolled": is_rolled,
                    "explicit": row_explicit,
                    "row_index": row_index,
                    "outline_level": outline_level,
                    "is_shadowed_by_same_code_total": shadowed_by_same_code_total,
                    "is_shadowed_by_outline_detail": row_index in outline_shadowed,
                }
            )
            if raw_code:
                outline_anchors[outline_level] = (
                    code,
                    row_budget_amount,
                    row_index,
                )
    return {
        project_id: dict(rows_by_code)
        for project_id, rows_by_code in out.items()
    }


def amount_value(value: Any) -> float:
    """Parse the workbook amount syntax used by the mature desktop view."""
    text = str(value if value is not None else "").strip().replace(",", "").replace("$", "")
    if not text:
        return 0.0
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        amount = float(text)
    except (TypeError, ValueError):
        return 0.0
    return -amount if negative else amount


def budget_contribution_rows(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Return the mature three-shape workbook contribution row set."""
    segments: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for row in rows:
        if row.get("is_breakdown"):
            if current is None:
                current = {"anchor": None, "breaks": []}
                segments.append(current)
            current["breaks"].append(row)
        else:
            current = {"anchor": row, "breaks": []}
            segments.append(current)
    contributions: list[Mapping[str, Any]] = []
    for segment in segments:
        anchor = segment["anchor"]
        breakdowns = segment["breaks"]
        if anchor is None:
            contributions.extend(breakdowns)
            continue
        anchor_amount = amount_value(anchor.get("budget"))
        breakdown_amount = sum(
            amount_value(row.get("budget")) for row in breakdowns
        )
        tolerance = max(0.01, abs(anchor_amount) * 1e-6)
        if breakdowns and abs(anchor_amount - breakdown_amount) <= tolerance:
            # A number of production workbooks keep an amount-bearing coded
            # subtotal directly above its uncoded detail lines. Quantity or
            # unit-price cells may also be populated on that subtotal, so
            # their presence is not a reliable signal that both shapes are
            # additive. Equality proves that the detail already explains the
            # parent total; count it once.
            contributions.append(anchor)
            continue
        has_quantity_or_price = bool(str(anchor.get("quantity") or "").strip()) or bool(
            str(anchor.get("unit_price") or "").strip()
        )
        if has_quantity_or_price:
            contributions.append(anchor)
            contributions.extend(breakdowns)
        elif anchor_amount:
            contributions.append(anchor)
        else:
            contributions.extend(breakdowns)
    return contributions


def code_budget_contribution_rows(
    rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Apply rolled-row identity without double-counting an existing own total."""
    visible_rows = [
        row
        for row in rows
        if not row.get("is_shadowed_by_same_code_total")
        and not row.get("is_shadowed_by_outline_detail")
    ]
    own = [row for row in visible_rows if not row.get("is_rolled")]
    own_contributions = budget_contribution_rows(own)
    own_amount = round(
        sum(amount_value(row.get("budget")) for row in own_contributions), 2
    )
    if abs(own_amount) > 1e-9 or len(own) == len(visible_rows):
        return own_contributions
    return budget_contribution_rows(
        [row for row in visible_rows if row.get("is_rolled")]
    )


def code_budget_amount(rows: Sequence[Mapping[str, Any]]) -> float:
    """Return one recognized code's own workbook budget amount."""
    return round(
        sum(
            amount_value(row.get("budget"))
            for row in code_budget_contribution_rows(rows)
        ),
        2,
    )


def reconciled_budget_allocation(
    rows_by_code: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    authoritative_total: Any,
) -> BudgetAllocationResult:
    """Build the authoritative budget bottom-up from the finest entered detail.

    User authority: when a workbook total or parent subtotal disagrees with its
    descendants, the descendants win.  L3 detail rolls to L2, L2 rolls to L1,
    and the project budget is the sum of the resulting L1 hierarchy.  A parent
    amount without any budgeted descendant remains an independent detail amount.
    The workbook's declared total is retained only for diagnostics.
    """

    from costflow.cost_rollup import budget_leaf_codes

    declared_total = round(amount_value(authoritative_total), 2)

    def leaf_total(amounts: Mapping[str, float]) -> float:
        leaves = budget_leaf_codes(dict(amounts))
        return round(sum(float(amounts[code]) for code in leaves), 2)

    default_amounts = {
        str(code): code_budget_amount(list(rows))
        for code, rows in rows_by_code.items()
    }
    default_amounts = {
        code: amount for code, amount in default_amounts.items() if abs(amount) > 1e-9
    }
    default_total = leaf_total(default_amounts)
    if default_amounts:
        return BudgetAllocationResult(
            amounts=default_amounts,
            source_declared_total=declared_total,
            authoritative_total=default_total,
            allocated_total=default_total,
            strategy="detail_bottom_up",
            state="verified",
        )

    recognized_amount_rows = [
        (str(code), row)
        for code, rows in rows_by_code.items()
        for row in rows
        if not bool(row.get("is_breakdown"))
        and abs(amount_value(row.get("budget"))) > 1e-9
    ]
    if not recognized_amount_rows:
        return BudgetAllocationResult(
            amounts={},
            source_declared_total=declared_total,
            authoritative_total=declared_total,
            allocated_total=0.0,
            strategy="project_total_only",
            state="verified_total_only",
        )

    # Defensive only: recognized rows can all be zero.  Their bottom-up total is
    # still authoritative and must not be replaced by a stale workbook summary.
    return BudgetAllocationResult(
        amounts={},
        source_declared_total=declared_total,
        authoritative_total=0.0,
        allocated_total=0.0,
        strategy="detail_bottom_up_zero",
        state="verified",
    )
