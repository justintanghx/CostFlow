"""项目筛选（按「识别项目名称」叶子级）纯逻辑助手。

owner 口径（2026-06-06）：项目筛选取值来自「识别项目名称」列。选某项目 → 只显示识别
项目名称属于该项目的叶子行（无需拆分行 level0 / 二级行 level2）；选「(未识别/空)」→
只显示识别为空的叶子行。一级汇总行(level1)在其任一子行被筛掉时一并隐藏（否则汇总额
与所显示子行对不上）。这不违反"金额对得上"：每条显示叶子行金额不变，项目桶合计 = 其
叶子行金额之和。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any


def compute_leaf_hide_ids(rows: Iterable[Any], keep_leaf: Callable[[Any], bool]) -> set[str]:
    """返回需隐藏的 split row_id 集合，使「项目筛选」只保留命中的叶子行。

    - ``rows``：某些 record 的全部 split 行（含 L1/L2/L3、L0）。每行需有
      ``row_id`` / ``record_id`` / ``level`` / ``parent_row_id``。
    - ``keep_leaf(row)``：对**叶子行**(level 0/2) 返回是否保留（True=显示）。
      通常 = 主程序的项目匹配器作用在该行「识别项目名称」上。

    规则（按 record 分组处理）：
    * 叶子行(0/2) 未命中 → 隐藏它，并连带隐藏它的 L3 孙行。
    * 一级汇总行(L1) 在"本流程有任一叶子被隐藏"时隐藏（避免汇总额与所显示子行对不上）。
    """
    by_record: dict[Any, list[Any]] = {}
    for r in rows:
        by_record.setdefault(getattr(r, "record_id", None), []).append(r)

    hide: set[str] = set()
    for rrows in by_record.values():
        l1 = next((r for r in rrows if getattr(r, "level", None) == 1), None)
        l3_by_parent: dict[str, list[Any]] = {}
        for r in rrows:
            if getattr(r, "level", None) == 3 and getattr(r, "parent_row_id", None):
                l3_by_parent.setdefault(r.parent_row_id, []).append(r)
        any_hidden = False
        for sr in rrows:
            if getattr(sr, "level", None) not in (0, 2):
                continue
            if keep_leaf(sr):
                continue
            hide.add(sr.row_id)
            any_hidden = True
            for child in l3_by_parent.get(sr.row_id, []):
                hide.add(child.row_id)
        if l1 is not None and any_hidden:
            hide.add(l1.row_id)
    return hide
