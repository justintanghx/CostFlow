"""③ 统一颜色设计语言 — 单一颜色来源 + 图例。

这是纯重构守护：把散落在 split_engine / presenter / excel_header_menu / cost_code
的语义单元格色值集中到 costflow.ui_colors，且值不变。新增 EDITED(用户手动编辑) 色
本提交只定义、暂不应用（提交5 才上色），故无行为变化。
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
    def test_semantic_constants_keep_existing_hex(self):
        # 锁死现有语义色值，防止重构期间漂移。
        self.assertEqual(ui_colors.LEVEL_L0, "#FFFFFF")
        self.assertEqual(ui_colors.LEVEL_L1, "#E3F2FD")
        # ③ L2/L3 改为冷色蓝渐变(原浅黄/粉与识别黄太近)。
        self.assertEqual(ui_colors.LEVEL_L2, "#BBDEFB")
        self.assertEqual(ui_colors.LEVEL_L3, "#90CAF9")
        self.assertEqual(ui_colors.WARN, "#FFCDD2")
        self.assertEqual(ui_colors.RECOGNITION_PENDING, "#FFF59D")
        self.assertEqual(ui_colors.USER_SUPPLEMENT, "#E8F5E9")
        self.assertEqual(ui_colors.SUGGESTION, "#FFF8E1")
        self.assertEqual(ui_colors.UNCONFIRMED_BG, "#FCE8E6")
        self.assertEqual(ui_colors.UNCONFIRMED_FG, "#B3261E")
        self.assertEqual(ui_colors.OVERPAID_BG, "#F44336")
        self.assertEqual(ui_colors.OVERPAID_FG, "#FFFFFF")

    def test_split_engine_colors_sourced_from_ui_colors(self):
        # split_engine 的 COLOR_* 重构后仍等于集中值（向后兼容，值不变）。
        self.assertEqual(COLOR_NONE, ui_colors.LEVEL_L0)
        self.assertEqual(COLOR_L1, ui_colors.LEVEL_L1)
        self.assertEqual(COLOR_L2, ui_colors.LEVEL_L2)
        self.assertEqual(COLOR_L3, ui_colors.LEVEL_L3)
        self.assertEqual(COLOR_WARN, ui_colors.WARN)

    def test_user_edited_color_is_defined_and_distinct(self):
        # 提交5 才应用；这里只确认它已定义且区别于黄/绿/红等现有语义色。
        edited = ui_colors.USER_EDITED
        self.assertTrue(edited.startswith("#") and len(edited) == 7)
        self.assertNotIn(
            edited,
            {
                ui_colors.RECOGNITION_PENDING,
                ui_colors.USER_SUPPLEMENT,
                ui_colors.WARN,
                ui_colors.LEVEL_L1,
                ui_colors.LEVEL_L2,
                ui_colors.LEVEL_L3,
            },
        )

    def test_legend_covers_core_semantic_colors(self):
        hexes = {entry.hex for entry in ui_colors.LEGEND}
        for color in (
            ui_colors.RECOGNITION_PENDING,
            ui_colors.WARN,
            ui_colors.USER_SUPPLEMENT,
            ui_colors.USER_EDITED,
            ui_colors.LEVEL_L1,
            ui_colors.LEVEL_L2,
            ui_colors.LEVEL_L3,
        ):
            self.assertIn(color, hexes)
        # 每条图例都有名称和含义说明。
        for entry in ui_colors.LEGEND:
            self.assertTrue(entry.name)
            self.assertTrue(entry.meaning)


if __name__ == "__main__":
    unittest.main()
