"""同步硬化·稳定标识 (2026-06-18): 合同/工人/无流程成本 等表的**确定性内容标识**(MDM 稳定自然键)。

根因: 这些表原主键 = 导入时随机 uuid4 → 同一条记录在多台机各得不同 id → 同步按 id 比对互相当成
新行 → 跨机重复。改成「由记录内容算出的确定性 hex 标识」: 同一逻辑记录各机算出**同一个** id → 幂等
upsert/同步天然去重。本测固化契约: ①同内容→同 id; ②大小写/空白/金额格式规范化后等价输入→同 id;
③金额 None≠0; ④身份全空→"" (调用方退回 uuid); ⑤不同实体域绝不互撞; ⑥字段边界不串。
"""

from __future__ import annotations

from costflow.schema import (
    _norm_amount,
    contract_line_stable_id,
    contract_stable_id,
    off_process_stable_id,
    stable_hex_id,
    worker_stable_id,
)


def test_contract_id_deterministic_and_hex32():
    a = contract_stable_id("P1", "Framing", "Acme", 6200)
    b = contract_stable_id("P1", "Framing", "Acme", 6200)
    assert a == b
    assert len(a) == 32 and all(c in "0123456789abcdef" for c in a)


def test_contract_id_normalizes_case_space_and_amount():
    # 大小写 / 前后空白 / 千分位逗号 / 整数 vs 小数 → 同一 id(各机口径一致, 同步才收敛)。
    assert contract_stable_id("P1", "Framing", "Acme", 6200) == contract_stable_id(
        "p1", "  framing ", "ACME", "6,200.00"
    )


def test_amount_none_distinct_from_zero():
    assert contract_stable_id("P1", "F", "A", None) != contract_stable_id("P1", "F", "A", 0)
    assert _norm_amount(None) == "" and _norm_amount(0) == "0.00"
    assert _norm_amount("6,200") == "6200.00" and _norm_amount(6200.0) == "6200.00"


def test_amount_change_changes_id():
    # owner 口径: 金额不同 = 另一份合同 → 不同 id。
    assert contract_stable_id("P1", "F", "A", 100) != contract_stable_id("P1", "F", "A", 200)


def test_empty_identity_returns_blank_so_caller_falls_back_to_uuid():
    assert contract_stable_id("", "", "", None) == ""
    assert contract_line_stable_id("", "", None, "") == ""
    assert worker_stable_id("", "") == ""
    assert off_process_stable_id("", "", None, "", "") == ""


def test_domains_do_not_collide():
    # 同样内容片段在不同实体域算出不同 id(域前缀隔离)。
    assert worker_stable_id("X", "Y") != stable_hex_id("contract", "X", "Y")


def test_field_boundary_no_collision():
    # "ab"+"c" 不等于 "a"+"bc"(单元分隔符 \\x1f 防串)。
    assert contract_stable_id("ab", "c", "", None) != contract_stable_id("a", "bc", "", None)


def test_worker_id_matches_import_dedup_casefold():
    # 姓名+工种, 大小写不敏感 → 同一工人各机同 id。
    assert worker_stable_id("John Doe", "Framing") == worker_stable_id("john doe", "framing")


def test_off_process_id_deterministic():
    a = off_process_stable_id("S1", "01-00", 240, "20260601", "Acme")
    b = off_process_stable_id("S1", "01-00", "240.00", "20260601", "Acme")
    assert a == b and len(a) == 32


def test_off_process_id_distinguishes_cost_item_h4():
    """审计 H4 修: 同项目+码+额+付款日+(空)收款方但**费用项不同**的两笔 → 不同 id(不再互相覆盖少计)。"""
    permit = off_process_stable_id("S1", "03-32", 1500, "20260101", "", "City permit", "许可费")
    inspect = off_process_stable_id("S1", "03-32", 1500, "20260101", "", "3rd party", "检验费")
    assert permit != inspect, "同额无收款方的不同费用必须得不同 id"
    # 跨机确定性不变: 同内容(含 cost_item/cost_desc)→ 同 id, 32 位
    again = off_process_stable_id("S1", "03-32", 1500, "20260101", "", "City permit", "许可费")
    assert permit == again and len(permit) == 32
    # 旧 5 参调用仍可用(向后兼容) 且与带 cost_item 的不同
    assert off_process_stable_id("S1", "03-32", 1500, "20260101", "") != permit
