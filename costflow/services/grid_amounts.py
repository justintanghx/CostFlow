"""Pure business-amount identity and parsing rules for grid projections."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

ADDITIVE_HIERARCHY_AMOUNT_KEYS = frozenset(
    {
        "flow_amount",
        "split_amount",
    }
)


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
