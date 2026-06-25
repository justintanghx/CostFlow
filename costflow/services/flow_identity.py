"""R1 流程身份迁移(重导取数正确性·缺口A·owner D7) —— 无单号流程改金额/详情致"指纹身份"变时, 别丢用户手改。

# 大白话(治什么病)
没有 request 单号的流程, 身份 = (类型+金额+收付款+详情) 的指纹。所以**金额一改、详情一改 → 指纹变 →
被当成全新流程**, 旧流程被删、用户在旧流程上的手改(单元格编辑、手改拆分行、识别覆盖、计入动态覆盖)全成孤儿。
本模块在重导时把"消失的旧流程 ↔ 新出现的流程"按**相似度**配对: 高把握(≥0.85, 双向唯一)→ 自动迁移手改;
中等把握(0.6–0.85)→ 转人工复核(写 conflict_log); 低把握 → 当成真·新流程(保护"确实是新流程"的情形)。

# 设计立场(owner 铁律: 绝不静默丢 / 绝不错配)
- **漏配可接受**(退化成今天的孤儿, 人工可救); **错配不可接受**(把 A 的手改安到 B 头上 = 财务张冠李戴)。
  故: 只配**有单号才稳定不动**之外的指纹键流程; 只迁**真带用户数据**的旧流程(缩小误配面); **不同收款方
  绝不自动迁移**(封顶到复核); 双向唯一匹配 + 高阈值; 全程审计留痕、整事务可回滚。
- 纯匹配函数 :func:`align_identities` 无副作用、可单测到位; 落库迁移 :func:`migrate_identities` 另文(R1b)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Set

from costflow.schema import _record_key_part, record_id_for_key

#: 只迁移**指纹键**流程(record_key 含此标记); 有单号的 ``:request:`` 身份稳定、改金额/状态也不变 → 不在此列。
_FP_MARK = ":fingerprint:"

#: 自动迁移阈值 / 转复核下限(owner D7)。
HIGH = 0.85
REVIEW = 0.60

#: 相似度权重(总和=1.0)。payee(收款方)最强信号; 金额按 ±5% 容差(治"金额小改/纠正")。
_W_PAYEE = 0.40
_W_PAYER = 0.15
_W_PROJECT = 0.20
_W_REASON = 0.10
_W_AMOUNT = 0.10
_W_DETAILS = 0.05
_AMOUNT_TOL = 0.05


@dataclass(frozen=True)
class IdentityMatch:
    """一对"旧流程 → 新流程"的身份配对(及把握度)。``*_rid`` 为 cell_state/split_rows 用的 record_id。"""

    old_key: str
    new_key: str
    old_rid: int
    new_rid: int
    score: float


@dataclass
class IdentityPlan:
    """对齐结果: ``migrations`` 高把握自动迁移; ``reviews`` 中等把握转人工复核。"""

    migrations: List[IdentityMatch] = field(default_factory=list)
    reviews: List[IdentityMatch] = field(default_factory=list)


def _is_fp_key(rk: Any) -> bool:
    return _FP_MARK in str(rk or "")


def _t(s: Any) -> str:
    """文本规范化(复用认重口径: trim/折叠空白/casefold)。"""
    return _record_key_part(s)


def _amount_close(a: Any, b: Any, tol: float = _AMOUNT_TOL) -> bool:
    """金额是否相近(±tol)。无法解析为数 → 退回文本精确比。"""
    try:
        fa = float(str(a).replace(",", "").strip() or "nan")
        fb = float(str(b).replace(",", "").strip() or "nan")
    except (TypeError, ValueError):
        return _t(a) == _t(b)
    if fa != fa or fb != fb:  # nan
        return _t(a) == _t(b)
    if fa == fb:
        return True
    denom = max(abs(fa), abs(fb))
    return denom == 0 or abs(fa - fb) / denom <= tol


def similarity(v: Dict[str, Any], a: Dict[str, Any]) -> float:
    """旧流程 ``v`` 与新流程 ``a`` 的相似度 [0,1]。**收款方不同 → 封顶 REVIEW**(跨供应商绝不自动迁移)。"""
    payee_eq = _t(v.get("payee")) == _t(a.get("payee"))
    score = 0.0
    if payee_eq:
        score += _W_PAYEE
    if _t(v.get("payer")) == _t(a.get("payer")):
        score += _W_PAYER
    if _t(v.get("desc_project")) == _t(a.get("desc_project")):
        score += _W_PROJECT
    if _t(v.get("desc_reason")) == _t(a.get("desc_reason")):
        score += _W_REASON
    if _amount_close(v.get("amount"), a.get("amount")):
        score += _W_AMOUNT
    if _t(v.get("desc_details")) == _t(a.get("desc_details")):
        score += _W_DETAILS
    if not payee_eq:
        score = min(score, REVIEW)  # 不同收款方: 至多进复核, 绝不自动迁移
    return score


def _bucket(r: Dict[str, Any]) -> str:
    """弱指纹分桶 = 收款方(避免 O(n²); 不同收款方本就不该自动配, 分到不同桶天然不互比)。"""
    return _t(r.get("payee"))


def align_identities(
    prev_rows: Iterable[Dict[str, Any]],
    new_rows: Iterable[Dict[str, Any]],
    record_ids_with_user_data: Set[int],
) -> IdentityPlan:
    """把"消失的旧指纹键流程 ↔ 新出现的指纹键流程"按相似度双向唯一配对。

    - 只考虑: 指纹键(``:fingerprint:``)、旧的已消失(record_key 不在新集合)、且 ``record_id`` **确有用户数据**
      (在 ``record_ids_with_user_data`` 里); 新的为新出现(record_key 不在旧集合)。有单号流程稳定、不参与。
    - 双向唯一(贪心按分降序), 高把握(≥HIGH)→ migrations, 中等(≥REVIEW)→ reviews, 低 → 不配(当真新流程)。"""
    prev = list(prev_rows)
    new = list(new_rows)
    new_keys = {str(r.get("record_key") or "") for r in new}
    prev_keys = {str(r.get("record_key") or "") for r in prev}

    vanished = [
        r
        for r in prev
        if _is_fp_key(r.get("record_key"))
        and str(r.get("record_key") or "") not in new_keys
        and record_id_for_key(str(r.get("record_key") or "")) in record_ids_with_user_data
    ]
    appeared = [
        r
        for r in new
        if _is_fp_key(r.get("record_key")) and str(r.get("record_key") or "") not in prev_keys
    ]
    if not vanished or not appeared:
        return IdentityPlan()

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for a in appeared:
        buckets.setdefault(_bucket(a), []).append(a)

    pairs: List[tuple] = []  # (score, v, a)
    for v in vanished:
        for a in buckets.get(_bucket(v), []):
            s = similarity(v, a)
            if s >= REVIEW:
                pairs.append((s, v, a))
    pairs.sort(key=lambda t: t[0], reverse=True)

    used_v: Set[str] = set()
    used_a: Set[str] = set()
    plan = IdentityPlan()
    for s, v, a in pairs:
        vk = str(v.get("record_key") or "")
        ak = str(a.get("record_key") or "")
        if vk in used_v or ak in used_a:
            continue  # 双向唯一: 各流程只配一次
        used_v.add(vk)
        used_a.add(ak)
        m = IdentityMatch(vk, ak, record_id_for_key(vk), record_id_for_key(ak), round(s, 4))
        (plan.migrations if s >= HIGH else plan.reviews).append(m)
    return plan


__all__ = [
    "IdentityMatch",
    "IdentityPlan",
    "HIGH",
    "REVIEW",
    "similarity",
    "align_identities",
]
