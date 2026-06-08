"""项目筛选框: 点输入框/列表弹出浮层下拉, 失焦收起 (owner 2026-06-08)。

候选区改为独立顶层浮层窗(像 Excel 单元格筛选下拉), 高度按屏幕算, 不受 ribbon
高度限制 → 列表滚动条永远完整可用。这里验证浮层开/关、面板在 slot/浮层间搬移、
以及 listExpandChanged 信号。
"""

from __future__ import annotations


def test_candidate_popup_open_and_close(qapp):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QFocusEvent

    from costflow.views.project_filter import ProjectFilterWidget

    w = ProjectFilterWidget()
    w.show()  # 需要真实几何以计算浮层锚点
    assert w._popup_open is False
    # 初始: 候选面板嵌在 slot 里。
    assert w._candidate_panel.parent() is w._panel_slot

    events: list[bool] = []
    w.listExpandChanged.connect(events.append)

    # 打开: 发 True、置位、面板移进浮层、浮层非空。
    w._expand_list()
    assert w._popup_open is True
    assert events == [True]
    assert w._popup is not None
    assert w._candidate_panel.parent() is w._popup
    # 重复打开不再发信号(去抖)。
    w._expand_list()
    assert events == [True]

    # 关闭: 发 False、复位、面板移回 slot。
    w._collapse_list()
    assert w._popup_open is False
    assert events == [True, False]
    assert w._candidate_panel.parent() is w._panel_slot
    assert not w._popup.isVisible()
    w._collapse_list()
    assert events == [True, False]

    # 列表 minHeight 始终为小值(浮层负责放大, 不靠撑列表)。
    assert w.list_widget.minimumHeight() == w._list_default_h

    # 事件过滤: 搜索框 FocusIn → 打开浮层。
    w.eventFilter(w.search, QFocusEvent(QEvent.Type.FocusIn))
    assert w._popup_open is True
    assert events == [True, False, True]

    # 「确认筛选」是终点动作 → 收起浮层(别再挡着数据展示栏)。
    w.apply_filter()
    assert w._popup_open is False
    assert w._candidate_panel.parent() is w._panel_slot
