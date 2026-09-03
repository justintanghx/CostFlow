"""Pure business-amount identity and parsing rules for grid projections."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from ..cost_rollup import code_ancestors

ADDITIVE_HIERARCHY_AMOUNT_KEYS = frozenset(
    {
        "flow_amount",
        "split_amount",
    }
)

_HIERARCHICAL_COST_CODE_AMOUNT_KEYS = frozenset(
    {
        "bg_amount",
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
        "subject_contract_amount",
    }
)

_TOTAL_ROW_IDS = frozenset({"__totals__", "__metric_total__"})
_TOTAL_ROW_PREFIXES = ("__pay_total__",)

PRIMARY_SELECTION_AMOUNT_KEYS = {
    "flow": ("split_amount", "flow_amount"),
    "cost_code": ("split_amount",),
    "supplier": ("split_amount",),
    "fee_category": ("fee_incurred_dynamic_cost",),
    "cost_summary": ("summary_dynamic_cost",),
    "contract_ledger": ("led_contract_amount",),
    "worker_roster": ("wk_applied_amount",),
    "off_process_cost": ("op_amount",),
    "payment": ("pay_dynamic", "pay_paid"),
    "metrics_contract": ("mc_amount",),
}


def is_business_total_row(row: Any) -> bool:
    """Return whether *row* is a presentation-only pinned/inline total."""

    row_id = str(getattr(row, "row_id", "") or "")
    return row_id in _TOTAL_ROW_IDS or row_id.startswith(_TOTAL_ROW_PREFIXES)


def cost_code_for_row(row: Any) -> str:
    """Read the canonical Cost Code carried by a hierarchy presentation row."""

    raw_cells = getattr(row, "raw_cells", {}) or {}
    return str(
        raw_cells.get("cc_code")
        or raw_cells.get("cost_code")
        or raw_cells.get("scope_cost_code")
        or ""
    ).strip()


def highest_visible_cost_code_rows(rows: Sequence[Any]) -> list[Any]:
    """Keep each visible Cost Code scope once, preferring its visible ancestor.

    L1/L2/L3 display values are complete-scope envelopes.  If a filtered table
    shows both a parent and one of its descendants, adding both would double
    count the same scope.  Level-zero rows (for example uncategorized facts or
    contract details) are independent and remain additive.
    """

    materialized = [row for row in rows if not is_business_total_row(row)]
    visible_codes = {
        cost_code_for_row(row)
        for row in materialized
        if int(getattr(row, "cost_code_level", 0) or 0) in {1, 2, 3}
        and cost_code_for_row(row)
    }
    kept: list[Any] = []
    seen_codes: set[str] = set()
    for row in materialized:
        level = int(getattr(row, "cost_code_level", 0) or 0)
        code = cost_code_for_row(row)
        if level not in {1, 2, 3} or not code:
            kept.append(row)
            continue
        if code in seen_codes:
            continue
        seen_codes.add(code)
        if any(ancestor in visible_codes for ancestor in code_ancestors(code)):
            continue
        kept.append(row)
    return kept


def business_amount_identity(row: Any, column_key: str) -> tuple[object, ...]:
    """Return the one business fact owned by an amount cell.

    Flow siblings share one source-record amount, split aliases share one
    canonical leaf amount, and vertically merged cells share one merge-group
    amount.  Every other row amount owns itself.  The column key is part of the
    identity so a multi-column selection never collapses different measures.
    """

    key = str(column_key or "")
    raw_cells = getattr(row, "raw_cells", {}) or {}
    is_group = bool(getattr(row, "is_group", False))
    if key == "flow_amount" and not is_group:
        source_key = str(
            getattr(row, "source_key", "") or raw_cells.get("source_key") or ""
        ).strip()
        record_key = str(
            getattr(row, "record_key", "") or raw_cells.get("record_key") or ""
        ).strip()
        if source_key and record_key:
            return (key, "flow", source_key, record_key)
    elif key == "split_amount" and not is_group:
        canonical_row_id = str(
            raw_cells.get("_canonical_row_id")
            or getattr(row, "source_row_id", "")
            or getattr(row, "row_id", "")
            or ""
        ).strip()
        if canonical_row_id:
            return (key, "leaf", canonical_row_id)
    elif key in set(getattr(row, "shared_columns", set()) or ()):
        merge_group = str(getattr(row, "merge_group", "") or "").strip()
        if merge_group:
            return (key, "merge", merge_group)

    row_id = str(getattr(row, "row_id", "") or "").strip()
    if row_id:
        return (key, "row", row_id)
    return (key, "object", id(row))


def parse_amount_decimal(value: Any) -> Decimal | None:
    """Parse one displayed business amount without accepting non-finite values."""

    clean = (
        str(value or "")
        .replace(",", "")
        .replace("$", "")
        .replace("%", "")
        .strip()
    )
    if not clean or clean in {"-", "—"}:
        return None
    try:
        parsed = Decimal(clean)
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def row_amount_decimal(row: Any, column_key: str) -> Decimal:
    """Read one amount from raw cells first, then its displayed fallback."""

    raw_cells = getattr(row, "raw_cells", {}) or {}
    value = raw_cells.get(column_key)
    if value in {None, ""}:
        value = (getattr(row, "cells", {}) or {}).get(column_key, "")
    return parse_amount_decimal(value) or Decimal()


def selected_business_amount_decimals(
    selected_cells: Sequence[tuple[Any, str, Any]],
    *,
    all_rows: Sequence[Any],
    view_key: str,
    filter_scope: Any | None = None,
) -> list[Decimal]:
    """Reduce selected grid cells to one non-overlapping business measure.

    A one-column selection retains its exact column semantics.  When multiple
    amount columns are selected (including Ctrl+A), the view's primary amount
    is the sole measure; different financial measures are never added together.
    Additive parent summaries are skipped when a selected descendant owns the
    detail.  Cost Code financial rollups do the inverse: when selected levels
    overlap, the highest selected subject row represents that scope once.
    Pinned total rows never participate in a user selection total.
    """

    cells = [entry for entry in selected_cells if not is_business_total_row(entry[0])]
    scope_kind = str(getattr(filter_scope, "kind", "project") or "project")
    if str(view_key or "") == "cost_code" and scope_kind == "cost_code_subset":
        owner_ids = {
            str(row_id)
            for row_id in (getattr(filter_scope, "owner_row_ids", ()) or ())
            if str(row_id)
        }
        cells = [
            entry
            for entry in cells
            if str(entry[1] or "") not in _HIERARCHICAL_COST_CODE_AMOUNT_KEYS
            or not bool(getattr(entry[0], "is_group", False))
            or str(getattr(entry[0], "row_id", "") or "") in owner_ids
        ]
    elif str(view_key or "") == "cost_code" and scope_kind == "flow_subset":
        cells = [
            entry
            for entry in cells
            if str(entry[1] or "") not in _HIERARCHICAL_COST_CODE_AMOUNT_KEYS
            or not bool(getattr(entry[0], "is_group", False))
        ]
    selected_keys = list(dict.fromkeys(str(key or "") for _row, key, _value in cells))
    if len(selected_keys) > 1:
        metric_view = str(view_key or "") in {"metrics_building", "metrics_benchmark"}
        if metric_view:
            dynamic_keys = [key for key in selected_keys if key.endswith("::dynamic")]
            budget_keys = [key for key in selected_keys if key.endswith("::budget")]
            primary_keys = dynamic_keys or budget_keys or selected_keys[:1]
            cells = [entry for entry in cells if str(entry[1] or "") in primary_keys]
        else:
            preferred = PRIMARY_SELECTION_AMOUNT_KEYS.get(str(view_key or ""), ())
            preferred_selected = [key for key in preferred if key in selected_keys]
            # FLOW's split measure is authoritative when populated.  An unsplit
            # projection may still expose that column as blank, in which case the
            # ordered fallback is the original flow amount—never both measures.
            primary_key = next(
                (
                    key
                    for key in preferred_selected
                    if any(
                        str(cell_key or "") == key
                        and parse_amount_decimal(value) is not None
                        for _row, cell_key, value in cells
                    )
                ),
                preferred_selected[0] if preferred_selected else selected_keys[0],
            )
            cells = [entry for entry in cells if str(entry[1] or "") == primary_key]

    row_by_id = {
        str(getattr(row, "row_id", "") or ""): row
        for row in all_rows
        if str(getattr(row, "row_id", "") or "")
    }

    def cost_code_group_code(row: Any) -> str:
        if str(view_key or "") == "cost_code" and not bool(getattr(row, "is_group", False)):
            return ""
        if int(getattr(row, "cost_code_level", 0) or 0) not in {1, 2, 3}:
            return ""
        code = cost_code_for_row(row)
        if code:
            return code
        row_id = str(getattr(row, "row_id", "") or "").strip()
        return row_id[3:] if row_id.startswith("cc-") else ""

    def is_descendant(candidate: Any, ancestor: Any) -> bool:
        ancestor_id = str(getattr(ancestor, "row_id", "") or "")
        seen: set[str] = set()
        parent_id = str(getattr(candidate, "parent_row_key", "") or "")
        while parent_id and parent_id not in seen:
            if parent_id == ancestor_id:
                return True
            seen.add(parent_id)
            parent = row_by_id.get(parent_id)
            parent_id = str(getattr(parent, "parent_row_key", "") or "")
        if str(view_key or "") not in {
            "cost_code",
            "payment",
            "metrics_building",
            "metrics_benchmark",
        }:
            return False
        candidate_code = cost_code_group_code(candidate)
        ancestor_code = cost_code_group_code(ancestor)
        return bool(
            candidate_code
            and ancestor_code
            and ancestor_code in code_ancestors(candidate_code)
        )

    selected_rows_by_key: dict[str, list[Any]] = {}
    for row, key, _value in cells:
        selected_rows_by_key.setdefault(str(key or ""), []).append(row)

    values: list[Decimal] = []
    counted: set[tuple[object, ...]] = set()
    for row, key, value in cells:
        clean_key = str(key or "")
        selected_rows = selected_rows_by_key.get(clean_key, ())
        hierarchy_envelope = (
            str(view_key or "") == "cost_code"
            and clean_key in _HIERARCHICAL_COST_CODE_AMOUNT_KEYS
        ) or str(view_key or "") in {
            "payment",
            "metrics_building",
            "metrics_benchmark",
        }
        if hierarchy_envelope:
            if any(
                candidate is not row and is_descendant(row, candidate)
                for candidate in selected_rows
            ):
                continue
        elif bool(getattr(row, "is_group", False)):
            if any(
                candidate is not row and is_descendant(candidate, row)
                for candidate in selected_rows
            ):
                continue
        marker = business_amount_identity(row, clean_key)
        if marker in counted:
            continue
        counted.add(marker)
        parsed = parse_amount_decimal(value)
        if parsed is not None:
            values.append(parsed)
    return values
