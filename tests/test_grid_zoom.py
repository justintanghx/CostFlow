"""视角内缩放(owner 2026-06-20): Ctrl+滚轮 / Ctrl±/Ctrl0 Excel 式放大缩小本视角。

守护(headless 可断言): 默认 1.0 = 原始(行高 22、delegate 不动字体); set_zoom 放缩 行高/列宽/表头高度/
delegate 倍率; 钳位 [0.6, 2.5]; reset 回原始; 只渲染期放缩, 不改列谱(GridColumn.width)。
"""

import unittest

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem

from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode

_app = QApplication.instance() or QApplication([])


def _rows():
    return [
        GridRow(
            "cc-06-00-0000",
            -1,
            0,
            is_group=True,
            cells={"cc_code": "06-00-0000 X"},
            cost_code_level=1,
        ),
        GridRow(
            "cc-06-11-0010",
            -1,
            0,
            is_group=True,
            cells={"cc_code": "06-11-0010 Y"},
            cost_code_level=3,
        ),
    ]


class GridZoomTest(unittest.TestCase):
    def setUp(self):
        self.g = Grid()
        self.g.set_view_mode(ViewMode.COST_CODE)
        self.g.set_rows(_rows())
        self.g.resize(600, 240)
        self.g.show()
        _app.processEvents()

    def tearDown(self):
        self.g.close()
        self.g.deleteLater()
        _app.processEvents()

    def test_default_zoom_one_row_height_22(self):
        self.assertEqual(self.g.zoom_level(), 1.0)
        self.assertEqual(self.g.verticalHeader().defaultSectionSize(), 22)
        self.assertEqual(self.g.itemDelegate()._zoom, 1.0)

    def test_default_initstyleoption_is_noop(self):
        # z=1.0 时 delegate.initStyleOption 不改字体 → 与原渲染逐像素一致。
        d = self.g.itemDelegate()
        opt = QStyleOptionViewItem()
        opt.font = QFont("Arial", 11)
        idx = self.g._model.index(0, self.g._visible_logical_columns()[0])
        d.initStyleOption(opt, idx)
        self.assertEqual(round(opt.font.pointSizeF()), 11)  # 未被放缩

    def test_zoom_scales_row_height_and_header(self):
        h0 = self.g._header.sizeHint().height()
        self.g.set_zoom(1.5)
        self.assertEqual(self.g.zoom_level(), 1.5)
        self.assertEqual(self.g.verticalHeader().defaultSectionSize(), round(22 * 1.5))
        self.assertEqual(self.g._header._zoom, 1.5)
        self.assertGreater(self.g._header.sizeHint().height(), h0)  # 表头随之变高

    def test_zoom_scales_column_width_render_only(self):
        i = self.g._visible_logical_columns()[0]
        base = self.g._model.columns()[i].width
        self.g.set_zoom(2.0)
        self.assertEqual(self.g.columnWidth(i), max(1, round(base * 2.0)))
        # 列谱未被改: reset 后恢复原宽。
        self.g.reset_zoom()
        self.assertEqual(self.g.columnWidth(i), base)
        self.assertEqual(self.g._model.columns()[i].width, base)

    def test_delegate_carries_zoom_and_scales_font(self):
        self.g.set_zoom(1.4)
        d = self.g.itemDelegate()
        self.assertEqual(d._zoom, 1.4)
        opt = QStyleOptionViewItem()
        opt.font = QFont("Arial", 10)
        idx = self.g._model.index(0, self.g._visible_logical_columns()[0])
        d.initStyleOption(opt, idx)
        self.assertAlmostEqual(opt.font.pointSizeF(), 14.0, places=3)  # 10 * 1.4

    def test_clamp_bounds(self):
        self.g.set_zoom(99)
        self.assertEqual(self.g.zoom_level(), 2.5)
        self.g.set_zoom(0.01)
        self.assertEqual(self.g.zoom_level(), 0.6)

    def test_reset_restores_default(self):
        self.g.set_zoom(2.0)
        self.g.reset_zoom()
        self.assertEqual(self.g.zoom_level(), 1.0)
        self.assertEqual(self.g.verticalHeader().defaultSectionSize(), 22)
        self.assertEqual(self.g._header._zoom, 1.0)


if __name__ == "__main__":
    unittest.main()
