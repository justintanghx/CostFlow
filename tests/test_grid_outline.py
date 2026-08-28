"""大改造III B1b-i: 主网格 GridModel 按各行 cost_code_level 计算 Excel 式折叠分组。

这一步只加"数据层"折叠计算(inert): 视图未设层级时分组为空、不折叠, 纵向表头退化为纯行号,
对既有视图零影响。视觉接线(OutlineHeader + 行隐藏)在 B1b-ii。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import GridModel, GridRow

_app = QApplication.instance() or QApplication([])


def _row(rid: str, level: int) -> GridRow:
    return GridRow(row_id=rid, record_id=0, level=0, cost_code_level=level)


class GridOutlineModelTest(unittest.TestCase):
    def test_groups_from_levels(self):
        m = GridModel()
        # 层级: L1 / L2 / L3 / L1 → L1(行0) 收 1..2, L2(行1) 收 2..2。
        m.set_rows([_row("a", 1), _row("b", 2), _row("c", 3), _row("d", 1)])
        self.assertEqual(m.outline_groups(), {0: (1, 2), 1: (2, 2)})
        self.assertEqual(m._levels, [1, 2, 3, 1])

    def test_toggle_only_switch_rows(self):
        m = GridModel()
        m.set_rows([_row("a", 1), _row("b", 2)])
        self.assertEqual(m.outline_groups(), {0: (1, 1)})
        self.assertTrue(m.toggle_group(0))  # 折叠
        self.assertIn(0, m._collapsed)
        self.assertFalse(m.toggle_group(0))  # 再切 → 展开
        self.assertNotIn(0, m._collapsed)
        self.assertFalse(m.toggle_group(1))  # 非开关行不动

    def test_no_levels_means_no_folding(self):
        m = GridModel()
        m.set_rows([_row("a", 0), _row("b", 0)])
        self.assertEqual(m.outline_groups(), {})
        # 同一行集刷新时保留本地折叠状态，避免用户刚折叠就自动展开。
        m.set_rows([_row("a", 1), _row("b", 2)])
        m.toggle_group(0)
        self.assertIn(0, m._collapsed)
        m.set_rows([_row("a", 1), _row("b", 2)])
        self.assertEqual(m._collapsed, {0})
        # 行身份真正变化时才清理不再有效的折叠状态。
        m.set_rows([_row("c", 1), _row("d", 2)])
        self.assertEqual(m._collapsed, set())


if __name__ == "__main__":
    unittest.main()
