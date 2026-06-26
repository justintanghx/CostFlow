"""R1 流程身份匹配 align_identities 精度测试(重导取数正确性·缺口A)。

核心立场: **漏配可接受(退化成孤儿、人工可救), 错配不可接受(财务张冠李戴)**。故重点验证:
金额改/详情改的同一笔 → 自动迁移; 不同收款方/真新流程 → 绝不自动迁移; 中等把握 → 转复核; 双向唯一;
有单号流程不参与; 无用户数据不迁移。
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


# ---- 自动迁移: 同一笔只改了金额 / 详情 ----------------------------------------
def test_amount_change_migrates():
    old = _flow("speed:fingerprint:OLD", amount=1000)
    new = _flow("speed:fingerprint:NEW", amount=1500)  # 金额大改, 其余全同
    plan = align_identities([old], [new], {_rid("speed:fingerprint:OLD")})
    assert len(plan.migrations) == 1 and plan.reviews == []
    m = plan.migrations[0]
    assert m.old_key == "speed:fingerprint:OLD" and m.new_key == "speed:fingerprint:NEW"
    assert m.old_rid == _rid("speed:fingerprint:OLD") and m.new_rid == _rid("speed:fingerprint:NEW")
    assert m.score >= HIGH


def test_small_amount_correction_migrates():
    old = _flow("s:fingerprint:O", amount=1000)
    new = _flow("s:fingerprint:N", amount=1020)  # ±5% 内 → 金额也算相近 → 满分
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert len(plan.migrations) == 1 and plan.migrations[0].score >= HIGH


def test_details_change_migrates():
    old = _flow("s:fingerprint:O", details="原始详情")
    new = _flow("s:fingerprint:N", details="修正后的详情")
    plan = align_identities([old], [new], {_rid("s:fingerprint:O")})
    assert len(plan.migrations) == 1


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
    new1 = _flow("s:fingerprint:N1", details="alpha", amount=1020)  # 详情同+金额近 → 满分
    new2 = _flow("s:fingerprint:N2", details="beta", amount=5000)  # 详情+金额都变 → 0.85
    plan = align_identities([old], [new1, new2], {_rid("s:fingerprint:O")})
    assert len(plan.migrations) == 1
    assert plan.migrations[0].new_key == "s:fingerprint:N1"  # 取最佳, new2 无配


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


# ---- similarity 直接边界 ------------------------------------------------------
def test_similarity_identical_is_one():
    f = _flow("k1")
    assert similarity(f, _flow("k2")) == 1.0  # 内容全同(键不影响 similarity)


def test_similarity_different_payee_capped_at_review():
    a = _flow("k1", payee="X")
    b = _flow("k2", payee="Y")  # 仅收款方不同, 其余全同 → 本应很高, 但被封顶 REVIEW
    assert similarity(a, b) <= REVIEW
