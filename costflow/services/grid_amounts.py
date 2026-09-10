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

_TOTAL_ROW_IDS = frozenset({"__totals__", "__metric_total__"})
_TOTAL_ROW_PREFIXES = ("__pay_total__",)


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
        str("" if value is None else value)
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
    """Sum displayed cells literally after the caller deduplicates Qt spans.

    Scope, row ancestry and business fact identity must not remove a selected
    number. Business rollups use separate contribution/identity functions.
    """
    return [parsed for _row, _key, value in selected_cells
            if (parsed := parse_amount_decimal(value)) is not None]
