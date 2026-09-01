"""大改造III C1e: 付款视角接入视角切换 —— 切到付款视角时栈页显示复合控件且不崩。"""


def test_switch_to_payment_view_shows_widget(loaded_window):
    from costflow.views.grid_columns import ViewMode

    win = loaded_window
    assert win._v2_payment_widget is not None  # 栈页已建
    win._v2_on_view_mode_changed(ViewMode.PAYMENT)
    # 中央栈切到付款复合控件
    assert win._v2_center_stack.currentWidget() is win._v2_payment_widget
    # 至少有一个标签(有数据=汇总+项目; 无数据=付款占位), 不崩
    assert win._v2_payment_widget.tab_labels()
    # 切回流程视角应正常切回单 Grid
    win._v2_on_view_mode_changed(ViewMode.FLOW)
    assert win._v2_center_stack.currentWidget() is win._v2_dyn_grid


def test_payment_view_preserves_verified_empty_scope(loaded_window, monkeypatch):
    from costflow.services import payment_timeline

    win = loaded_window
    captured = {}

    def _aggregate(*args, **kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(payment_timeline, "aggregate_monthly_payments", _aggregate)
    win._nav_scope = object()
    win._nav_resolve_project_ids = lambda scope: set()
    win._v2_off_process_rows = lambda: [
        {
            "project_id": "P1",
            "cost_code": "01-10-0000",
            "amount": 10,
            "pay_date": "20260901",
            "include_in_dynamic": "是",
        }
    ]

    win._v2_load_payment_view(records=[])

    assert captured["project_ids"] == set()
    assert captured["record_keys"] == set()
    assert captured["off_process_rows"] == []
