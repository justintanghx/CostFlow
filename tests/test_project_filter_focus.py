"""项目筛选框: 点输入框/列表自动放大候选区, 失焦缩回 (owner 2026-06-08)。"""

from __future__ import annotations


def test_candidate_area_expands_and_collapses(qapp):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QFocusEvent

    from costflow.views.project_filter import ProjectFilterWidget

    w = ProjectFilterWidget()
    default_h = w.list_widget.minimumHeight()
    assert default_h == w._list_default_h

    # 机制: 放大 / 缩回。
    w._expand_list()
    assert w.list_widget.minimumHeight() == w._list_expanded_h > default_h
    w._collapse_list()
    assert w.list_widget.minimumHeight() == default_h

    # 事件过滤: 搜索框 FocusIn → 放大。
    w.eventFilter(w.search, QFocusEvent(QEvent.Type.FocusIn))
    assert w.list_widget.minimumHeight() == w._list_expanded_h
