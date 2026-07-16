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
from typing import Any

from costflow.services.cost_code_utils import normalise_cost_code

CostCodeResolver = Callable[[str], str]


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
        indexes = field_index_map(label_map)
        summary_manual = bool(_value(version, "summary_row_manual", 0))
        try:
            summary_index = int(_value(version, "summary_row_index", -1))
        except (TypeError, ValueError):
            summary_index = -1

        current_code: str | None = None
        current_rolled = False
        current_explicit = ""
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
            if summary_manual and 0 <= summary_index < row_index:
                continue
            combined = str((recognition or {}).get("cost_code") or "")
            if not combined:
                continue
            code = str(resolver(combined) or combined)
            raw_code = str(_cell(values, indexes, row_index, "cost_code") or "").strip()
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
                }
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
        has_quantity_or_price = bool(str(anchor.get("quantity") or "").strip()) or bool(
            str(anchor.get("unit_price") or "").strip()
        )
        if has_quantity_or_price:
            contributions.append(anchor)
            contributions.extend(breakdowns)
        elif amount_value(anchor.get("budget")):
            contributions.append(anchor)
        else:
            contributions.extend(breakdowns)
    return contributions


def code_budget_contribution_rows(
    rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Apply rolled-row identity without double-counting an existing own total."""
    own = [row for row in rows if not row.get("is_rolled")]
    own_contributions = budget_contribution_rows(own)
    own_amount = round(
        sum(amount_value(row.get("budget")) for row in own_contributions), 2
    )
    if abs(own_amount) > 1e-9 or len(own) == len(rows):
        return own_contributions
    return budget_contribution_rows([row for row in rows if row.get("is_rolled")])


def code_budget_amount(rows: Sequence[Mapping[str, Any]]) -> float:
    """Return one recognized code's own workbook budget amount."""
    return round(
        sum(
            amount_value(row.get("budget"))
            for row in code_budget_contribution_rows(rows)
        ),
        2,
    )
