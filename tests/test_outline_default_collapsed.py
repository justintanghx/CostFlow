"""科目视角重做 Step B 地基: 折叠开关行可「默认收起」(GridRow.default_collapsed)。

供预算明细子节等默认收起、可展开。不标该旗的行集合 → 与旧行为一致(全展开, 零回归)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import GridModel, GridRow

_app = QApplication.instance() or QApplication([])


def _rows(bg_default_collapsed):
    # 叶子小计(3) → 流程(4) + 预算明细子开关(4, 可标默认收起) → 预算明细(5,5)。
    return [
        GridRow(row_id="hdr", record_id=-1, level=0, cost_code_level=3),
        GridRow(row_id="flow", record_id=-1, level=0, cost_code_level=4),
        GridRow(
            row_id="bgtoggle",
            record_id=-1,
            level=0,
            cost_code_level=4,
            default_collapsed=bg_default_collapsed,
        ),
        GridRow(row_id="bg1", record_id=-1, level=0, cost_code_level=5),
        GridRow(row_id="bg2", record_id=-1, level=0, cost_code_level=5),
    ]


class DefaultCollapsedTest(unittest.TestCase):
    def test_flagged_toggle_starts_collapsed(self):
        m = GridModel()
        m.set_rows(_rows(bg_default_collapsed=True))
        groups = m.outline_groups()
        self.assertIn(0, groups)  # 叶子小计是开关
        self.assertIn(2, groups)  # 预算明细子节是开关
        # 只有标了 default_collapsed 的 idx2 默认收起; 叶子(idx0)默认展开。
        self.assertEqual(m._collapsed, {2})

    def test_unflagged_all_expanded(self):
        m = GridModel()
        m.set_rows(_rows(bg_default_collapsed=False))
        self.assertEqual(m._collapsed, set())  # 零回归: 不标即全展开

    def test_no_levels_no_collapse(self):
        # 无任何层级行(其它视角) → 空分组、空折叠, 完全不受影响。
        m = GridModel()
        m.set_rows(
            [GridRow(row_id="x", record_id=-1, level=0), GridRow(row_id="y", record_id=-1, level=0)]
        )
        self.assertEqual(m.outline_groups(), {})
        self.assertEqual(m._collapsed, set())


if __name__ == "__main__":
    unittest.main()
