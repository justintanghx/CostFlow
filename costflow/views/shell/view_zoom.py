"""视角内缩放(owner 2026-06-20, B-3): 给**独立 widget 视图**加 Ctrl+滚轮 Excel 式缩放。

主网格 ``Grid`` 自带缩放(grid.py); 本模块覆盖那些不是 Grid 的控件:
- 付款 / 指标 / 项目预算 = 普通 ``QTableView`` → :func:`install_table_zoom`(字号/行高/列宽同比)。
- 成本报告 = ``QTextBrowser``(HTML) → :func:`install_browser_zoom`(原生 zoomIn/zoomOut)。

都装在 ``view.viewport()`` 上(滚轮事件落 viewport), 幂等(重复装不叠加)。区间 [0.6, 2.5]。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QFont

_MIN, _MAX = 0.6, 2.5


def _ctrl_wheel_delta(e) -> int:
    """Ctrl+滚轮 → 返回竖向 delta(非 Ctrl 或无 delta 返回 0)。"""
    if e.type() == QEvent.Type.Wheel and (e.modifiers() & Qt.KeyboardModifier.ControlModifier):
        return e.angleDelta().y()
    return 0


class _TableZoomFilter(QObject):
    def __init__(self, view, base_row_height: int, linked=None):
        super().__init__(view)
        self._v = view
        # 联动视图(如项目预算的冻结表头行 _frozen_top): 与主表同步缩放, 避免列宽/行高错位。
        self._linked = [x for x in (linked or []) if x is not None]
        bp = view.font().pointSizeF()
        self._base_pt = bp if bp > 0 else 9.0
        self._base_rh = base_row_height
        self._zoom = 1.0

    def eventFilter(self, _obj, e):  # type: ignore[override]
        d = _ctrl_wheel_delta(e)
        if d != 0:
            self._apply(1.1 if d > 0 else 1 / 1.1)
            return True
        return False

    def _scale_view(self, v, z: float, ratio: float) -> None:
        f = QFont(v.font())
        f.setPointSizeF(max(1.0, self._base_pt * z))
        v.setFont(f)
        v.verticalHeader().setDefaultSectionSize(max(10, round(self._base_rh * z)))
        m = v.model()
        if m is not None:
            for c in range(m.columnCount()):
                v.setColumnWidth(c, max(1, round(v.columnWidth(c) * ratio)))
        v.viewport().update()

    def _apply(self, step: float) -> None:
        z = max(_MIN, min(_MAX, round(self._zoom * step, 3)))
        if abs(z - self._zoom) < 1e-6:
            return
        ratio = z / self._zoom
        self._zoom = z
        self._scale_view(self._v, z, ratio)
        for lv in self._linked:
            try:
                self._scale_view(lv, z, ratio)
            except RuntimeError:
                pass  # 联动视图已销毁


class _BrowserZoomFilter(QObject):
    def __init__(self, browser):
        super().__init__(browser)
        self._b = browser

    def eventFilter(self, _obj, e):  # type: ignore[override]
        d = _ctrl_wheel_delta(e)
        if d != 0:
            if d > 0:
                self._b.zoomIn(1)
            else:
                self._b.zoomOut(1)
            return True
        return False


def install_table_zoom(view, base_row_height: int = 22, linked=None) -> None:
    """给 ``QTableView`` 装 Ctrl+滚轮缩放(字号/行高/列宽同比)。``linked``=随之同步缩放的其它视图
    (如项目预算冻结表头)。幂等。"""
    if view is None or getattr(view, "_zoom_installed", False):
        return
    filt = _TableZoomFilter(view, base_row_height, linked=linked)
    view.viewport().installEventFilter(filt)
    view._zoom_filter = filt  # 持引用防 GC
    view._zoom_installed = True


def install_browser_zoom(browser) -> None:
    """给 ``QTextBrowser`` 装 Ctrl+滚轮缩放(原生 zoomIn/zoomOut)。幂等。"""
    if browser is None or getattr(browser, "_zoom_installed", False):
        return
    filt = _BrowserZoomFilter(browser)
    browser.viewport().installEventFilter(filt)
    browser._zoom_filter = filt
    browser._zoom_installed = True
