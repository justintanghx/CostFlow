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
