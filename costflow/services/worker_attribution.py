"""工人 Cost Code 归位规则（动态成本大改造 II, R2 + R4 共用）— 纯函数, 无 Qt / 无 DB。

owner 锁定: 一笔付给某工人的流程拆分额, 落到哪个 Cost Code?
  ① 该流程行**自己识别出的 Cost Code 优先**(`leaf_code` 非空 → 直接用它);
  ② 流程行识别不出码时, **回退该工人名单里的 Cost Code**:
       - 工人只有 1 个工种(1 个码) → 用它;
       - 工人有多个工种(多个码) → **歧义**(交用户手选, 不擅自归一)。

工人名单视角(R2)用它把「已申请支付金额」分摊到各工种行; 科目视角(R4)用它在叶子无码时
按工人补码。返回 ``(code, ambiguous)``。
"""

from __future__ import annotations

from typing import List, Sequence, Tuple


def attribute_code(leaf_code, worker_codes: Sequence[str]) -> Tuple[str, bool]:
    """返回 ``(code, ambiguous)``。见模块 docstring。"""
    lc = str(leaf_code or "").strip()
    codes: List[str] = []
    for c in worker_codes or ():
        c = str(c or "").strip()
        if c and c not in codes:
            codes.append(c)
    if lc:
        return (lc, False)  # ① 流程行自身识别码优先
    if len(codes) == 1:
        return (codes[0], False)  # ② 回退: 唯一工种码
    if not codes:
        return ("", False)
    return ("", True)  # ② 多工种 → 歧义待手选
