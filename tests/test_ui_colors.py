"""颜色设计语言 — 单一来源 + 精简调色板 (owner 2026-06-06: 不要五颜六色)。

精简规则: 二三级行一种色 / 用户改任一格一种色 / 识别有误一种色 / 识别为空一种色;
另有一级行底色与金额复核红。
"""

import unittest

from costflow import ui_colors
from costflow.split_engine import (
    COLOR_L1,
    COLOR_L2,
    COLOR_L3,
    COLOR_NONE,
    COLOR_WARN,
)


class UiColorsTest(unittest.TestCase):
    def test_semantic_constants(self):
        self.assertEqual(ui_colors.LEVEL_L0, "#FFFFFF")
        self.assertEqual(ui_colors.LEVEL_L1, "#E3F2FD")
        # owner: 二级 + 三级 同一种色（淡绿，与蓝系视图明显区隔）。
        self.assertEqual(ui_colors.LEVEL_SUB, "#C8E6C9")
        self.assertEqual(ui_colors.LEVEL_L2, ui_colors.LEVEL_SUB)
        self.assertEqual(ui_colors.LEVEL_L3, ui_colors.LEVEL_SUB)
        self.assertEqual(ui_colors.WARN, "#FFCDD2")
        # 识别两态分开: 有误(黄) / 为空(灰)。
        self.assertEqual(ui_colors.RECOGNITION_UNMATCHED, "#FFF59D")
        self.assertEqual(ui_colors.RECOGNITION_EMPTY, "#E0E0E0")
        # 用户改任一格统一一种色; 旧别名都指向它。
        self.assertEqual(ui_colors.USER_MODIFIED, "#E1BEE7")
        self.assertEqual(ui_colors.USER_EDITED, ui_colors.USER_MODIFIED)
        self.assertEqual(ui_colors.USER_SUPPLEMENT, ui_colors.USER_MODIFIED)
        self.assertEqual(ui_colors.RECOGNITION_PENDING, ui_colors.RECOGNITION_UNMATCHED)

    def test_split_engine_colors_sourced_from_ui_colors(self):
        self.assertEqual(COLOR_NONE, ui_colors.LEVEL_L0)
        self.assertEqual(COLOR_L1, ui_colors.LEVEL_L1)
        self.assertEqual(COLOR_L2, ui_colors.LEVEL_SUB)
        self.assertEqual(COLOR_L3, ui_colors.LEVEL_SUB)
        self.assertEqual(COLOR_WARN, ui_colors.WARN)

    def test_palette_is_small_and_distinct(self):
        # 四类语义 + 一级行 + 复核红, 六种主色两两不同(不要五颜六色)。
        core = [
            ui_colors.LEVEL_L1,
            ui_colors.LEVEL_SUB,
            ui_colors.USER_MODIFIED,
            ui_colors.RECOGNITION_UNMATCHED,
            ui_colors.RECOGNITION_EMPTY,
            ui_colors.WARN,
        ]
        self.assertEqual(len(set(core)), len(core))

    def test_legend_covers_core_semantic_colors(self):
        hexes = {entry.hex for entry in ui_colors.LEGEND}
        for color in (
            ui_colors.RECOGNITION_UNMATCHED,
            ui_colors.RECOGNITION_EMPTY,
            ui_colors.USER_MODIFIED,
            ui_colors.WARN,
            ui_colors.LEVEL_L1,
            ui_colors.LEVEL_SUB,
        ):
            self.assertIn(color, hexes)
        for entry in ui_colors.LEGEND:
            self.assertTrue(entry.name)
            self.assertTrue(entry.meaning)


if __name__ == "__main__":
    unittest.main()
