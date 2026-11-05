"""Pure project-budget row normalization and contribution rules.

Project budget workbooks are persisted as versioned snapshot/recognition blobs.
This module is the single non-Qt interpretation of those blobs used by desktop
views and Business API projections.  Storage adapters remain responsible for
selecting the authoritative version (normally the current, non-deleted row).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from costflow.services.cost_code_utils import normalise_cost_code

CostCodeResolver = Callable[[str], str]


def budget_footer_row_roles(values, indexes, data_start, summary_index) -> dict[int, str]:
    """Identify non-detail rows in a qualified terminal project-fee block.

    Require a selected summary and multiple explicit fee/reference labels after
    the final trade row. Explicitly coded fees remain financial detail, including
    those after an interim Total. Never select a final summary from amount size,
    equality, color or a sheet title. Source/manual values remain untouched.
    """
    if not 0 <= summary_index < len(values):
        return {}

    def cell(row_index, field):
        column = indexes.get(field)
        row = values[row_index]
        return str(row[column] if row[column] is not None else "").strip() if column is not None and 0 <= column < len(row) else ""

    def label(row_index):
        return " ".join(cell(row_index, field) for field in ("item", "description")).strip().casefold()

    def quantified(row_index):
        return any(cell(row_index, field) for field in ("quantity", "unit", "unit_price"))

    labels = {}
    for r in range(data_start, summary_index):
        if quantified(r):
            continue
        compact = re.sub(r"\s+", "", label(r))
        if re.fullmatch(
            r"(?:indirectcost|contingency|constructioncontingency|managementfee|insurance|constructionadmin|contractoroverhead)"
            r"(?:\([^)]*\)|\d+(?:\.\d+)?%(?:-\d+(?:\.\d+)?%)?)?", compact,
        ):
            labels[r] = "project_fee"
        elif compact in {"frommaterialteam", "reference", "unclassifycostfromaccounting"}:
            labels[r] = "project_reference"
    coded = [r for r in range(data_start, summary_index) if cell(r, "cost_code")]
    trades = [r for r in coded if labels.get(r) != "project_fee"]
    if not trades:
        return {}
    start = trades[-1] + 1
    labels = {r: role for r, role in labels.items() if r >= start}
    if len(labels) < 2:
        return {}
    first = min(labels)
    for r in range(first, summary_index):
        if quantified(r) or (
            label(r) and r not in labels and label(r) not in {"total", "subtotal", "grand total"}
        ) or (
            not label(r) and cell(r, "budget")
        ):
            return {}  # An unclassified trade line is not a project footer.
    # A labelled intermediate subtotal immediately before the qualified block
    # ends trade inheritance; it never ends reading subsequent coded fees.
    if first > start and not cell(first - 1, "cost_code") and not quantified(first - 1) and (
        label(first - 1) in {"total", "subtotal", "grand total"}
    ):
        first -= 1
    # One adjacent amount-only trade subtotal can be qualified against the
    # explicit L1 source summaries. Never swallow an unbounded run of uncoded
    # detail rows, or infer subtotal identity from proximity/amount size alone.
    if first - 1 == start and not any(cell(first - 1, f) for f in (
        "item", "description", "quantity", "unit", "unit_price",
    )):
        l1 = [r for r in coded if re.fullmatch(r"\d+-00-0000", normalise_cost_code(cell(r, "cost_code")))]
        subtotal = amount_value(cell(first - 1, "budget"))
        l1_sum = round(sum(amount_value(cell(r, "budget")) for r in l1), 2)
        if len(l1) >= 2 and subtotal and abs(subtotal - l1_sum) <= .01:
            first -= 1
    roles = {r: labels.get(r, "project_summary") for r in range(first, summary_index)
             if not cell(r, "cost_code")}
    roles[summary_index] = "grand_total"
    return roles


@dataclass(frozen=True)
class BudgetAllocationResult:
    """Source amounts plus a diagnostic detail sum, never a balanced allocation.

    ``authoritative_total`` is the source project summary. ``allocated_total``
    is the non-overlapping detail check only; it must not replace that summary.
    """

    amounts: dict[str, float]
    source_declared_total: float
    authoritative_total: float
    allocated_total: float
    strategy: str
    state: str
    missing_requirements: tuple[str, ...] = ()
    diagnostics: dict[str, Any] = dataclass_field(default_factory=dict)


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


def budget_value_present(value: Any) -> bool:
    """Return whether a workbook cell explicitly contains a budget value.

    Blank and missing cells have different authority from an entered zero.
    An entered zero is preserved, as are independent parent and project totals.
    """

    return value is not None and not (
        isinstance(value, str) and not value.strip()
    )


def _row_budget_value_present(row: Mapping[str, Any]) -> bool:
    marker = row.get("budget_value_present")
    if marker is not None:
        return bool(marker)
    return budget_value_present(row.get("budget"))


def _outline_shadowed_budget_rows(
    values: Sequence[Sequence[Any]],
    outline: Sequence[Any],
    indexes: Mapping[str, int],
    recognized: Mapping[Any, Any],
    *,
    summary_index: int,
    summary_manual: bool,
) -> set[int]:
    """Locate outline parents for diagnostics, without replacing their values."""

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
                child_budget = (
                    child_row[indexes["budget"]]
                    if indexes.get("budget") is not None
                    and indexes["budget"] < len(child_row)
                    else None
                )
                if budget_value_present(child_budget):
                    immediate_count += 1
        # Outline establishes a comparison relationship, never permission to
        # overwrite the amount entered on the parent.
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
        footer_roles = budget_footer_row_roles(
            values, indexes, int(_value(version, "header_row_number", 1) or 1), summary_index,
        )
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
            if row_index in footer_roles and not (recognition or {}).get("override"):
                # Previously persisted automatic carry-forward is not business
                # authority. Rebuild the derived rows without rewriting history.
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
                and budget_value_present(_cell(values, indexes, anchor_index, "budget"))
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
                    "budget": budget_value,
                    "budget_value_present": budget_value_present(budget_value),
                    "remark": str(_cell(values, indexes, row_index, "remark") or ""),
                    "project_id": project_id,
                    "is_breakdown": not bool(raw_code),
                    "is_rolled": is_rolled,
                    "explicit": row_explicit,
                    "row_index": row_index,
                    "version_id": str(_value(version, "version_id", "") or ""),
                    "sheet_name": str(_value(version, "source_sheet_name", "") or ""),
                    "outline_level": outline_level,
                    "is_shadowed_by_same_code_total": shadowed_by_same_code_total,
                    "is_shadowed_by_outline_detail": False,
                    "has_outline_budget_detail": row_index in outline_shadowed,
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
        # An entered coded parent is authoritative even when breakdown differs
        # or quantity/price is populated. Retain all raw rows for diagnostics;
        # neither add the breakdown again nor replace an explicit zero.
        if _row_budget_value_present(anchor):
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
    ]
    own = [row for row in visible_rows if not row.get("is_rolled")]
    own_contributions = budget_contribution_rows(own)
    own_has_budget_value = any(
        _row_budget_value_present(row) for row in own_contributions
    )
    if own_has_budget_value or len(own) == len(visible_rows):
        return own_contributions
    return budget_contribution_rows(
        [row for row in visible_rows if row.get("is_rolled")]
    )


def code_budget_amount_with_presence(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[float, bool]:
    """Return one code's amount and whether that amount was explicitly entered."""

    contributions = code_budget_contribution_rows(rows)
    return (
        round(
            sum(amount_value(row.get("budget")) for row in contributions),
            2,
        ),
        any(_row_budget_value_present(row) for row in contributions),
    )


def code_budget_amount(rows: Sequence[Mapping[str, Any]]) -> float:
    """Return one recognized code's own workbook budget amount."""

    return code_budget_amount_with_presence(rows)[0]


def reconciled_budget_allocation(
    rows_by_code: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    authoritative_total: Any,
) -> BudgetAllocationResult:
    """Preserve source summary and per-code values; calculate differences only.

    A child sum cannot replace a parent, including an explicit zero parent.
    The non-overlapping finest-detail sum is diagnostic evidence, not authority.
    """

    from costflow.cost_rollup import budget_leaf_codes

    declared_total = round(amount_value(authoritative_total), 2)

    def leaf_total(amounts: Mapping[str, float]) -> float:
        leaves = budget_leaf_codes(
            dict(amounts),
            declared_codes=amounts.keys(),
        )
        return round(sum(float(amounts[code]) for code in leaves), 2)

    default_amounts: dict[str, float] = {}
    for code, rows in rows_by_code.items():
        amount, present = code_budget_amount_with_presence(list(rows))
        if not present:
            continue
        default_amounts[str(code)] = amount
    default_total = leaf_total(default_amounts)
    if default_amounts:
        return BudgetAllocationResult(
            amounts=default_amounts,
            source_declared_total=declared_total,
            authoritative_total=declared_total,
            allocated_total=default_total,
            strategy="source_preserved",
            state="verified",
            diagnostics=budget_contribution_diagnostics(
                rows_by_code, default_amounts, declared_total, default_total
            ),
        )

    # A recognized code with a blank budget cell is not an entered zero.  With
    # no explicit detail value, retain the workbook total at the project
    # boundary instead of fabricating a zero allocation.
    return BudgetAllocationResult(
        amounts={},
        source_declared_total=declared_total,
        authoritative_total=declared_total,
        allocated_total=0.0,
        strategy="project_total_only",
        state="verified_total_only",
        diagnostics=budget_contribution_diagnostics(
            rows_by_code, {}, declared_total, declared_total
        ),
    )


def budget_contribution_diagnostics(
    rows_by_code: Mapping[str, Sequence[Mapping[str, Any]]],
    amounts: Mapping[str, float],
    declared_total: float,
    calculated_total: float,
) -> dict[str, Any]:
    """Explain the exact contribution selection without inferring faulty source cells."""
    from costflow.cost_rollup import budget_leaf_codes, code_ancestors

    leaf_codes = set(budget_leaf_codes(dict(amounts), declared_codes=amounts.keys()))
    rows: list[dict[str, Any]] = []
    for code, source_rows in rows_by_code.items():
        selected = {id(row) for row in code_budget_contribution_rows(source_rows)}
        for row in source_rows:
            if not _row_budget_value_present(row):
                continue
            rows.append({
                "version_id": str(row.get("version_id") or ""),
                "sheet_name": str(row.get("sheet_name") or ""),
                "row_index": row.get("row_index"),
                "cost_code": code,
                "description": str(row.get("item") or row.get("description") or ""),
                "amount": amount_value(row.get("budget")),
                "contributes": code in leaf_codes and id(row) in selected,
                "outline_level": row.get("outline_level", 0),
                "is_breakdown": bool(row.get("is_breakdown")),
                "has_outline_budget_detail": bool(row.get("has_outline_budget_detail")),
            })
    rows.sort(key=lambda row: (row["version_id"], row["sheet_name"],
                              -1 if row["row_index"] is None else row["row_index"]))
    differences = []
    for position, parent in enumerate(rows):
        if parent["is_breakdown"]:
            continue
        # Physical outline membership is authoritative when present. Otherwise
        # compare an explicit code subtotal with its contributing descendants.
        following = []
        for child in rows[position + 1:]:
            if (child["version_id"], child["sheet_name"]) != (
                parent["version_id"], parent["sheet_name"]
            ) or child["outline_level"] <= parent["outline_level"]:
                break
            if child["outline_level"] == parent["outline_level"] + 1:
                following.append(child)
        # Uncoded details belong to the preceding coded source row. Their
        # values are comparison evidence even when the parent is already the
        # finest entered code used by the project-level detail check.
        if not following:
            for child in rows[position + 1:]:
                if (child["version_id"], child["sheet_name"], child["cost_code"]) != (
                    parent["version_id"], parent["sheet_name"], parent["cost_code"]
                ) or not child["is_breakdown"]:
                    break
                following.append(child)
        children = following or [
            child for child in rows
            if child["contributes"]
            and child["version_id"] == parent["version_id"]
            and child["sheet_name"] == parent["sheet_name"]
            and parent["cost_code"] in code_ancestors(child["cost_code"])
            and parent["cost_code"] != child["cost_code"]
        ]
        if not children:
            continue
        detail = round(sum(child["amount"] for child in children), 2)
        difference = round(detail - parent["amount"], 2)
        if abs(difference) >= 0.01:
            differences.append({"source": parent, "children": children,
                                "calculated_total": detail, "difference": difference})
    return {"source_declared_total": declared_total,
            "calculated_total": calculated_total,
            "difference": round(calculated_total - declared_total, 2),
            "rows": rows, "parent_differences": differences}
