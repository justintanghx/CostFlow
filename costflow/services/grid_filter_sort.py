"""Pure header filter/sort helpers shared by main and scoped grids."""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Iterable, Mapping, MutableMapping, MutableSet, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from costflow.services.grid_amounts import (
    ADDITIVE_HIERARCHY_AMOUNT_KEYS,
    business_amount_identity,
    row_amount_decimal,
)
from costflow.services.header_filter_spec import SORT_DESC, HeaderFilterSpec
from costflow.services.summary_number_format import SUMMARY_NUMBER_KEYS, summary_decimal

_COST_CODE_IDENTITY_FILTER_KEYS = frozenset({"cc_code", "cc_desc_zh"})


def retain_row_ancestors(rows: Sequence[Any], row_ids: Iterable[str]) -> list[Any]:
    """Select stable row identities and their ancestors without copying values.

    Preserve input order. Missing parents add no synthetic rows; already visited
    identities stop cyclic chains. Each selected ancestor is traversed once.
    """
    parents = {str(row.row_id): str(row.parent_row_key or "") for row in rows}
    keep = {str(value) for value in row_ids if str(value)}
    pending = list(keep)
    while pending:
        parent = parents.get(pending.pop(), "")
        if parent and parent not in keep:
            keep.add(parent)
            pending.append(parent)
    return [row for row in rows if str(row.row_id) in keep]


@dataclass(frozen=True)
class CostCodeFilterScope:
    """Explicit footer/display scope for a Cost Code header filter.

    ``project`` means no filter is active, ``flow_subset`` means a detail-level
    condition owns the result, and ``cost_code_subset`` means the user selected
    one or more Cost Code headers whose complete subtrees are the result.
    """

    kind: str = "project"
    selected_root_ids: tuple[str, ...] = ()
    owner_row_ids: tuple[str, ...] = ()
    all_roots_l1: bool = False


def derive_cost_code_filter_scope(
    rows: Sequence[Any],
    filters: Mapping[str, HeaderFilterSpec],
    *,
    external_filter_active: bool = False,
) -> CostCodeFilterScope:
    """Classify filter intent and bind selected subject roots by row identity.

    A subject-only filter matches authoritative header rows, never the copied
    Cost Code text carried by detail leaves.  Mixing it with a project, vendor,
    workflow, status, or other detail condition deliberately becomes a
    ``flow_subset`` so financial group values cannot leak into a detail result.
    """

    active = {str(key): spec for key, spec in (filters or {}).items()}
    if external_filter_active or any(
        key not in _COST_CODE_IDENTITY_FILTER_KEYS for key in active
    ):
        return CostCodeFilterScope(kind="flow_subset")
    if not active:
        return CostCodeFilterScope()

    row_list = list(rows)
    row_by_id = {
        str(getattr(row, "row_id", "") or ""): row
        for row in row_list
        if str(getattr(row, "row_id", "") or "")
    }

    def is_subject_header(row: Any) -> bool:
        raw = getattr(row, "raw_cells", {}) or {}
        try:
            level = int(getattr(row, "cost_code_level", 0) or 0)
        except (TypeError, ValueError):
            return False
        return (
            bool(getattr(row, "is_group", False))
            and str(raw.get("row_kind") or "").strip().casefold() == "header"
            and level in {1, 2, 3}
        )

    matched_ids: list[str] = []
    for row in row_list:
        if not is_subject_header(row):
            continue
        cells = getattr(row, "cells", {}) or {}
        backgrounds = getattr(row, "cell_backgrounds", {}) or {}
        if all(
            spec.matches(str(cells.get(key, "")), str(backgrounds.get(key, "")))
            for key, spec in active.items()
        ):
            matched_ids.append(str(getattr(row, "row_id", "") or ""))

    matched_set = set(matched_ids)
    selected_roots: list[str] = []
    for row_id in matched_ids:
        parent_id = str(getattr(row_by_id[row_id], "parent_row_key", "") or "")
        seen: set[str] = set()
        shadowed = False
        while parent_id and parent_id not in seen:
            seen.add(parent_id)
            if parent_id in matched_set:
                shadowed = True
                break
            parent = row_by_id.get(parent_id)
            if parent is None:
                break
            parent_id = str(getattr(parent, "parent_row_key", "") or "")
        if not shadowed:
            selected_roots.append(row_id)

    root_set = set(selected_roots)
    owner_ids: list[str] = []
    seen_cost_codes: set[str] = set()
    for row in row_list:
        if not is_subject_header(row):
            continue
        row_id = str(getattr(row, "row_id", "") or "")
        cursor = row_id
        seen: set[str] = set()
        in_selected_subtree = False
        while cursor and cursor not in seen:
            seen.add(cursor)
            if cursor in root_set:
                in_selected_subtree = True
                break
            parent = row_by_id.get(cursor)
            if parent is None:
                break
            cursor = str(getattr(parent, "parent_row_key", "") or "")
        if not in_selected_subtree:
            continue
        raw = getattr(row, "raw_cells", {}) or {}
        identity = str(
            raw.get("scope_cost_code_key") or raw.get("scope_cost_code") or row_id
        ).strip()
        if identity in seen_cost_codes:
            continue
        seen_cost_codes.add(identity)
        owner_ids.append(row_id)

    return CostCodeFilterScope(
        kind="cost_code_subset",
        selected_root_ids=tuple(selected_roots),
        owner_row_ids=tuple(owner_ids),
        all_roots_l1=bool(selected_roots)
        and all(
            int(getattr(row_by_id[row_id], "cost_code_level", 0) or 0) == 1
            for row_id in selected_roots
        ),
    )


def apply_cost_code_filter_scope(
    rows: Sequence[Any],
    scope: CostCodeFilterScope,
) -> list[Any]:
    """Project complete selected subject subtrees plus context ancestors."""

    row_list = list(rows)
    if scope.kind != "cost_code_subset":
        return row_list
    if not scope.selected_root_ids:
        return []
    row_by_id = {
        str(getattr(row, "row_id", "") or ""): row
        for row in row_list
        if str(getattr(row, "row_id", "") or "")
    }
    root_ids = set(scope.selected_root_ids)
    keep_ids: set[str] = set()
    for row in row_list:
        row_id = str(getattr(row, "row_id", "") or "")
        cursor = row_id
        seen: set[str] = set()
        while cursor and cursor not in seen:
            seen.add(cursor)
            if cursor in root_ids:
                keep_ids.add(row_id)
                break
            parent = row_by_id.get(cursor)
            if parent is None:
                break
            cursor = str(getattr(parent, "parent_row_key", "") or "")
    for root_id in root_ids:
        cursor = root_id
        seen: set[str] = set()
        while cursor and cursor not in seen:
            seen.add(cursor)
            keep_ids.add(cursor)
            row = row_by_id.get(cursor)
            if row is None:
                break
            cursor = str(getattr(row, "parent_row_key", "") or "")
    return [
        row
        for row in row_list
        if str(getattr(row, "row_id", "") or "") in keep_ids
    ]


def serialize_header_filters(filters: Mapping[str, Any]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for key, val in (filters or {}).items():
        if isinstance(val, HeaderFilterSpec):
            out[str(key)] = val.to_dict()
        elif isinstance(val, dict):
            out[str(key)] = dict(val)
    return out


def deserialize_header_filters(payload: Mapping[str, Any]) -> dict[str, HeaderFilterSpec]:
    restored: dict[str, HeaderFilterSpec] = {}
    for key, val in (payload or {}).items():
        if isinstance(val, HeaderFilterSpec):
            restored[str(key)] = val
        elif isinstance(val, dict):
            restored[str(key)] = HeaderFilterSpec.from_dict(val)
    return restored


def serialize_header_sorts(sorts: Mapping[str, str]) -> list[list[str]]:
    return [[str(k), str(v)] for k, v in (sorts or {}).items()]


def deserialize_header_sorts(entries: Sequence[Sequence[str]]) -> dict[str, str]:
    ordered: dict[str, str] = {}
    for entry in entries or ():
        if isinstance(entry, (list, tuple)) and len(entry) == 2:
            ordered[str(entry[0])] = str(entry[1])
    return ordered


def cascading_rows(
    rows: Sequence[Any],
    filters: Mapping[str, HeaderFilterSpec],
    col_key: str,
    *,
    column_keys: Iterable[str] | None = None,
) -> list[Any]:
    """递进筛选 (Excel/WPS)：返回"应用了除 ``col_key`` 自己以外的所有列筛选"后的行。

    打开某一列的筛选菜单时，用它来收集候选值/颜色——这样候选只会是"在当前其它筛选下
    确实存在"的值，用户勾选后再 AND 起来就不会出现"全空"。忽略 col_key 自己的筛选是为了
    让用户仍能看到/改动本列的全部候选（否则本列会被自己锁死）。
    """
    others = {k: v for k, v in (filters or {}).items() if k != col_key}
    if not others:
        return list(rows)
    return apply_header_state_to_rows(rows, others, {}, column_keys=column_keys)


def apply_header_state_to_rows(
    rows: Sequence[Any],
    filters: Mapping[str, HeaderFilterSpec],
    sorts: Mapping[str, str],
    *,
    column_keys: Iterable[str] | None = None,
) -> list[Any]:
    """Filter then multi-level sort grid rows (stable, earliest sort = highest priority)."""
    if not filters and not sorts:
        return list(rows)
    allowed = set(column_keys or ())
    active_filters = (
        {k: v for k, v in filters.items() if k in allowed}
        if allowed
        else dict(filters)
    )
    active_sorts = (
        {k: v for k, v in sorts.items() if k in allowed} if allowed else dict(sorts)
    )
    if not active_filters and not active_sorts:
        return list(rows)
    row_list = list(rows)
    if active_filters:
        row_list = [
            row
            for row in row_list
            if all(
                spec.matches(
                    str(getattr(row, "cells", {}).get(k, "")),
                    str(getattr(row, "cell_backgrounds", {}).get(k, "")),
                )
                for k, spec in active_filters.items()
            )
        ]

    def _make_keyfn(col_key: str):
        def keyfn(row):
            val = getattr(row, "cells", {}).get(col_key, "")
            if col_key in SUMMARY_NUMBER_KEYS and val is not None and str(val).strip():
                raw = getattr(row, "raw_cells", {}).get(col_key, val)
                numeric = summary_decimal(raw)
                if numeric is not None:
                    return (0, numeric)
            try:
                return (0, float(str(val).replace(",", "").replace("$", "")))
            except (ValueError, TypeError):
                return (1, str(val).lower())

        return keyfn

    for col_key, direction in reversed(list(active_sorts.items())):
        row_list.sort(key=_make_keyfn(col_key), reverse=(direction == SORT_DESC))
    return row_list


def apply_header_state_to_hierarchy(
    rows: Sequence[Any],
    filters: Mapping[str, HeaderFilterSpec],
    sorts: Mapping[str, str],
    *,
    column_keys: Iterable[str] | None = None,
    aggregate_keys: Iterable[str] = (),
) -> list[Any]:
    """Filter hierarchy leaves, retain their ancestors and refresh leaf-owned sums.

    Group rows are presentation summaries, not independent business facts.  A
    normal row-by-row filter drops their blank identity cells and leaves an
    orphan detail; keeping their old amount cells would instead expose an
    unfiltered subtotal.  This helper derives a display-only hierarchy from
    the matching leaves and recomputes only the two fields whose ownership is
    unambiguous at that seam: split-leaf amount and record-deduped flow amount.
    Other financial formulas remain bound to their authoritative contract.
    """

    row_list = list(rows)
    if not (filters or sorts) or not any(
        bool(getattr(row, "is_group", False))
        or str(getattr(row, "parent_row_key", "") or "")
        for row in row_list
    ):
        return apply_header_state_to_rows(
            row_list,
            filters,
            sorts,
            column_keys=column_keys,
        )

    leaves = [row for row in row_list if not bool(getattr(row, "is_group", False))]
    matched_leaves = apply_header_state_to_rows(
        leaves,
        filters,
        sorts,
        column_keys=column_keys,
    )
    row_by_id = {
        str(getattr(row, "row_id", "") or ""): row
        for row in row_list
        if str(getattr(row, "row_id", "") or "")
    }
    kept_ids = {
        str(getattr(row, "row_id", "") or "")
        for row in matched_leaves
        if str(getattr(row, "row_id", "") or "")
    }
    if not filters:
        # Sorting is presentation-only and must never remove an empty subject
        # group (or a group-only verified projection with no detail leaves).
        kept_ids.update(
            str(getattr(row, "row_id", "") or "")
            for row in row_list
            if bool(getattr(row, "is_group", False))
            and str(getattr(row, "row_id", "") or "")
        )
    safe_aggregate_keys = set(aggregate_keys) & ADDITIVE_HIERARCHY_AMOUNT_KEYS
    group_totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    group_seen: dict[tuple[str, str], set[tuple[object, ...]]] = defaultdict(set)
    group_flow_ids: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for leaf in matched_leaves:
        amount_facts = {
            key: (business_amount_identity(leaf, key), row_amount_decimal(leaf, key))
            for key in safe_aggregate_keys
        }
        flow_identity = (
            str(getattr(leaf, "source_key", "") or ""),
            str(getattr(leaf, "record_key", "") or ""),
        )
        seen: set[str] = set()
        parent_id = str(getattr(leaf, "parent_row_key", "") or "")
        while parent_id and parent_id not in seen:
            seen.add(parent_id)
            kept_ids.add(parent_id)
            parent = row_by_id.get(parent_id)
            if parent is None:
                break
            if bool(getattr(parent, "is_group", False)):
                for key, (amount_identity, amount) in amount_facts.items():
                    group_key = (parent_id, key)
                    if amount_identity in group_seen[group_key]:
                        continue
                    group_seen[group_key].add(amount_identity)
                    group_totals[group_key] += amount
                group_flow_ids[parent_id].add(flow_identity)
            parent_id = str(getattr(parent, "parent_row_key", "") or "")

    mutable_row_fields = (
        "cells",
        "raw_cells",
        "semantic_edit_values",
        "editable_override",
        "readonly_override",
        "cell_backgrounds",
        "cell_fg",
        "cell_bold",
        "tooltips",
        "shared_columns",
        "span_overrides",
        "footer_own",
    )

    def projection_copy(row: Any) -> Any:
        clone = copy.copy(row)
        for field_name in mutable_row_fields:
            value = getattr(row, field_name, None)
            if isinstance(value, dict):
                setattr(clone, field_name, dict(value))
            elif isinstance(value, set):
                setattr(clone, field_name, set(value))
            elif isinstance(value, (MutableMapping, MutableSet)):
                setattr(clone, field_name, copy.copy(value))
        return clone

    # Only group totals are rewritten below. Leaves retain the same working
    # rows as flat filtering; their authoritative values and edit overlays
    # must not be copied into another full-table display collection.
    filtered = [
        projection_copy(row) if bool(getattr(row, "is_group", False)) else row
        for row in row_list
        if str(getattr(row, "row_id", "") or "") in kept_ids
    ]
    filtered_by_id = {
        str(getattr(row, "row_id", "") or ""): row
        for row in filtered
        if str(getattr(row, "row_id", "") or "")
    }

    for group_id, group in filtered_by_id.items():
        if not bool(getattr(group, "is_group", False)):
            continue
        for key in safe_aggregate_keys:
            clean_total = group_totals[(group_id, key)].quantize(Decimal("0.01"))
            group.raw_cells[key] = float(clean_total)
            group.cells[key] = f"{clean_total:,.2f}"
        if "flow_count" in (getattr(group, "raw_cells", {}) or {}):
            group.raw_cells["flow_count"] = len(group_flow_ids[group_id])

    if not sorts:
        return filtered

    # Sorting a hierarchy as one flat list can move a leaf above its parent.
    # Apply the requested order only among direct siblings.  Sorting groups and
    # leaves independently preserves a valid outline tree while still allowing
    # a group-only Cost Code result to sort by its visible header values.
    leaf_rank = {
        str(getattr(row, "row_id", "") or ""): index
        for index, row in enumerate(matched_leaves)
    }
    children: dict[str, list[Any]] = {}
    roots: list[Any] = []
    visible_ids = set(filtered_by_id)
    for row in filtered:
        parent_id = str(getattr(row, "parent_row_key", "") or "")
        if parent_id and parent_id in visible_ids:
            children.setdefault(parent_id, []).append(row)
        else:
            roots.append(row)

    def ordered(nodes: Sequence[Any]) -> list[Any]:
        groups = [node for node in nodes if bool(getattr(node, "is_group", False))]
        leaves = [node for node in nodes if not bool(getattr(node, "is_group", False))]
        groups = apply_header_state_to_rows(
            groups,
            {},
            sorts,
            column_keys=column_keys,
        )
        leaves.sort(
            key=lambda node: leaf_rank.get(
                str(getattr(node, "row_id", "") or ""),
                len(leaf_rank),
            )
        )
        return [*groups, *leaves]

    result: list[Any] = []

    def append_subtree(row: Any) -> None:
        result.append(row)
        row_id = str(getattr(row, "row_id", "") or "")
        for child in ordered(children.get(row_id, ())):
            append_subtree(child)

    for root in ordered(roots):
        append_subtree(root)
    return result
