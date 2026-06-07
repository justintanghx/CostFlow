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

    - ``rows``：某些 record 的全部 split 行（两层: 流程行L1/拆分科目行L3/无需拆分行L0; 遗留L2）。
      每行需有 ``row_id`` / ``record_id`` / ``level`` / ``parent_row_id``。
    - ``keep_leaf(row)``：对**取数叶子行**(无子行的行: 无需拆分行0 / 拆分科目行3; 遗留L2)
      返回是否保留（True=显示）。通常 = 主程序的项目匹配器作用在该行「识别项目名称」上。

    规则（按 record 分组处理）：
    * 叶子行未命中 → 隐藏它（连带其子孙）。
    * 流程行(L1) 在"本流程有任一叶子被隐藏"时隐藏（避免汇总额与所显示子行对不上）。
    """
    by_record: dict[Any, list[Any]] = {}
    for r in rows:
        by_record.setdefault(getattr(r, "record_id", None), []).append(r)

    hide: set[str] = set()
    for rrows in by_record.values():
        # 方案甲: 取数叶子 = 无子行的行(拆分科目行L3 / 叶子拆分项目行L2(mismatch) / 无需拆分行L0)。
        parent_ids = {
            getattr(r, "parent_row_id", None) for r in rrows if getattr(r, "parent_row_id", None)
        }
        kids: dict[str, list[Any]] = {}
        for r in rrows:
            pid = getattr(r, "parent_row_id", None)
            if pid:
                kids.setdefault(pid, []).append(r)
        hidden_leaf_ids: set[str] = set()
        for leaf in rrows:
            if leaf.row_id in parent_ids:
                continue  # 非叶子(有子行)
            if keep_leaf(leaf):
                continue
            hide.add(leaf.row_id)
            hidden_leaf_ids.add(leaf.row_id)
        if not hidden_leaf_ids:
            continue
        # 某拆分项目行(L2)的所有(科目行)子叶子都被隐藏 → 连该项目行一起隐藏。
        for r in rrows:
            if getattr(r, "level", None) == 2 and r.row_id in parent_ids:
                child_ids = [c.row_id for c in kids.get(r.row_id, [])]
                if child_ids and all(c in hidden_leaf_ids for c in child_ids):
                    hide.add(r.row_id)
        # 流程行(L1): 本流程有任一叶子被隐藏 → 隐藏(否则汇总额与所显示对不上)。
        l1 = next((r for r in rrows if getattr(r, "level", None) == 1), None)
        if l1 is not None:
            hide.add(l1.row_id)
    return hide
