"""主数据编辑纯逻辑 (costflow.services.master_data_edit)。

原 master_data_dialog 弹窗已删(功能搬入项目信息/供应商视角内联编辑);
这里测仍复用的纯函数: 编号唯一 / **名称唯一(强阻)** / 子行派生 / save-diff / Excel 导入封装。
"""

from costflow.services.master_data_edit import (
    compute_master_save_plan,
    derive_parent_id,
    name_conflict,
    validate_rows,
)


def test_derive_parent_id():
    assert derive_parent_id("S0069-01") == "S0069-00"
    assert derive_parent_id("S0069-00") == ""
    assert derive_parent_id("924 Magnolia") == ""
    assert derive_parent_id("") == ""


def test_validate_rows_flags_empty_and_duplicate_ids():
    assert validate_rows([("S1", "a"), ("S2", "b")]) == []
    assert any("空" in p for p in validate_rows([("", "a")]))
    dup = validate_rows([("S1", "a"), ("S1", "b")])
    assert any("编号重复" in p for p in dup)


def test_validate_rows_blocks_duplicate_names():
    # owner: 名称是关联核心, 不允许完全同名 → 强阻。
    problems = validate_rows([("S1", "同一个名"), ("S2", "同一个名")])
    assert any("名称重复" in p for p in problems)
    # 不同名 OK。
    assert validate_rows([("S1", "甲"), ("S2", "乙")]) == []


def test_name_conflict_exact_match_only():
    existing = ["Acme Co", "Zeta LLC"]
    assert name_conflict("Acme Co", existing) is True
    assert name_conflict("  Acme Co  ", existing) is True  # strip 后精确匹配
    assert name_conflict("Acme", existing) is False  # 部分不算冲突
    assert name_conflict("", existing) is False  # 空名不算冲突
    # ignore 自己 → 改这一行时不和自己冲突。
    assert name_conflict("Acme Co", existing, ignore=["Acme Co"]) is False


def test_compute_master_save_plan_upserts_present_deletes_missing():
    plan = compute_master_save_plan(
        original_ids=["S1", "S2", "S3"],
        rows=[("S1", "new name"), ("S2", "b"), ("S4", "added")],
    )
    assert ("S1", "new name") in plan.upserts
    assert ("S4", "added") in plan.upserts
    assert set(plan.deletes) == {"S3"}  # S3 removed → soft-delete
