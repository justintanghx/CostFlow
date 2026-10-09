"""R1 流程身份迁移(重导取数正确性·缺口A·owner D7) —— 无单号流程改金额/详情致"指纹身份"变时, 别丢用户手改。

# 大白话(治什么病)
没有 request 单号的流程, 身份 = (类型+金额+收付款+详情) 的指纹。所以**金额一改、详情一改 → 指纹变 →
被当成全新流程**, 旧流程被删、用户在旧流程上的手改(单元格编辑、手改拆分行、识别覆盖、计入动态覆盖)全成孤儿。
本模块在重导时把"消失的旧流程 ↔ 新出现的流程"按**相似度**配对: 高把握(≥0.85, 双向唯一)→ 自动迁移手改;
中等把握(0.6–0.85)→ 转人工复核(写 conflict_log); 低把握 → 当成真·新流程(保护"确实是新流程"的情形)。

# 设计立场(owner 铁律: 绝不静默丢 / 绝不错配)
- **漏配可接受**(退化成今天的孤儿, 人工可救); **错配不可接受**(把 A 的手改安到 B 头上 = 财务张冠李戴)。
  故: 只配**有单号才稳定不动**之外的指纹键流程; 只迁**真带用户数据**的旧流程(缩小误配面); 双向唯一匹配 +
  高阈值; 全程审计留痕、整事务可回滚。**自动迁移四道硬闸(审计 #12 张冠李戴根治)**: ①空字段不计分(空对空不算同)
  ②金额必须精确相等(一变即降复核, 去掉原 ±5% 自动容差) ③收款方必须均非空且相等(跨/缺收款方封顶到复核)
  ④候选有歧义(两个近似分差 < 边界)即降复核, 绝不盲选。任一不满足 → 至多复核, 绝不自动。
- 纯匹配函数 :func:`align_identities` 无副作用、可单测到位; 落库迁移 :func:`migrate_identities` 另文(R1b)。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from costflow.schema import _record_key_part, record_id_for_key

#: 只迁移**指纹键**流程(record_key 含此标记); 有单号的 ``:request:`` 身份稳定、改金额/状态也不变 → 不在此列。
_FP_MARK = ":fingerprint:"

#: 自动迁移阈值 / 转复核下限(owner D7)。
HIGH = 0.85
REVIEW = 0.60

#: 相似度权重(总和=1.0)。payee(收款方)最强信号。
_W_PAYEE = 0.40
_W_PAYER = 0.15
_W_PROJECT = 0.20
_W_REASON = 0.10
_W_AMOUNT = 0.10
_W_DETAILS = 0.05

#: 审计 #12 张冠李戴根治: 头名候选若不比次名高出此分差 → 视为有歧义 → 不自动迁移、只复核。
_AMBIGUITY_MARGIN = 0.15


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

    migrations: list[IdentityMatch] = field(default_factory=list)
    reviews: list[IdentityMatch] = field(default_factory=list)


def _is_fp_key(rk: Any) -> bool:
    return _FP_MARK in str(rk or "")


def _t(s: Any) -> str:
    """文本规范化(复用认重口径: trim/折叠空白/casefold)。"""
    return _record_key_part(s)


def _field_eq(x: Any, y: Any) -> bool:
    """两侧规范化后**均非空且相等**才算匹配。

    审计 #12 张冠李戴根治: **空==空不计分**。payer/项目/原因/详情这些元数据经常整列缺失, 若空对空也给
    满分, 仅凭"收款方相同"就能把分数凑到自动迁移阈值 → 把 A 的手改安到另一笔真流程 B 头上(财务张冠李戴)。
    """
    nx = _t(x)
    return bool(nx) and nx == _t(y)


def _amount_exact(a: Any, b: Any) -> bool:
    """金额是否**精确相等**(规范化数值; 非数则文本精确且非空)。

    审计 #12: 去掉原 ±5% 容差。auto 自动迁移要求金额精确相等; 金额一旦不同(哪怕落在 ±5% 内)→ 无法确信
    是同一笔(可能是同供应商两笔近额付款)→ 至多进复核, 绝不自动(见 :func:`similarity` 封顶逻辑)。
    """
    try:
        fa = float(str(a).replace(",", "").strip() or "nan")
        fb = float(str(b).replace(",", "").strip() or "nan")
    except (TypeError, ValueError):
        return bool(_t(a)) and _t(a) == _t(b)
    if fa != fa or fb != fb:  # nan(空/非数)→ 退回文本精确且非空
        return bool(_t(a)) and _t(a) == _t(b)
    return fa == fb


def similarity(v: dict[str, Any], a: dict[str, Any]) -> float:
    """旧流程 ``v`` 与新流程 ``a`` 的相似度 [0,1]。

    审计 #12 张冠李戴根治三道: ①空字段不计分(:func:`_field_eq` 均非空才算) ②金额非精确相等 → 封顶 REVIEW
    (近额/改额绝不自动) ③收款方非"均非空且相等"(含两侧皆空)→ 封顶 REVIEW(跨/缺收款方绝不自动迁移)。
    """
    payee_eq = _field_eq(v.get("payee"), a.get("payee"))
    amount_exact = _amount_exact(v.get("amount"), a.get("amount"))
    score = 0.0
    if payee_eq:
        score += _W_PAYEE
    if _field_eq(v.get("payer"), a.get("payer")):
        score += _W_PAYER
    if _field_eq(v.get("desc_project"), a.get("desc_project")):
        score += _W_PROJECT
    if _field_eq(v.get("desc_reason"), a.get("desc_reason")):
        score += _W_REASON
    if amount_exact:
        score += _W_AMOUNT
    if _field_eq(v.get("desc_details"), a.get("desc_details")):
        score += _W_DETAILS
    if not payee_eq or not amount_exact:
        score = min(score, REVIEW)  # 收款方不确定 / 金额变了: 至多进复核, 绝不自动迁移
    return score


def _bucket(r: dict[str, Any]) -> str:
    """弱指纹分桶 = 收款方(避免 O(n²); 不同收款方本就不该自动配, 分到不同桶天然不互比)。"""
    return _t(r.get("payee"))


def align_identities(
    prev_rows: Iterable[dict[str, Any]],
    new_rows: Iterable[dict[str, Any]],
    record_ids_with_user_data: set[int],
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

    buckets: dict[str, list[dict[str, Any]]] = {}
    for a in appeared:
        buckets.setdefault(_bucket(a), []).append(a)

    pairs: list[tuple] = []  # (score, v, a)
    for v in vanished:
        for a in buckets.get(_bucket(v), []):
            s = similarity(v, a)
            if s >= REVIEW:
                pairs.append((s, v, a))
    pairs.sort(key=lambda t: t[0], reverse=True)

    # 审计 #12 歧义检测: 收集每个 v / a 的全部候选分。某流程若有两个分数相近(差 < _AMBIGUITY_MARGIN)的
    # 候选 → 无法确信配哪个 → 不自动迁移、只复核(原代码靠 DB 行序破平, 等于盲选一个 = 张冠李戴风险)。
    v_cands: dict[str, list[float]] = {}
    a_cands: dict[str, list[float]] = {}
    for s, v, a in pairs:
        v_cands.setdefault(str(v.get("record_key") or ""), []).append(s)
        a_cands.setdefault(str(a.get("record_key") or ""), []).append(s)

    def _contested(scores: list[float], top: float) -> bool:
        """除头名外, 还有候选落在 [top-margin, top] → 有歧义。"""
        return sum(1 for x in scores if x >= top - _AMBIGUITY_MARGIN) >= 2

    used_v: set[str] = set()
    used_a: set[str] = set()
    plan = IdentityPlan()
    for s, v, a in pairs:
        vk = str(v.get("record_key") or "")
        ak = str(a.get("record_key") or "")
        if vk in used_v or ak in used_a:
            continue  # 双向唯一: 各流程只配一次
        used_v.add(vk)
        used_a.add(ak)
        m = IdentityMatch(vk, ak, record_id_for_key(vk), record_id_for_key(ak), round(s, 4))
        ambiguous = _contested(v_cands.get(vk, []), s) or _contested(a_cands.get(ak, []), s)
        auto = s >= HIGH and not ambiguous
        (plan.migrations if auto else plan.reviews).append(m)
    return plan


# ── R1b 落库迁移(把用户手改从旧 record_id 搬到新 record_id) ─────────────────────
# 设计: 迁移 = 本地"重新挂接"派生写 → 走 ``db.transaction(suppress_outbox=True)`` **不入队同步**
# (与 split 重算同列, 见 db.transaction 文档)。每台机各自重导各自重挂, 避免跨机 row_id 改名风暴。
# 全有或全无: 任一对迁移异常 → 整事务回滚, 退化成今天的孤儿(人工可救), 绝不半迁致财务张冠李戴。


def record_ids_with_user_data(db) -> set[int]:
    """有**用户手改**的 record_id 集合 = ``cell_state`` ∪ ``split_rows`` 的 is_user_modified=1。

    只迁这些(缩小误配面: 没手改的旧流程消失就让它消失, 无需迁; 云端/刷新来源的非用户覆盖会自行重建)。"""
    ids: set[int] = set()
    for sql in (
        "SELECT DISTINCT record_id FROM cell_state WHERE is_user_modified=1",
        "SELECT DISTINCT record_id FROM split_rows WHERE is_user_modified=1",
    ):
        for r in db.fetchall(sql):
            try:
                rid = int(r["record_id"])
            except (TypeError, ValueError, KeyError):
                continue
            if rid:
                ids.add(rid)
    return ids


def _rewrite_prefix(value: Any, old_pre: str, new_pre: str) -> Any:
    """``{old_rid}-…`` 形式的 row_id/parent_row_id 前缀改写成 ``{new_rid}-…``; 不符前缀则原样返回。"""
    s = str(value or "")
    return new_pre + s[len(old_pre) :] if s.startswith(old_pre) else value


def _migrate_one(conn, old_rid: int, new_rid: int) -> None:
    """把单对(旧→新)的用户手改在已开事务的 ``conn`` 上原地改键。调用方负责事务/回滚。"""
    old_pre, new_pre = f"{old_rid}-", f"{new_rid}-"

    # 1) cell_state(主键 record_id,column; 含识别覆盖/计入动态覆盖等所有单格手改)。
    #    新流程刚导入应无任何 cell_state → 先防御性清掉新 id 上与旧 id 同列的残留, 再整体改键。
    conn.execute(
        "DELETE FROM cell_state WHERE record_id=? AND column IN "
        "(SELECT column FROM cell_state WHERE record_id=?)",
        (new_rid, old_rid),
    )
    conn.execute("UPDATE cell_state SET record_id=? WHERE record_id=?", (new_rid, old_rid))

    # 2) split_rows(只迁用户手改行 is_user_modified=1): record_id + row_id/parent_row_id 前缀一起改写。
    #    record_id 嵌在 row_id 前缀里(split_engine: "<rid>-L1"/"<rid>-L2-i"/"<rid>-L3-i-j"),
    #    漏改 row_id 则拆分行脱父→错算。前缀确定性改写(非按父 id 反查), 故循环内任意顺序结果一致。
    split = conn.execute(
        "SELECT row_id, parent_row_id FROM split_rows WHERE record_id=? AND is_user_modified=1",
        (old_rid,),
    ).fetchall()
    for sr in split:
        old_row_id, old_parent = sr[0], sr[1]
        new_row_id = _rewrite_prefix(old_row_id, old_pre, new_pre)
        new_parent = _rewrite_prefix(old_parent, old_pre, new_pre)
        if new_row_id != old_row_id:
            conn.execute(
                "DELETE FROM split_rows WHERE row_id=?", (new_row_id,)
            )  # 防御: 新 id 应为空
        conn.execute(
            "UPDATE split_rows SET record_id=?, row_id=?, parent_row_id=? WHERE row_id=?",
            (new_rid, new_row_id, new_parent, old_row_id),
        )

    # 3) adjustment_log(修改记录显示线, append-only): 同样改 record_id + row_id 前缀, 保住编辑历史。
    #    row_id 在 append 里可能退化成 str(record_id)(无 row_id 的整记录级编辑)→ 一并归位到 str(new_rid)。
    logs = conn.execute(
        "SELECT id, row_id FROM adjustment_log WHERE record_id=?", (old_rid,)
    ).fetchall()
    for lr in logs:
        log_id, old_lrid = lr[0], lr[1]
        if str(old_lrid or "") == str(old_rid):
            new_lrid: Any = str(new_rid)
        else:
            new_lrid = _rewrite_prefix(old_lrid, old_pre, new_pre)
        conn.execute(
            "UPDATE adjustment_log SET record_id=?, row_id=? WHERE id=?",
            (new_rid, new_lrid, log_id),
        )


def migrate_identities(db, plan: IdentityPlan) -> int:
    """执行 ``plan.migrations`` 全部高把握配对的手改迁移。返回成功迁移的对数。

    单一 ``suppress_outbox`` 事务包裹全部对 → 全有或全无; 无迁移则零动作(不开事务)。"""
    migs = list(plan.migrations)
    if not migs:
        return 0
    with db.transaction(suppress_outbox=True) as conn:
        for m in migs:
            _migrate_one(conn, int(m.old_rid), int(m.new_rid))
    return len(migs)


__all__ = [
    "IdentityMatch",
    "IdentityPlan",
    "HIGH",
    "REVIEW",
    "similarity",
    "align_identities",
    "record_ids_with_user_data",
    "migrate_identities",
]
