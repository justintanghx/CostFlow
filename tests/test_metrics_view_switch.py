"""大改造III C2g: 指标分析接入视角切换 —— 切到指标视角时栈页显示三子标签复合控件且不崩。"""


def test_switch_to_metrics_view_shows_widget(loaded_window):
    from costflow.services.i18n import t
    from costflow.views.grid_columns import ViewMode

    win = loaded_window
    assert win._v2_metrics_widget is not None  # 栈页已建
    win._v2_on_view_mode_changed(ViewMode.METRICS)
    # 中央栈切到指标复合控件
    assert win._v2_center_stack.currentWidget() is win._v2_metrics_widget
    # 固定三标签(有数据=矩阵/竖表; 无数据=占位), 不崩
    assert win._v2_metrics_widget.tab_labels() == [
        t("wd.metrics.tab_building"),
        t("wd.metrics.tab_benchmark"),
        t("wd.metrics.tab_contract"),
    ]
    # 切回流程视角应正常切回单 Grid
    win._v2_on_view_mode_changed(ViewMode.FLOW)
    assert win._v2_center_stack.currentWidget() is win._v2_dyn_grid


def test_metrics_remark_edit_persists_to_contract_ledger(loaded_window):
    """合同单方备注编辑经 set_remark 定点写合同头, 不碰其它字段(双向同步根基)。"""
    from costflow.db import ContractLedgerDAO

    win = loaded_window
    db = win._costflow_db
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local",
        contract_name="测试合同",
        vendor_name="测试供应商",
        contract_amount=123456.0,
        remark="旧备注",
    )
    # 模拟指标·合同单方备注编辑信号
    win._v2_on_metrics_edited("contract", {"contract_id": cid}, "mc_remark", "新备注")
    row = next(c for c in dao.list_contracts("local") if str(c["id"]) == cid)
    assert str(row["remark"]) == "新备注"
    # 关键: 其它字段未被清空
    assert str(row["contract_name"]) == "测试合同"
    assert str(row["vendor_name"]) == "测试供应商"
    assert float(row["contract_amount"]) == 123456.0
