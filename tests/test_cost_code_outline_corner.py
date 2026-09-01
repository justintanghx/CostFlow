"""大改造III Step4/5: 科目视角左上角 Excel 双向 outline 格子。

- 横排「行 ①②③④」= 纵向科目层级折叠(collapse_to_level)。
- 竖排「列 ①②③④」= 横向列集切换(apply_column_level, 用 owner 给定的 4 套列集)。
- 列集纯函数 cost_code_column_level_keys; 右键配置弹窗 CostCodeColumnLevelDialog。
- 根因根治: 行号列宽永远 ≥ 角落格子宽 → 竖排列号不溢出到 Cost Code 列。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.grid import Grid, GridRow, _OutlineCornerControl
from costflow.views.grid_columns import ViewMode, cost_code_column_level_keys

_app = QApplication.instance() or QApplication([])


def _cc_rows():
    """L1→L2→L3→流程 的科目视角行(cost_code_level 1/2/3/4)。"""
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
            "cc-06-11-0000",
            -1,
            0,
            is_group=True,
            cells={"cc_code": "06-11-0000 Y"},
            cost_code_level=2,
        ),
        GridRow(
            "cc-06-11-0010",
            -1,
            0,
            is_group=True,
            cells={"cc_code": "06-11-0010 Z"},
            cost_code_level=3,
        ),
        GridRow("1-L1", 1, 1, is_group=False, cells={"flow_detail": "f1"}, cost_code_level=4),
        GridRow("2-L1", 2, 1, is_group=False, cells={"flow_detail": "f2"}, cost_code_level=4),
    ]


class ColumnLevelKeysTest(unittest.TestCase):
    """纯函数 cost_code_column_level_keys —— owner 2026-06-13 给定的 4 套列集。"""

    def test_level4_is_all(self):
        self.assertIsNone(cost_code_column_level_keys(4))
        self.assertIsNone(cost_code_column_level_keys(9))

    def test_levels_strictly_nested(self):
        k1 = cost_code_column_level_keys(1)
        k2 = cost_code_column_level_keys(2)
        k3 = cost_code_column_level_keys(3)
        self.assertTrue(k1 < k2 < k3)  # 严格递增包含
        # owner 2026-06-24 大改造: L1 又加「预算结余」subject_budget_surplus → 各级 +1: (10,12,19)→(11,13,20)。
        self.assertEqual((len(k1), len(k2), len(k3)), (11, 13, 20))

    def test_level1_owner_spec(self):
        k1 = cost_code_column_level_keys(1)
        for key in (
            "cc_code",
            "cc_desc_zh",
            "bg_amount",
            "subject_dynamic_cost",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_dynamic_cost",
            "flow_detail",
            "split_amount",
            "request_no",
        ):
            self.assertIn(key, k1)
        self.assertNotIn("recognized_cost_code", k1)  # 列1 不含识别 Cost Code
        self.assertNotIn("subject_contract_names", k1)  # 列1 不含合同范围

    def test_level2_adds_contract(self):
        self.assertEqual(
            sorted(cost_code_column_level_keys(2) - cost_code_column_level_keys(1)),
            ["subject_contract_amount", "subject_contract_names"],
        )

    def test_level3_adds_budget_qty_and_recognition(self):
        extra = cost_code_column_level_keys(3) - cost_code_column_level_keys(2)
        for key in (
            "bg_qty",
            "bg_unit",
            "bg_price",
            "subject_unincurred_remark",
            "recognized_cost_code",
            "include_in_dynamic",
            "recognized_vendor_name",
        ):
            self.assertIn(key, extra)

    def test_mandatory_cc_code_always_in(self):
        for lv in (1, 2, 3):
            self.assertIn("cc_code", cost_code_column_level_keys(lv))

    def test_custom_override(self):
        custom = {1: ["bg_amount"]}  # 故意不含 cc_code → 应被强制补上
        self.assertEqual(cost_code_column_level_keys(1, custom), {"cc_code", "bg_amount"})
        # 未覆盖的级别仍用出厂默认 (owner 2026-06-24 大改造加预算结余后 L2 = 13)。
        self.assertEqual(len(cost_code_column_level_keys(2, custom)), 13)


class CornerControlGridTest(unittest.TestCase):
    def setUp(self):
        self.g = Grid()
        self.g.set_view_mode(ViewMode.COST_CODE)
        self.g.set_rows(_cc_rows())

    def test_corner_active_in_cost_code(self):
        self.assertTrue(self.g._corner_active())

    def test_vheader_at_least_corner_width(self):
        # 根因根治: 行号列宽 ≥ 角落格子宽 → 竖排列号不溢出到 Cost Code 列。
        self.assertGreaterEqual(self.g.verticalHeader().width(), _OutlineCornerControl.MIN_W)

    def test_apply_column_level_hides_non_level_cols(self):
        self.g.apply_column_level(1)
        keys = cost_code_column_level_keys(1)
        cols = self.g._model.columns()
        for i, c in enumerate(cols):
            self.assertEqual(self.g.isColumnHidden(i), c.key not in keys, c.key)

    def test_column_level4_shows_all(self):
        self.g.apply_column_level(1)
        self.g.apply_column_level(4)
        cols = self.g._model.columns()
        self.assertFalse(any(self.g.isColumnHidden(i) for i in range(len(cols))))

    def test_column_level_keeps_one_visible_column_scrollable(self):
        visible = self.g._visible_logical_columns()
        self.g.set_frozen_count(len(visible) - 1)

        self.g.apply_column_level(1)

        visible = self.g._visible_logical_columns()
        self.assertGreater(len(visible), 1)
        self.assertEqual(self.g.frozen_count(), len(visible) - 1)
        self.assertLess(len(self.g._frozen_logical_columns()), len(visible))

    def test_collapse_to_level_hides_deeper_rows(self):
        self.g.collapse_to_level(2)
        self.assertFalse(self.g.isRowHidden(0))  # L1
        self.assertFalse(self.g.isRowHidden(1))  # L2
        self.assertTrue(self.g.isRowHidden(2))  # L3 隐藏
        self.assertTrue(self.g.isRowHidden(3))  # 流程 隐藏

    def test_levels_persist_across_apply_state_refresh(self):
        self.g.apply_column_level(1)
        self.g.collapse_to_level(2)
        self.g.apply_state(rows=_cc_rows(), mode=ViewMode.COST_CODE)  # 模拟刷新
        # 列级别保持 1: 仍有隐藏列, 但身份列 cc_code 不隐藏
        cols = self.g._model.columns()
        hidden = {c.key for i, c in enumerate(cols) if self.g.isColumnHidden(i)}
        self.assertTrue(hidden)
        self.assertNotIn("cc_code", hidden)
        # 行级别保持 2: L3 仍隐藏
        self.assertTrue(self.g.isRowHidden(2))

    def test_levels_and_freeze_persist_across_authoritative_refresh(self):
        self.g.apply_column_level(1)
        self.g.collapse_to_level(2)
        self.g.set_frozen_count(2)

        self.g.apply_authoritative_rows(
            rows=_cc_rows(),
            mode=ViewMode.COST_CODE,
            frozen_count=2,
        )

        cols = self.g._model.columns()
        hidden = {column.key for index, column in enumerate(cols) if self.g.isColumnHidden(index)}
        self.assertTrue(hidden)
        self.assertNotIn("cc_code", hidden)
        self.assertTrue(self.g.isRowHidden(2))
        self.assertEqual(self.g.frozen_count(), 2)

    def test_expand_select_freeze_unfreeze_keeps_rows_expanded(self):
        self.g.collapse_to_level(1)
        self.assertTrue(self.g.isRowHidden(1))

        self.g.collapse_to_level(4)
        self.assertFalse(any(self.g.isRowHidden(row) for row in range(5)))
        self.g.setCurrentIndex(self.g.model().index(0, 1))

        self.assertEqual(self.g.freeze_at_current(), 2)
        self.assertFalse(any(self.g.isRowHidden(row) for row in range(5)))
        self.assertEqual(self.g._cc_row_level, 4)
        self.assertEqual(self.g.frozen_count(), 2)

        self.g.set_frozen_count(0)
        self.assertFalse(any(self.g.isRowHidden(row) for row in range(5)))
        self.assertEqual(self.g._cc_row_level, 4)
        self.assertEqual(self.g.frozen_count(), 0)

    def test_manual_group_toggle_survives_column_only_repaint(self):
        self.g._on_outline_toggle(0)
        self.assertTrue(self.g.isRowHidden(1))
        mode_key = self.g._mode_key(ViewMode.COST_CODE)
        self.assertEqual(self.g._levels_by_mode[mode_key][0], 0)

        self.g.apply_state(rows=_cc_rows(), mode=ViewMode.COST_CODE)

        self.assertTrue(self.g.isRowHidden(1))
        self.assertEqual(self.g._levels_by_mode[mode_key][0], 0)

    def test_persist_callback_only_on_user_click(self):
        captured = []
        # 多视图: 持久化回调签名 = (levels_by_mode, col_sets_by_mode); 级别按视图存。
        self.g.set_level_persist_callback(lambda levels, sets: captured.append(levels))
        self.g._on_corner_col_level(2)
        self.g._on_corner_row_level(3)
        self.assertTrue(captured)
        self.assertIn([3, 2], list(captured[-1].values()))  # COST_CODE 视图 = (row=3, col=2)


class CornerHiddenOnOtherViewsTest(unittest.TestCase):
    def test_switch_to_other_view_deactivates_corner(self):
        g = Grid()
        g.set_view_mode(ViewMode.COST_CODE)
        g.set_rows(_cc_rows())
        self.assertTrue(g._corner_active())
        # 切到流程视角(无 cost_code_level) → 角落控件停用 + 隐藏。
        g.apply_state(
            rows=[GridRow("r1", 1, 1, cells={"flow_detail": "x"}, cost_code_level=0)],
            mode=ViewMode.FLOW,
        )
        self.assertFalse(g._corner_active())
        self.assertTrue(g._corner.isHidden())

    def test_apply_column_level_noop_other_view(self):
        g = Grid()
        g.set_view_mode(ViewMode.FLOW)
        g.set_rows([GridRow("r1", 1, 1, cells={}, cost_code_level=0)])
        g.apply_column_level(1)  # 非 COST_CODE → 不隐藏任何列
        cols = g._model.columns()
        self.assertFalse(any(g.isColumnHidden(i) for i in range(len(cols))))


class ConfigDialogTest(unittest.TestCase):
    def test_result_sets_includes_mandatory_cc_code(self):
        from costflow.views.cost_code_column_level_dialog import CostCodeColumnLevelDialog

        dlg = CostCodeColumnLevelDialog({})
        res = dlg.result_sets()
        for lv in (1, 2, 3):
            self.assertIn("cc_code", res[lv])

    def test_custom_preselected_and_returned(self):
        from costflow.views.cost_code_column_level_dialog import CostCodeColumnLevelDialog

        dlg = CostCodeColumnLevelDialog({1: ["cc_code", "bg_amount"]})
        res = dlg.result_sets()
        self.assertIn("bg_amount", res[1])
        self.assertIn("cc_code", res[1])


if __name__ == "__main__":
    unittest.main()
