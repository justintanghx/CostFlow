"""Excel/WPS 式大纲折叠的纯逻辑 (大改造III B1, 从 budget_sheet 抽出复用)。

供项目预算表 + 主网格(各视角)共用同一套「层级 / 可折叠分组」口径:
- ``classify_cost_code_level(code)``: 从一个 Cost Code 算科目层级(L1/L2/L3)。
- ``compute_outline_groups(levels)``: 从逐行层级序列算出可折叠分组(开关行→子行闭区间)。

纯函数、无 Qt、无 DB —— 既给 PyQt 的纵向大纲表头用, 也方便单测。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .cost_code_utils import normalise_cost_code

# 一个规范化后的 Cost Code 形如 ``aa-bb-cccc``。
_CODE_RE = re.compile(r"^(\d+)-(\d+)-(\d+)$")


def classify_cost_code_level(code: object) -> int:
    """从一个 Cost Code 算科目层级: L1 ``aa-00-0000`` / L2 ``aa-bb-0000`` / L3 ``aa-bb-cccc``。

    规范化后不符合 ``数字-数字-数字`` 的(空 / 标题文字等) → 0。与 budget_sheet 既有口径一致
    (``_compute_levels`` 抽取自此)。
    """
    m = _CODE_RE.match(normalise_cost_code(code) or "")
    if not m:
        return 0
    _, b, i = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return 1 if (b == 0 and i == 0) else (2 if i == 0 else 3)


def compute_outline_groups(levels: Sequence[int]) -> dict[int, tuple[int, int]]:
    """某行的下一行更深 → 该行是可折叠组的开关; 组 = 后续更深行的连续段(支持嵌套)。

    返回 ``{toggle_row_index: (start, end)}`` —— start/end 为被该开关折叠的子行闭区间。
    与 budget_sheet 既有 ``_compute_groups`` 完全等价。
    """
    n = len(levels)
    groups: dict[int, tuple[int, int]] = {}
    for i in range(n - 1):
        if levels[i + 1] > levels[i]:
            base = levels[i]
            j = i + 1
            while j < n and levels[j] > base:
                j += 1
            groups[i] = (i + 1, j - 1)
    return groups
