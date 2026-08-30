"""UI 重构 Part1 · Phase6 —— 数据表 premium delegate(状态徽章 / 进度条)。

验证: ①纯函数 parse_ratio / badge_palette_for 口径 ②徽章/进度条列常量 ③主网格渲染
带徽章/进度条 + 「单元格级语义色」行不崩溃, 且语义色行让默认绘制接管(铁律: 紫=人工改优先)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views import grid_delegates as gd
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode

_app = QApplication.instance() or QApplication([])


class ParseRatioTest(unittest.TestCase):
    def test_percent(self):
        self.assertAlmostEqual(gd.parse_ratio("67.0%"), 0.67)
        self.assertAlmostEqual(gd.parse_ratio("100%"), 1.0)
        self.assertAlmostEqual(gd.parse_ratio("0%"), 0.0)

    def test_fraction(self):
        self.assertAlmostEqual(gd.parse_ratio("0.45"), 0.45)

    def test_clamp(self):
        self.assertEqual(gd.parse_ratio("180%"), 1.0)
        self.assertEqual(gd.parse_ratio("-5%"), 0.0)

    def test_invalid(self):
        self.assertIsNone(gd.parse_ratio(""))
        self.assertIsNone(gd.parse_ratio("—"))
        self.assertIsNone(gd.parse_ratio("N/A"))


class BadgePaletteTest(unittest.TestCase):
    def test_include_dynamic(self):
        self.assertEqual(gd.badge_palette_for("op_include_dynamic", "是"), gd._GREEN)
        self.assertEqual(gd.badge_palette_for("op_include_dynamic", "否"), gd._GRAY)

    def test_award_status(self):
        self.assertEqual(gd.badge_palette_for("led_award_status", "已签约"), gd._GREEN)
        self.assertEqual(gd.badge_palette_for("led_award_status", "招标中"), gd._BLUE)
        self.assertEqual(gd.badge_palette_for("led_award_status", "草拟"), gd._AMBER)
        self.assertEqual(gd.badge_palette_for("led_award_status", "作废"), gd._RED)
        self.assertEqual(gd.badge_palette_for("led_award_status", "Awarded"), gd._GREEN)
        self.assertEqual(
            gd.badge_palette_for("led_award_status", "Under review"), gd._BLUE
        )
        self.assertEqual(
            gd.badge_palette_for("led_award_status", "Not awarded"), gd._AMBER
        )
        self.assertEqual(gd.badge_palette_for("led_award_status", "其它状态"), gd._GRAY)

    def test_empty_or_unknown_col(self):
        self.assertIsNone(gd.badge_palette_for("led_award_status", ""))
        self.assertIsNone(gd.badge_palette_for("some_other_col", "是"))

    def test_keys_registered(self):
        self.assertIn("op_include_dynamic", gd.BADGE_KEYS)
        self.assertIn("led_award_status", gd.BADGE_KEYS)
        self.assertIn("summary_paid_dynamic_ratio", gd.PROGRESS_KEYS)


class GridRenderSmokeTest(unittest.TestCase):
    """渲染带徽章/进度条 + 紫色人工改单元格 的网格, 不崩溃即过(覆盖 paint 分支)。"""

    def _grab(self, mode, rows):
        g = Grid()
        g.apply_state(rows=rows, footer=None, mode=mode, hidden_keys=set())
        g.resize(900, 200)
        g.grab()  # 触发 delegate.paint(徽章/进度条/默认 三条路径)
        return g

    def test_badge_render(self):
        rows = []
        for i, st in enumerate(["已签约", "招标中", "草拟"]):
            r = GridRow(
                row_id=f"l{i}", record_id=-1, level=0, background="#FFFFFF", merge_group=f"c{i}"
            )
            r.cells.update({"led_seq": str(i + 1), "led_award_status": st})
            rows.append(r)
        # 紫色人工改单元格 → 该格让默认绘制接管(铁律)。
        rp = GridRow(row_id="lp", record_id=-1, level=0, background="#FFFFFF", merge_group="cp")
        rp.cells.update({"led_seq": "9", "led_award_status": "已签约"})
        rp.cell_backgrounds["led_award_status"] = "#E1BEE7"
        rows.append(rp)
        g = self._grab(ViewMode.CONTRACT_LEDGER, rows)
        self.assertEqual(g.grid_model().rowCount(), 4)

    def test_progress_render(self):
        rows = []
        for i, ratio in enumerate(["82.0%", "45.0%", "100.0%", ""]):
            r = GridRow(row_id=f"s{i}", record_id=-1, level=0, background="#FFFFFF")
            r.cells.update({"summary_project_name": f"P{i}", "summary_paid_dynamic_ratio": ratio})
            rows.append(r)
        g = self._grab(ViewMode.COST_SUMMARY, rows)
        self.assertEqual(g.grid_model().rowCount(), 4)


if __name__ == "__main__":
    unittest.main()
