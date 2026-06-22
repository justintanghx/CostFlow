"""owner 2026-06-12 反馈「合并表头顶部行空白, 且其它视角都有此问题」的像素级回归守护。

根因(已用真实渲染 PNG 确认): 旧 ``paintSection`` 逐列绘制时, 合并跨度由最左列把类别名/项目名
画在跨列矩形里, 但右侧各列随后 ``fillRect`` 自己的格 → 把那条居中文字盖掉 → 宽跨度顶部 band 渲染
成空白。修法 = 改 ``paintEvent`` 单次整体绘制(每跨度只填一次底、写一次居中文字, 之后无覆盖)。

本测试渲染表头到图像, 断言宽跨度顶部 band 的中段确有文字像素(用 ASCII 项目名, 不依赖 CJK 字体,
CI 稳定)。修复前该区域全是背景色 → 像素数为 0 → 测试失败; 修复后文字存活 → 通过。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PyQt6.QtGui import QFont, QStandardItemModel
from PyQt6.QtWidgets import QApplication, QTableView

_app = QApplication.instance() or QApplication([])
try:
    _app.setFont(QFont("Microsoft YaHei", 9))
except Exception:  # noqa: BLE001
    pass


def _count_text_pixels(image, x0: int, x1: int, y0: int, y1: int) -> int:
    """统计区域内「深色」像素数(文字/笔画在浅底上是深色; 背景 #DCE7F7 与边框 #B0BEC5 都偏浅)。"""
    w = image.width()
    h = image.height()
    x0 = max(0, min(x0, w - 1))
    x1 = max(x0 + 1, min(x1, w))
    y0 = max(0, min(y0, h - 1))
    y1 = max(y0 + 1, min(y1, h))
    n = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            c = image.pixelColor(x, y)
            if c.red() + c.green() + c.blue() < 360:  # 深色 = 文字像素(浅底 band 上)
                n += 1
    return n


class MetricsMergedHeaderPaintTest(unittest.TestCase):
    """指标 建面单方 MetricsHeaderView: 项目名(跨 6 列)+ 建筑/生活面积(跨 3 列)band 不能空白。"""

    def _build_view(self):
        from costflow.services.indicator_views import area_unit_rates_for_project
        from costflow.views.metrics_view import build_building_matrix
        from costflow.views.metrics_widget import MetricsViewWidget

        amounts = {"06-11-0010": {"budget": 40142, "dynamic": 38000, "desc": "Framing"}}
        per_project = {
            "P1": area_unit_rates_for_project(
                amounts, {"building_area": 3200, "living_area": 2800}
            ),
            "P2": area_unit_rates_for_project(
                amounts, {"building_area": 1500, "living_area": 1300}
            ),
        }
        building = build_building_matrix(
            per_project,
            ["P1", "P2"],
            {"P1": "Madrone Project", "P2": "Irving Project"},  # ASCII → 不依赖 CJK 字体
            code_list=[("06-11-0010", 3)],
            areas_by_project={
                "P1": {"building_area": 3200, "living_area": 2800},
                "P2": {"building_area": 1500, "living_area": 1300},
            },
        )
        w = MetricsViewWidget()
        self.addCleanup(w.deleteLater)
        w.load(building, None, None)
        w.resize(1700, 320)
        view = w.table_view("building")
        view.resize(1700, 300)
        _app.processEvents()
        _app.processEvents()
        return w, view

    def test_project_name_band_has_text(self):
        from costflow.views.metrics_header import _ROW_H

        _w, view = self._build_view()
        hdr = view.horizontalHeader()
        img = hdr.grab().toImage()
        # 第一个项目组 = 列 2..7(2 固定列后), 顶部 band(level 0) y∈[3, _ROW_H-3]。
        x0 = hdr.sectionViewportPosition(2)
        x1 = x0 + sum(hdr.sectionSize(i) for i in range(2, 8))
        cx0, cx1 = x0 + 30, x1 - 30  # 避开左右边框, 取中段(居中文字所在)
        n = _count_text_pixels(img, cx0, cx1, 3, _ROW_H - 3)
        self.assertGreater(n, 0, "项目名 band 渲染为空白 —— 合并表头覆盖 bug 回归")

    def test_area_type_mid_band_has_text(self):
        from costflow.views.metrics_header import _ROW_H

        _w, view = self._build_view()
        hdr = view.horizontalHeader()
        img = hdr.grab().toImage()
        # 中间行(level 1, 建筑面积/生活面积) y∈[_ROW_H+3, 2*_ROW_H-3]; 第一个项目前 3 列 = 建筑面积。
        x0 = hdr.sectionViewportPosition(2)
        x1 = x0 + sum(hdr.sectionSize(i) for i in range(2, 5))
        cx0, cx1 = x0 + 20, x1 - 20
        n = _count_text_pixels(img, cx0, cx1, _ROW_H + 3, 2 * _ROW_H - 3)
        self.assertGreater(n, 0, "建筑面积 mid band 渲染为空白 —— 合并表头覆盖 bug 回归")


class GroupedMergedHeaderPaintTest(unittest.TestCase):
    """科目视角 GroupedHeader: 宽类别 band(预算等)的类别名不能空白。CJK 标签 → 用 tofu/笔画像素守护。"""

    def _build_header(self):
        from costflow.views.grid import GroupedHeader
        from costflow.views.grid_columns import ViewMode, visible_columns

        cols = visible_columns(ViewMode.COST_CODE)
        view = QTableView()
        self.addCleanup(view.deleteLater)
        view.setModel(QStandardItemModel(3, len(cols)))
        hdr = GroupedHeader(cols, parent=view)
        view.setHorizontalHeader(hdr)
        for i, c in enumerate(cols):
            view.setColumnWidth(i, int(getattr(c, "width", 110) or 110))
        view.resize(2600, 160)
        _app.processEvents()
        _app.processEvents()
        return view, hdr, cols

    def test_paints_without_crash_and_correct_height(self):
        _view, hdr, _cols = self._build_header()
        pm = hdr.grab()
        self.assertFalse(pm.isNull())
        # 两行表头 = HEADER_ROW_HEIGHT*2 + 4(sizeHint)。
        from costflow.views.grid import HEADER_ROW_HEIGHT

        self.assertGreaterEqual(hdr.height(), HEADER_ROW_HEIGHT * 2)

    def test_wide_category_band_label_drawn_across_span(self):
        # 捕获 _draw_label 调用: 宽类别(>1 列)的类别名必须画进一个跨多列的合并矩形(单次整体绘制特性)。
        _view, hdr, cols = self._build_header()
        calls = []
        orig = hdr._draw_label

        def _spy(painter, rect, text):
            calls.append((rect.width(), text))
            return orig(painter, rect, text)

        hdr._draw_label = _spy  # type: ignore[assignment]
        hdr.grab()
        single_col_w = max(int(getattr(c, "width", 110) or 110) for c in cols)
        wide = [w for (w, t) in calls if t and w > single_col_w + 40]
        self.assertTrue(wide, "没有任何类别名画进跨列合并矩形(合并 band 未生效)")


class FrozenHeaderBandOrderTest(unittest.TestCase):
    """★冻结列表头顺序错乱回归(owner 2026-06-22): 列级别隐藏列后, 冻结集逻辑列号有缺口,
    旧 _paint_frozen_region 用「逻辑号连续」判据合并 band → 把一个组(如 动态成本)劈成两条
    相邻同名 band。本测试驱动真实 Grid: 科目视角 + 列级别1 + 冻结 7 列 + 横滚, 断言冻结区每个
    分组 band 只出现一次(无重复相邻 band)。"""

    def _build_grid(self):
        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import ViewMode, visible_columns

        cols = visible_columns(ViewMode.COST_CODE)
        rows = [GridRow(row_id=f"row{r}", record_id=r, level=0) for r in range(3)]
        for gr in rows:
            for c in cols:
                gr.cells[c.key] = c.key[:5]
        g = Grid()
        self.addCleanup(g.deleteLater)
        g.apply_state(rows=rows, mode=ViewMode.COST_CODE)
        g.resize(900, 200)
        _app.processEvents()
        return g

    def _frozen_band_labels(self, g):
        """返回冻结区第一行 group-band 的标签序列(顺序即绘制顺序)。

        在 band 循环里 _draw_label(类别名) 紧跟一次 _draw_group_toggle_icon, 据此精确摘出
        「band 标签」(与第二行 leaf 列名区分, 不依赖字号/缩放)。"""
        hdr = g._header
        in_frozen = [False]
        last_label = [None]
        band_labels = []
        orig_region = hdr._paint_frozen_region
        orig_draw = hdr._draw_label
        orig_icon = hdr._draw_group_toggle_icon

        def region_spy(painter):
            in_frozen[0] = True
            try:
                return orig_region(painter)
            finally:
                in_frozen[0] = False

        def draw_spy(painter, rect, text):
            if in_frozen[0]:
                last_label[0] = text
            return orig_draw(painter, rect, text)

        def icon_spy(painter, rect, collapsed, fg):
            if in_frozen[0]:
                band_labels.append(last_label[0])
            return orig_icon(painter, rect, collapsed, fg)

        hdr._paint_frozen_region = region_spy
        hdr._draw_label = draw_spy
        hdr._draw_group_toggle_icon = icon_spy
        hdr.grab()
        return band_labels

    def test_column_level_then_freeze_no_duplicate_bands(self):
        g = self._build_grid()
        g.apply_column_level(1)  # 隐藏多列 → 冻结集逻辑号出现缺口
        _app.processEvents()
        g.set_frozen_count(7)  # 冻到 动态成本 的多列(其中含缺口: 12 列被隐藏)
        _app.processEvents()
        g.horizontalScrollBar().setValue(1200)
        _app.processEvents()

        labels = self._frozen_band_labels(g)
        self.assertTrue(labels, "冻结区未画出任何分组 band")
        # 关键断言: 没有两条相邻 band 同名(旧 bug = 动态成本 被劈成两条相邻同名 band)。
        for a, b in zip(labels, labels[1:], strict=False):
            self.assertNotEqual(a, b, f"冻结分组 band 重复相邻: {labels}")
        # 每个分组最多出现一次(冻结集升序、各组成块, 故无交错)。
        self.assertEqual(len(labels), len(set(labels)), f"冻结分组 band 有重复: {labels}")
        # 此场景应是 成本科目 / 预算 / 动态成本 三条。
        self.assertEqual(labels, ["成本科目", "预算", "动态成本"], labels)


if __name__ == "__main__":
    unittest.main()
