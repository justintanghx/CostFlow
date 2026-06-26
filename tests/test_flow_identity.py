"""R1 流程身份匹配 align_identities 精度测试(重导取数正确性·缺口A)。

核心立场: **漏配可接受(退化成孤儿、人工可救), 错配不可接受(财务张冠李戴)**。故重点验证:
仅详情改、金额精确相等、强非空信号、无歧义的同一笔 → 自动迁移; 金额一变/空字段/歧义候选/不同/缺收款方
→ 至多复核绝不自动(审计 #12 张冠李戴根治); 中等把握 → 转复核; 双向唯一; 有单号流程不参与; 无用户数据不迁移。
"""

from __future__ import annotations

from costflow.schema import record_id_for_key
from costflow.services.flow_identity import HIGH, REVIEW, align_identities, similarity


def _flow(
    key,
    payee="Vendor A",
    payer="Payer1",
    project="Proj X",
    reason="材料款",
    details="发票001",
    amount=1000,
):
    return {
        "record_key": key,
        "payee": payee,
        "payer": payer,
        "desc_project": project,
        "desc_reason": reason,
        "desc_details": details,
        "amount": amount,
    }


def _rid(key):
    return record_id_for_key(key)


# ---- 自动迁移: 仅详情变(金额精确相等 + 强非空信号 + 无歧义)--------------------
def test_details_change_migrates():
    old = _flow("s:fingerprint:O", details="原始详情")
    new = _flow(
        "s:fingerprint:N", details="修正后的详情"
    )  # 金额/收付款/项目/原因全同非空, 仅详情变
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert len(plan.migrations) == 1
    m = plan.migrations[0]
    assert m.old_key == "s:fingerprint:O" and m.new_key == "s:fingerprint:N"
    assert m.old_rid == _rid("s:fingerprint:O") and m.new_rid == _rid("s:fingerprint:N")
    assert m.score >= HIGH


# ---- 审计 #12: 金额一变 → 至多复核, 绝不自动迁移(去 ±5% 自动容差)----------------
def test_amount_change_goes_to_review_not_auto():
    old = _flow("speed:fingerprint:OLD", amount=1000)
    new = _flow("speed:fingerprint:NEW", amount=1500)  # 金额大改, 其余全同非空
    plan = align_identities([old], [new], {_rid("speed:fingerprint:OLD")})
    assert plan.migrations == [], "金额变了不得自动迁移(可能是两笔不同付款)"
    assert len(plan.reviews) == 1 and plan.reviews[0].score <= REVIEW


def test_small_amount_correction_goes_to_review():
    old = _flow("s:fingerprint:O", amount=1000)
    new = _flow("s:fingerprint:N", amount=1020)  # ±5% 内的小修正 → 不再自动, 交人工复核
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert plan.migrations == [] and len(plan.reviews) == 1


# ---- 绝不自动迁移: 不同收款方 / 真·新流程 -------------------------------------
def test_different_payee_not_migrated():
    old = _flow("s:fingerprint:O", payee="供应商甲")
    new = _flow("s:fingerprint:N", payee="供应商乙")  # 收款方不同 → 分到不同桶 → 不配(当新流程)
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert plan.migrations == [] and plan.reviews == []


def test_genuinely_new_flow_not_migrated():
    old = _flow("s:fingerprint:O", payee="V", details="invoice100")
    new = _flow(  # 同收款方但其余全不同 → 仅 payee 0.4 < REVIEW → 不配
        "s:fingerprint:N",
        payee="V",
        payer="别人",
        project="别项目",
        reason="别原因",
        details="完全不同",
        amount=99999,
    )
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert plan.migrations == [] and plan.reviews == []


# ---- 中等把握 → 转复核(不自动迁移) ------------------------------------------
def test_medium_confidence_goes_to_review():
    old = _flow("s:fingerprint:O", payer="P1", reason="R1", details="D1", amount=1000)
    new = _flow(
        "s:fingerprint:N", payer="P2", reason="R2", details="D2", amount=5000
    )  # 仅 payee+project 同
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert plan.migrations == []
    assert len(plan.reviews) == 1 and REVIEW <= plan.reviews[0].score < HIGH


# ---- 双向唯一: 多个候选取最佳, 各只配一次 -------------------------------------
def test_two_way_unique_picks_best():
    old = _flow("s:fingerprint:O", details="alpha", amount=1000)
    new1 = _flow("s:fingerprint:N1", details="alpha", amount=1000)  # 全同(含金额精确)→ 1.0 自动
    new2 = _flow("s:fingerprint:N2", details="beta", amount=5000)  # 详情+金额都变 → 封顶 REVIEW
    plan = align_identities([old], [new1, new2], {_rid("s:fingerprint:O")})
    assert len(plan.migrations) == 1
    assert plan.migrations[0].new_key == "s:fingerprint:N1"  # 取最佳(无歧义), new2 远低不竞争


# ---- 边界: 无用户数据 / 有单号 / 空集 -----------------------------------------
def test_no_user_data_not_migrated():
    old = _flow("s:fingerprint:O")
    new = _flow("s:fingerprint:N", amount=9999)
    plan = align_identities([old], [new], set())  # 旧流程无任何用户手改 → 不必迁(省事+缩误配面)
    assert plan.migrations == [] and plan.reviews == []


def test_request_keyed_not_considered():
    old = _flow("s:request:REQ-1")  # 有单号 → 身份稳定 → 不参与迁移
    new = _flow("s:fingerprint:N", amount=9999)
    plan = align_identities([old], [new], {_rid("s:request:REQ-1")})
    assert plan.migrations == [] and plan.reviews == []


def test_empty_inputs():
    assert align_identities([], [], set()).migrations == []
    assert (
        align_identities([_flow("s:fingerprint:O")], [], {_rid("s:fingerprint:O")}).migrations == []
    )


# ---- 审计 #12 张冠李戴根治: 空字段不计分 / 歧义降复核 / 空收款方封顶 -------------
def test_empty_fields_do_not_score_so_no_auto():
    """仅收款方+金额相同、其余元数据皆空 → 远不到自动阈值(空字段不计分), 绝不把 A 手改搬 B。"""
    old = _flow("s:fingerprint:O", payer="", project="", reason="", details="", amount=1000)
    new = _flow("s:fingerprint:N", payer="", project="", reason="", details="", amount=1000)
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    # payee(0.40)+amount_exact(0.10)=0.50 < REVIEW → 既不自动也不复核 → 退化孤儿(人工可救)。
    assert plan.migrations == [] and plan.reviews == []
    assert similarity(old, new) == 0.50


def test_one_shared_nonempty_field_still_below_auto():
    """收款方+金额+一个非空字段相同, 其余皆空 → 只到 0.70 < HIGH → 不自动(仅复核或孤儿)。"""
    old = _flow("s:fingerprint:O", payer="P", project="", reason="", details="", amount=1000)
    new = _flow("s:fingerprint:N", payer="P", project="", reason="", details="", amount=1000)
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert plan.migrations == []  # 0.40+0.10+0.15=0.65 < HIGH
    assert similarity(old, new) == 0.65


def test_ambiguous_candidates_downgrade_to_review():
    """同一旧流程有两个旗鼓相当的新候选(分差 < 边界)→ 不盲选一个自动迁移, 降复核交人工辨别。"""
    old = _flow("s:fingerprint:O", details="dA", amount=1000)
    # 两个新流程都与旧高度相似(收付款/项目/原因/金额全同非空)、仅详情不同 → 同分 0.95。
    new1 = _flow("s:fingerprint:N1", details="dX", amount=1000)
    new2 = _flow("s:fingerprint:N2", details="dY", amount=1000)
    plan = align_identities([old], [new1, new2], {_rid("s:fingerprint:O")})
    assert plan.migrations == [], "两个近似候选 → 绝不自动选一个(防张冠李戴)"
    assert len(plan.reviews) >= 1  # 头名转复核


# ---- similarity 直接边界 ------------------------------------------------------
def test_similarity_identical_is_one():
    f = _flow("k1")
    assert similarity(f, _flow("k2")) == 1.0  # 内容全同(键不影响 similarity)


def test_similarity_different_payee_capped_at_review():
    a = _flow("k1", payee="X")
    b = _flow("k2", payee="Y")  # 仅收款方不同, 其余全同 → 本应很高, 但被封顶 REVIEW
    assert similarity(a, b) <= REVIEW


def test_similarity_empty_payee_capped_at_review():
    """两侧收款方皆空 → 封顶复核(收款方是最强信号, 缺失不自动)。"""
    a = _flow("k1", payee="")
    b = _flow("k2", payee="")  # 其余全同非空, 但收款方两空 → 不计分 + 封顶 REVIEW
    assert similarity(a, b) <= REVIEW
