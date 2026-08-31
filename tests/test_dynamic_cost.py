"""「是否计入动态」规则(owner 2026-06-07)。

默认: 类型∈{Speed Lark, Ramp, Payment - Project Expense (Hard Cost)} 且
状态∈{Approved, Under Review, Ramp} → 是; 否则空。用户覆盖优先; 状态变默认自动跟随。
"""

from __future__ import annotations

from costflow.dynamic_cost import (
    default_in_dynamic,
    display_flag,
    effective_in_dynamic,
    is_hard_excluded,
    parse_in_dynamic_override,
)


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
    # 用户覆盖优先(但**非被打回/撤回**的流程; 那两种状态见 test_d5_*)。
    # D5(2026-06-26 owner 拍板·财务正确): 被打回(Rejected)/撤回(Recalled)硬排除, 用户"是"覆盖也不计入。
    # (此前此处断言 Recalled+"是" → True, 是 D5 之前的旧口径, 已改。)
    assert effective_in_dynamic("Speed Request1", "Recalled", "是") is False  # D5: 撤回硬排除
    assert (
        effective_in_dynamic("Speed Request1", "Approved", "否") is False
    )  # 非硬排除, 覆盖"否"生效
    # 默认不计入(类型不在动态集)+ 覆盖"是" → 计入(覆盖对**非硬排除**仍生效)。
    assert effective_in_dynamic("Payment - Entity Expense", "Approved", "是") is True
    # 空覆盖 = 按默认实时算(状态变自动跟随)。
    assert effective_in_dynamic("Speed Request1", "Approved", "") is True
    assert effective_in_dynamic("Speed Request1", "Approved", None) is True
    # 例子: 昨天 Under Review(是), 今天数据源更新成 Recalled → 默认自动变空。
    assert effective_in_dynamic("Speed Request1", "Under Review") is True
    assert effective_in_dynamic("Speed Request1", "Recalled") is False


def test_api_and_legacy_override_values_share_one_boolean_contract():
    for value in (True, "true", "TRUE", "yes", "YES", "1", "是"):
        assert parse_in_dynamic_override(value) is True
        assert effective_in_dynamic("Payment - Entity Expense", "Approved", value) is True
    for value in (False, "false", "FALSE", "no", "NO", "0", "否"):
        assert parse_in_dynamic_override(value) is False
        assert effective_in_dynamic("Speed Request1", "Approved", value) is False
    assert parse_in_dynamic_override("") is None
    assert parse_in_dynamic_override("unknown") is None


def test_d5_rejected_recalled_hard_exclude_even_with_yes_override():
    """D5(财务正确): 被打回(Rejected)/撤回(Recalled)→ 硬排除动态成本, 即便用户手动覆盖"是"也不计入。"""
    assert is_hard_excluded("Speed Request1", "Rejected") is True
    assert is_hard_excluded("Speed Request1", "Recalled") is True
    assert is_hard_excluded("Speed Request1", "Approved") is False
    assert is_hard_excluded("Speed Request1", "Under Review") is False
    # 覆盖"是"也压不过硬排除。
    assert effective_in_dynamic("Speed Request1", "Rejected", "是") is False
    assert effective_in_dynamic("Speed Request1", "Recalled", "是") is False
    assert effective_in_dynamic("Payment - Project Expense (Hard Cost)", "Rejected", "是") is False
    # 非硬排除状态不受影响(回归)。
    assert effective_in_dynamic("Speed Request1", "Approved", "是") is True


def test_d5_hard_exclude_cannot_be_weakened_by_a_runtime_flag(monkeypatch):
    """The released server and desktop must share one immutable financial rule."""
    import costflow.dynamic_cost as dynamic_cost

    monkeypatch.setattr(dynamic_cost, "REJECTED_HARD_EXCLUDE", False)
    assert dynamic_cost.is_hard_excluded("Speed Request1", "Rejected") is True
    assert dynamic_cost.effective_in_dynamic("Speed Request1", "Recalled", "是") is False


def test_display_flag():
    # owner 2026-06-24: 计入显「是」, 不计入显「否」, 永不留空(两视角口径统一)。
    assert display_flag(True) == "是"
    assert display_flag(False) == "否"


def test_display_flag_uses_current_ui_language():
    from costflow.services.i18n import set_language

    try:
        set_language("en")
        assert display_flag(True) == "Yes"
        assert display_flag(False) == "No"
    finally:
        set_language("zh")


def test_cost_summary_gated_by_include_in_dynamic_and_user_override(tmp_path):
    """成本汇总只统计「是否计入动态=是」的叶子; 用户覆盖可把不计入的改成计入(owner 2026-06-07)。"""
    from costflow.db import CellStateDAO, Database, FlowTransactionDAO, SettingsDAO
    from costflow.schema import record_id_for_key
    from costflow.services import business_api_read_models as read_models
    from costflow.services.cache_coordinator import CacheCoordinator
    from costflow.services.project_views import CostSummaryPresenter

    db = Database(str(tmp_path / "cs_dyn.db"))
    try:
        SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
            "VALUES('local','P1','Proj One','1','1')"
        )
        db.execute(
            "INSERT INTO cloud_project_profile(org_id, project_id, show_in_cost_summary, created_at, updated_at) "
            "VALUES('local','P1','是','1','1')"
        )
        FlowTransactionDAO(db).replace_source(
            "speed_lark",
            [
                {  # A: Approved → 计入
                    "record_key": "A",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Proj One",
                    "recognized_project_state": "confirmed",
                    "amount": 100,
                },
                {  # B: Soft Cost(类型不在动态集)→ 默认不计入; 但**非硬排除**, 用户覆盖"是"可计入(测下方)。
                    # (此前用 Recalled, D5 起被硬排除、覆盖"是"也不计入 → 改用默认不计入的 Soft Cost 来演示覆盖。)
                    "record_key": "B",
                    "source_key": "speed_lark",
                    "source_row": 2,
                    "flow_type": "Payment - Project Expense (Soft Cost)",
                    "status": "Approved",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Proj One",
                    "recognized_project_state": "confirmed",
                    "amount": 200,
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


def test_cost_summary_buckets_each_leaf_by_its_own_recognition(tmp_path):
    """多项目流程: 成本汇总按「叶子自身」识别分桶(与流程视角同源), 不被 flow 级单一识别带偏。

    owner 2026-06-08 (S0010=0 根因): 流程的 flow 级识别只一个值, 多项目流程每条叶子各自识别不同项目;
    汇总必须用叶子级识别, 否则整条流程被分到一个桶 / 某项目=0。
    """
    from costflow.db import Database, FlowTransactionDAO
    from costflow.schema import record_id_for_key
    from costflow.services.project_views import CostSummaryPresenter

    db = Database(str(tmp_path / "leaf_recog.db"))
    try:
        for pid in ("P1", "P2"):
            db.execute(
                "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
                "VALUES('local', ?, ?, '1','1')",
                (pid, pid + " name"),
            )
            db.execute(
                "INSERT INTO cloud_project_profile(org_id, project_id, show_in_cost_summary, created_at, updated_at) "
                "VALUES('local', ?, '是', '1','1')",
                (pid,),
            )
        FlowTransactionDAO(db).replace_source(
            "speed_lark",
            [
                {  # flow 级识别故意只给 P1(单值), 验证不被它带偏
                    "record_key": "M",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "recognized_project_id": "P1",
                    "recognized_project_state": "confirmed",
                }
            ],
        )
        rid = record_id_for_key("M")
        cols = (
            "row_id, record_id, record_key, parent_row_id, level, sort_order, project_name, "
            "split_amount, recognized_project_id, recognized_project_name, recognized_project_state, updated_at"
        )
        db.execute(
            f"INSERT INTO split_rows({cols}) VALUES('M-L1',?,'M',NULL,1,0,'P1 name | P2 name',300,'','','',1)",
            (rid,),
        )
        db.execute(
            f"INSERT INTO split_rows({cols}) VALUES('M-L3-0',?,'M','M-L1',3,1,'P1 name',100,'P1','P1 name','confirmed',1)",
            (rid,),
        )
        db.execute(
            f"INSERT INTO split_rows({cols}) VALUES('M-L3-1',?,'M','M-L1',3,2,'P2 name',200,'P2','P2 name','confirmed',1)",
            (rid,),
        )
        by = {
            r.row_key: r.values["summary_incurred_cost"]
            for r in CostSummaryPresenter(db).build_view().confirmed_rows
        }
        assert by.get("P1") == 100.0  # 叶子级: P1 只拿它那条 100(非把整条 300 给 P1)
        assert by.get("P2") == 200.0  # 旧 flow 级会让 P2=0
    finally:
        db.close()
