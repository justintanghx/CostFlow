"""Pure header filter/sort helpers shared by main and scoped grids."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from costflow.views.excel_header_menu import SORT_DESC, HeaderFilterSpec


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
            try:
                return (0, float(str(val).replace(",", "").replace("$", "")))
            except (ValueError, TypeError):
                return (1, str(val).lower())

        return keyfn

    for col_key, direction in reversed(list(active_sorts.items())):
        row_list.sort(key=_make_keyfn(col_key), reverse=(direction == SORT_DESC))
    return row_list
