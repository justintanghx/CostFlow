"""Pure business-amount identity and parsing rules for grid projections."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

ADDITIVE_HIERARCHY_AMOUNT_KEYS = frozenset(
    {
        "flow_amount",
        "split_amount",
    }
)

PRIMARY_SELECTION_AMOUNT_KEYS = {
    "flow": ("split_amount", "flow_amount"),
    "cost_code": ("split_amount",),
    "supplier": ("split_amount",),
    "fee_category": ("fee_dynamic_cost",),
    "cost_summary": ("summary_dynamic_cost",),
    "contract_ledger": ("led_contract_amount",),
    "worker_roster": ("wk_applied_amount",),
    "off_process_cost": ("op_amount",),
}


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
) -> list[Decimal]:
    """Reduce selected grid cells to one non-overlapping business measure.

    A one-column selection retains its exact column semantics.  When multiple
    amount columns are selected (including Ctrl+A), the view's primary amount
    is the sole measure; different financial measures are never added together.
    Parent summaries are skipped when a selected descendant owns the detail.
    """

    cells = list(selected_cells)
    selected_keys = list(dict.fromkeys(str(key or "") for _row, key, _value in cells))
    if len(selected_keys) > 1:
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

    def is_descendant(candidate: Any, ancestor_id: str) -> bool:
        seen: set[str] = set()
        parent_id = str(getattr(candidate, "parent_row_key", "") or "")
        while parent_id and parent_id not in seen:
            if parent_id == ancestor_id:
                return True
            seen.add(parent_id)
            parent = row_by_id.get(parent_id)
            parent_id = str(getattr(parent, "parent_row_key", "") or "")
        return False

    selected_rows_by_key: dict[str, list[Any]] = {}
    for row, key, _value in cells:
        selected_rows_by_key.setdefault(str(key or ""), []).append(row)

    values: list[Decimal] = []
    counted: set[tuple[object, ...]] = set()
    for row, key, value in cells:
        clean_key = str(key or "")
        if bool(getattr(row, "is_group", False)):
            row_id = str(getattr(row, "row_id", "") or "")
            if row_id and any(
                candidate is not row and is_descendant(candidate, row_id)
                for candidate in selected_rows_by_key.get(clean_key, ())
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
