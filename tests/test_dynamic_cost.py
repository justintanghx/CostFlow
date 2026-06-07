"""「是否计入动态」规则(owner 2026-06-07)。

默认: 类型∈{Speed Lark, Ramp, Payment - Project Expense (Hard Cost)} 且
状态∈{Approved, Under Review, Ramp} → 是; 否则空。用户覆盖优先; 状态变默认自动跟随。
"""

from __future__ import annotations

from costflow.dynamic_cost import default_in_dynamic, display_flag, effective_in_dynamic


def test_default_rule_type_and_status():
    # Speed Lark(原始 "Speed Request1")+ Approved → 是
    assert default_in_dynamic("Speed Request1", "Approved") is True
    # Ramp 流程状态默认 "Ramp" → 是
    assert default_in_dynamic("ramp", "") is True
    assert default_in_dynamic("Ramp", "Ramp") is True
    # Payment Hard Cost + Under Review → 是
    assert default_in_dynamic("Payment - Project Expense (Hard Cost)", "Under Review") is True


def test_default_rule_excludes():
    # 状态不在集合(Recalled/Rejected) → 空
    assert default_in_dynamic("Speed Request1", "Recalled") is False
    assert default_in_dynamic("Speed Request2", "Rejected") is False
    # 类型不在集合(Soft Cost / Entity Expense) → 空
    assert default_in_dynamic("Payment - Project Expense (Soft Cost)", "Approved") is False
    assert default_in_dynamic("Payment - Entity Expense", "Approved") is False


def test_user_override_wins_and_status_change_follows_default():
    # 用户覆盖优先。
    assert effective_in_dynamic("Speed Request1", "Recalled", "是") is True  # 强制计入
    assert effective_in_dynamic("Speed Request1", "Approved", "否") is False  # 强制不计入
    # 空覆盖 = 按默认实时算(状态变自动跟随)。
    assert effective_in_dynamic("Speed Request1", "Approved", "") is True
    assert effective_in_dynamic("Speed Request1", "Approved", None) is True
    # 例子: 昨天 Under Review(是), 今天数据源更新成 Recalled → 默认自动变空。
    assert effective_in_dynamic("Speed Request1", "Under Review") is True
    assert effective_in_dynamic("Speed Request1", "Recalled") is False


def test_display_flag():
    assert display_flag(True) == "是"
    assert display_flag(False) == ""


def test_cost_summary_gated_by_include_in_dynamic_and_user_override(tmp_path):
    """成本汇总只统计「是否计入动态=是」的叶子; 用户覆盖可把不计入的改成计入(owner 2026-06-07)。"""
    from costflow.db import CellStateDAO, Database, FlowTransactionDAO
    from costflow.schema import record_id_for_key
    from costflow.services.cache_coordinator import CacheCoordinator
    from costflow.services.project_views import CostSummaryPresenter

    db = Database(str(tmp_path / "cs_dyn.db"))
    try:
        db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
            "VALUES('local','P1','Proj One','1','1')"
        )
        FlowTransactionDAO(db).replace_source(
            "speed_lark",
            [
                {  # A: Approved → 计入
                    "record_key": "A", "source_key": "speed_lark", "source_row": 1,
                    "flow_type": "Speed Lark", "status": "Approved",
                    "recognized_project_id": "P1", "recognized_project_name": "Proj One",
                    "recognized_project_state": "confirmed", "amount": 100,
                },
                {  # B: Recalled → 默认不计入
                    "record_key": "B", "source_key": "speed_lark", "source_row": 2,
                    "flow_type": "Speed Lark", "status": "Recalled",
                    "recognized_project_id": "P1", "recognized_project_name": "Proj One",
                    "recognized_project_state": "confirmed", "amount": 200,
                },
            ],
        )
        for rk, amt in (("A", 100), ("B", 200)):
            db.execute(
                "INSERT INTO split_rows(row_id, record_id, record_key, parent_row_id, level, "
                "sort_order, project_name, split_amount, updated_at) VALUES(?,?,?,?,?,?,?,?,1)",
                (f"{rk}-L0", record_id_for_key(rk), rk, None, 0, 0, "P1", amt),
            )

        # 默认: 只有 A(Approved) 计入 → incurred=100。
        p1 = next(
            r for r in CostSummaryPresenter(db).build_view().confirmed_rows if r.row_key == "P1"
        )
        assert p1.values["summary_incurred_cost"] == 100.0

        # 用户把 B 覆盖为「是」→ 计入 → incurred=300。
        CellStateDAO(db).upsert(record_id_for_key("B"), "include_in_dynamic", "是", source="user")
        CacheCoordinator(db).invalidate("cost_summary")
        p1b = next(
            r for r in CostSummaryPresenter(db).build_view().confirmed_rows if r.row_key == "P1"
        )
        assert p1b.values["summary_incurred_cost"] == 300.0
    finally:
        db.close()
