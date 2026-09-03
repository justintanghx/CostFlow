"""大改造III(owner 2026-06-13): 把左上角行列 outline 推广到 费用类别 / 科目释义 等主表格视图。

- 列级别按视图(COLUMN_LEVELS_BY_MODE); column_level_keys(mode, n)。
- 费用类别: 表头行 cost_code_level=1 / 明细 =2 → 行 outline 折成「只看类别」。
- 角落控件按视图显轴: 有行层级显「行」, 启用列级别显「列」; 流程等无则不显。
- 各视图级别互相独立(按视图记忆 + apply_state 恢复)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import (
    G_FEE_DYNAMIC,
    ViewMode,
    column_level_keys,
    view_has_column_levels,
    visible_groups,
)

_app = QApplication.instance() or QApplication([])


def _fee_rows():
    return [
        GridRow(
            "fee-人工费", -1, 0, is_group=True, cells={"fee_category": "人工费"}, cost_code_level=1
        ),
        GridRow(
            "fee-人工费-06-11-0010",
            -1,
            0,
            cells={"fee_category": "人工费", "fee_cc_code": "06-11-0010 Framing Labor"},
            cost_code_level=2,
        ),
        GridRow(
            "fee-材料费", -1, 0, is_group=True, cells={"fee_category": "材料费"}, cost_code_level=1
        ),
        GridRow(
            "fee-材料费-06-11-0020",
            -1,
            0,
            cells={"fee_category": "材料费", "fee_cc_code": "06-11-0020 Framing Material"},
            cost_code_level=2,
        ),
    ]


def _cc_rows():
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
            cells={"cc_code": "06-11-0010 Z"},
            cost_code_level=3,
        ),
    ]


def _vis_keys(g):
    cols = g._model.columns()
    return [cols[i].key for i in range(len(cols)) if not g.isColumnHidden(i)]


class ColumnLevelsPerViewTest(unittest.TestCase):
    def test_which_views_enabled(self):
        self.assertTrue(view_has_column_levels(ViewMode.COST_CODE))
        self.assertTrue(view_has_column_levels(ViewMode.FEE_CATEGORY))
        self.assertTrue(view_has_column_levels(ViewMode.COST_CODE_DICT))
        self.assertFalse(view_has_column_levels(ViewMode.FLOW))  # owner: 流程不做
        self.assertFalse(view_has_column_levels(ViewMode.SUPPLIER))

    def test_fee_level_sets(self):
        l1 = column_level_keys(ViewMode.FEE_CATEGORY, 1)
        self.assertIn("fee_category", l1)
        self.assertIn("fee_cc_code", l1)
        self.assertIn("fee_incurred_dynamic_cost", l1)
        self.assertNotIn("fee_dynamic_cost", l1)
        self.assertNotIn("fee_unincurred_dynamic_cost", l1)
        self.assertNotIn("fee_notes", l1)  # L1 不含口径说明
        self.assertIsNone(column_level_keys(ViewMode.FEE_CATEGORY, 4))  # 全部列
        for level in (1, 2, 3):
            keys = column_level_keys(ViewMode.FEE_CATEGORY, level)
            self.assertIn("fee_incurred_dynamic_cost", keys)
            self.assertNotIn("fee_dynamic_cost", keys)
            self.assertNotIn("fee_unincurred_dynamic_cost", keys)
            self.assertNotIn("fee_budget_overrun", keys)
            self.assertNotIn("fee_budget_surplus", keys)

    def test_fee_dynamic_group_collapses_to_incurred(self):
        group = next(
            item
            for item in visible_groups(ViewMode.FEE_CATEGORY)
            if item.group_id == G_FEE_DYNAMIC
        )
        self.assertEqual(group.collapse_total_key, "fee_incurred_dynamic_cost")

    def test_dict_level_sets_and_mandatory(self):
        l1 = column_level_keys(ViewMode.COST_CODE_DICT, 1)
        self.assertIn("ccd_code", l1)  # 身份列恒含
        self.assertIn("ccd_desc_zh", l1)
        self.assertNotIn("ccd_scope_en", l1)


class FeeCategoryCornerTest(unittest.TestCase):
    def setUp(self):
        self.g = Grid()
        self.g.set_view_mode(ViewMode.FEE_CATEGORY)
        self.g.set_rows(_fee_rows())

    def test_corner_both_axes_active(self):
        self.assertTrue(self.g._corner_has_rows())  # 类别/明细 有层级
        self.assertTrue(self.g._corner_has_cols())  # 费用类别启用列级别

    def test_column_level_hides_cols(self):
        self.g.apply_column_level(1)
        keys = column_level_keys(ViewMode.FEE_CATEGORY, 1)
        cols = self.g._model.columns()
        for i, c in enumerate(cols):
            self.assertEqual(self.g.isColumnHidden(i), c.key not in keys, c.key)

    def test_row_fold_to_categories(self):
        self.g.collapse_to_level(1)  # 只看类别
        self.assertFalse(self.g.isRowHidden(0))  # 人工费 表头
        self.assertTrue(self.g.isRowHidden(1))  # 明细折叠
        self.assertFalse(self.g.isRowHidden(2))  # 材料费 表头


class FlowViewNoCornerTest(unittest.TestCase):
    def test_flow_view_corner_inactive(self):
        g = Grid()
        g.set_view_mode(ViewMode.FLOW)
        g.set_rows([GridRow("r1", 1, 1, cells={"flow_detail": "x"}, cost_code_level=0)])
        self.assertFalse(g._corner_active())  # owner: 流程不做 outline


class PerViewIndependentLevelsTest(unittest.TestCase):
    def test_levels_remembered_per_view(self):
        g = Grid()
        g.set_view_mode(ViewMode.COST_CODE)
        g.set_rows(_cc_rows())
        g._on_corner_col_level(2)  # 科目视角列2
        g.set_view_mode(ViewMode.FEE_CATEGORY)
        g.set_rows(_fee_rows())
        g._on_corner_col_level(1)  # 费用类别列1
        # 切回科目视角 → 恢复列2(互不干扰)。
        g.apply_state(rows=_cc_rows(), mode=ViewMode.COST_CODE)
        self.assertEqual(set(_vis_keys(g)), column_level_keys(ViewMode.COST_CODE, 2))


if __name__ == "__main__":
    unittest.main()
