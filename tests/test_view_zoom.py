"""B-3 视角内缩放(owner 2026-06-20): 独立 widget 视图(付款/指标/项目预算 QTableView, 成本报告
QTextBrowser)的 Ctrl+滚轮 Excel 式缩放助手。守护: Ctrl+滚轮放缩字号/行高/列宽; 无 Ctrl 不缩放;
钳位 [0.6,2.5]; 联动视图同步; 幂等。
"""

import unittest

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QStandardItem, QStandardItemModel, QWheelEvent
from PyQt6.QtWidgets import QApplication, QTableView, QTextBrowser

from costflow.views.shell.view_zoom import install_browser_zoom, install_table_zoom

_app = QApplication.instance() or QApplication([])


def _wheel(up=True, ctrl=True):
    return QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, 0),
        QPoint(0, 120 if up else -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def _table(rows=3, cols=2, w=100, rh=22):
    v = QTableView()
    m = QStandardItemModel(rows, cols)
    for r in range(rows):
        for c in range(cols):
            m.setItem(r, c, QStandardItem(f"r{r}c{c}"))
    v.setModel(m)
    v.verticalHeader().setDefaultSectionSize(rh)  # 真实视图安装前已设基准行高
    for c in range(cols):
        v.setColumnWidth(c, w)
    return v


class TableZoomTest(unittest.TestCase):
    def setUp(self):
        self.v = _table()
        install_table_zoom(self.v, base_row_height=22)

    def tearDown(self):
        self.v.deleteLater()
        _app.processEvents()

    def test_install_idempotent(self):
        f0 = self.v._zoom_filter
        install_table_zoom(self.v)  # 再装一次不应替换
        self.assertIs(self.v._zoom_filter, f0)

    def test_ctrl_wheel_zooms_in(self):
        rh0 = self.v.verticalHeader().defaultSectionSize()
        w0 = self.v.columnWidth(0)
        handled = self.v._zoom_filter.eventFilter(self.v.viewport(), _wheel(up=True))
        self.assertTrue(handled)
        self.assertGreater(self.v.verticalHeader().defaultSectionSize(), rh0)
        self.assertGreater(self.v.columnWidth(0), w0)

    def test_non_ctrl_wheel_ignored(self):
        rh0 = self.v.verticalHeader().defaultSectionSize()
        handled = self.v._zoom_filter.eventFilter(self.v.viewport(), _wheel(up=True, ctrl=False))
        self.assertFalse(handled)
        self.assertEqual(self.v.verticalHeader().defaultSectionSize(), rh0)

    def test_clamp_bounds(self):
        f = self.v._zoom_filter
        for _ in range(40):
            f._apply(1.1)
        self.assertLessEqual(f._zoom, 2.5)
        for _ in range(80):
            f._apply(1 / 1.1)
        self.assertGreaterEqual(f._zoom, 0.6)

    def test_linked_view_scales_together(self):
        main = _table(rh=20)
        frozen = _table(rh=20)
        install_table_zoom(main, base_row_height=20, linked=[frozen])
        main._zoom_filter.eventFilter(main.viewport(), _wheel(up=True))
        self.assertGreater(frozen.columnWidth(0), 100)  # 联动视图同步放大
        self.assertGreater(frozen.verticalHeader().defaultSectionSize(), 20)
        main.deleteLater()
        frozen.deleteLater()


class BrowserZoomTest(unittest.TestCase):
    def test_browser_ctrl_wheel_handled(self):
        b = QTextBrowser()
        b.setText("hello 报告")
        install_browser_zoom(b)
        handled = b._zoom_filter.eventFilter(b.viewport(), _wheel(up=True))
        self.assertTrue(handled)
        self.assertFalse(
            b._zoom_filter.eventFilter(b.viewport(), _wheel(up=True, ctrl=False))
        )  # 无 Ctrl 不处理
        b.deleteLater()


if __name__ == "__main__":
    unittest.main()
