"""P3 界面交互(owner 2026-06-18 反馈批)的逻辑锁:

* #13 第一侧栏悬停自动展开——收起态悬停展开、离开收起; 用户点切换按钮「钉住」展开不被悬停离开误收。
* #20 下拉筛选框「一键清空」——CheckableComboBox 已选时显示 ✕ 清空按钮, 一点清掉全部勾选。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPointF
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


def _dispose(widget) -> None:
    """Drain deferred Qt deletion before the next widget test starts."""
    widget.close()
    widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _app.processEvents()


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
        _dispose(sb)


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
        _dispose(sb)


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
        _dispose(c)


def test_checkable_combo_clear_hidden_when_nothing_checked():
    from costflow.views.app_widgets import CheckableComboBox

    c = CheckableComboBox(placeholder="选")
    try:
        c.add_check_item("A", "a", checked=False)
        assert not c._clear_action.isVisible()  # 无勾选 → 不显示清空
    finally:
        _dispose(c)


# ── #16b 冻结按钮 view-aware: 指标分析路由到自带冻结; 付款/预算/报告禁用; 主 grid 视图照旧 ──
def test_freeze_button_routing_by_view(main_window):
    from costflow.views.grid_columns import ViewMode

    win = main_window
    # 主 grid 视图(流程/科目/供应商)→ 冻结作用于主 grid。
    win._v2_view_mode = ViewMode.FLOW
    assert win._v2_freeze_target() == "grid"
    win._v2_update_freeze_status(0)
    assert win._v2_freeze_btn.isEnabled()

    # 指标分析 → 路由到指标分析自带冻结(按钮可用), 且绝不动主 grid。
    win._v2_view_mode = ViewMode.METRICS
    assert win._v2_freeze_target() == "metrics"
    win._v2_update_freeze_status(0)
    assert win._v2_freeze_btn.isEnabled()
    before = win._v2_dyn_grid.frozen_count()
    win._v2_toggle_freeze()  # 走指标分析冻结, 不碰主 grid
    assert win._v2_dyn_grid.frozen_count() == before

    # 付款/项目预算/成本报告 → 无冻结概念 → 按钮禁用(止血: 不操作隐藏的主 grid)。
    for vm in (ViewMode.PAYMENT, ViewMode.PROJECT_BUDGET, ViewMode.COST_REPORT):
        win._v2_view_mode = vm
        assert win._v2_freeze_target() is None, vm
        win._v2_update_freeze_status(0)
        assert not win._v2_freeze_btn.isEnabled(), vm


# ── #16a 指标分析「筛选范围」按钮(默认全部, 可缩) ────────────────────────
def test_metrics_scope_button_visibility_and_text(main_window, request):
    from costflow.services.i18n import current_language, set_language
    from costflow.views.grid_columns import ViewMode

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    win = main_window
    assert win._v2_metrics_scope_pids is None  # 默认全部
    # 非指标视图 → 按钮隐藏。
    win._v2_view_mode = ViewMode.FLOW
    win._v2_update_metrics_scope_button()
    assert win._v2_metrics_scope_btn.isHidden()
    # 指标视图 → 显示, 文案「全部」。
    win._v2_view_mode = ViewMode.METRICS
    win._v2_update_metrics_scope_button()
    assert not win._v2_metrics_scope_btn.isHidden()
    assert "全部" in win._v2_metrics_scope_btn.text()
    # 设范围 → 文案反映项目数。
    win._v2_metrics_scope_pids = {"P1", "P2"}
    win._v2_update_metrics_scope_button()
    assert "2 个项目" in win._v2_metrics_scope_btn.text()
    # 清除 → 回全部(且不崩, 即便无数据 _v2_load_metrics_view 早返回)。
    win._v2_clear_metrics_scope()
    assert win._v2_metrics_scope_pids is None
    assert "全部" in win._v2_metrics_scope_btn.text()
