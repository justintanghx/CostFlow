"""P3 界面交互(owner 2026-06-18 反馈批)的逻辑锁:

* #13 第一侧栏悬停自动展开——收起态悬停展开、离开收起; 用户点切换按钮「钉住」展开不被悬停离开误收。
* #20 下拉筛选框「一键清空」——CheckableComboBox 已选时显示 ✕ 清空按钮, 一点清掉全部勾选。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPointF
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


def _enter_event() -> QEnterEvent:
    p = QPointF(1.0, 1.0)
    return QEnterEvent(p, p, p)


# ── #13 侧栏悬停展开 / 钉住 ────────────────────────────────────────────────
def test_sidebar_hover_expands_then_collapses_when_unpinned():
    from costflow.views.shell.primary_sidebar import PrimarySidebar

    sb = PrimarySidebar(collapsed=True)
    try:
        assert sb.is_collapsed()
        sb.enterEvent(_enter_event())  # 悬停进入
        assert not sb.is_collapsed()  # 自动展开
        assert sb._hover_expanded
        # 离开(防抖到点)→ 非钉住 + 鼠标已离开 → 收起。
        sb._hover_collapse_check()
        assert sb.is_collapsed()
        assert not sb._hover_expanded
    finally:
        sb.deleteLater()


def test_sidebar_pinned_open_not_collapsed_by_hover_leave():
    from costflow.views.shell.primary_sidebar import PrimarySidebar

    sb = PrimarySidebar(collapsed=True)
    try:
        sb.toggle()  # 用户显式点切换按钮展开 = 钉住
        assert not sb.is_collapsed()
        assert sb._pinned
        sb.enterEvent(_enter_event())  # 已展开+钉住 → 悬停无副作用
        sb.leaveEvent(QEvent(QEvent.Type.Leave))
        sb._hover_collapse_check()  # 钉住 → 绝不被悬停离开收起
        assert not sb.is_collapsed()
    finally:
        sb.deleteLater()


# ── #20 CheckableComboBox 一键清空 ────────────────────────────────────────
def test_checkable_combo_clear_shows_and_clears():
    from costflow.views.app_widgets import CheckableComboBox

    c = CheckableComboBox(placeholder="选")
    try:
        c.add_check_item("A", "a", checked=True)
        c.add_check_item("B", "b", checked=False)
        assert c.checked_data() == ["a"]
        assert c._clear_action.isVisible()  # 有勾选 → 显示 ✕ 清空
        c._on_clear_all()  # 一键清空
        assert c.checked_data() == []
        assert not c._clear_action.isVisible()  # 清空后 ✕ 隐藏
    finally:
        c.deleteLater()


def test_checkable_combo_clear_hidden_when_nothing_checked():
    from costflow.views.app_widgets import CheckableComboBox

    c = CheckableComboBox(placeholder="选")
    try:
        c.add_check_item("A", "a", checked=False)
        assert not c._clear_action.isVisible()  # 无勾选 → 不显示清空
    finally:
        c.deleteLater()
