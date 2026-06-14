"""大改造III Stage2: 可复用 TableOutlineCorner —— 把 Excel 行列 outline 角落控件挂到独立
QTableView(项目预算/指标/付款 共用)。行按 level 折叠, 列按字段集切换, base_hidden 不被反隐藏。
"""

import unittest

from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QApplication, QTableView

from costflow.views.outline_corner import TableOutlineCorner

_app = QApplication.instance() or QApplication([])


def _model(nrows, ncols):
    m = QStandardItemModel(nrows, ncols)
    for r in range(nrows):
        for c in range(ncols):
            m.setItem(r, c, QStandardItem(f"r{r}c{c}"))
    return m


class TableOutlineCornerTest(unittest.TestCase):
    def setUp(self):
        self.view = QTableView()
        self.levels = [1, 2, 3, 3]
        self.view.setModel(_model(4, 5))
        self.fields = ["a", "b", "c", "d", "e"]
        self.ctl = TableOutlineCorner(
            self.view,
            levels_provider=lambda: self.levels,
            col_field=lambda c: self.fields[c] if c < len(self.fields) else None,
            column_sets={1: ["a"], 2: ["a", "b"], 3: ["a", "b", "c", "d"]},
            mandatory=("a",),
        )

    def test_axes_active(self):
        self.ctl.reapply()
        self.assertTrue(self.ctl.corner._show_row)  # 有行层级
        self.assertTrue(self.ctl.corner._show_col)  # 有列集

    def test_column_level_hides_non_set(self):
        self.ctl._apply_columns(1)  # 只 a
        self.assertFalse(self.view.isColumnHidden(0))
        self.assertTrue(all(self.view.isColumnHidden(c) for c in range(1, 5)))

    def test_column_level4_shows_all(self):
        self.ctl._apply_columns(1)
        self.ctl._apply_columns(4)
        self.assertFalse(any(self.view.isColumnHidden(c) for c in range(5)))

    def test_row_fold_by_level(self):
        self.ctl._apply_rows(2)
        self.assertFalse(self.view.isRowHidden(0))  # L1
        self.assertFalse(self.view.isRowHidden(1))  # L2
        self.assertTrue(self.view.isRowHidden(2))  # L3
        self.assertTrue(self.view.isRowHidden(3))

    def test_base_hidden_not_unhidden(self):
        v = QTableView()
        v.setModel(_model(4, 5))
        ctl = TableOutlineCorner(
            v,
            levels_provider=lambda: self.levels,
            col_field=lambda c: self.fields[c],
            column_sets={1: ["a"]},
            base_hidden=lambda r: r == 0,
        )
        ctl._apply_rows(4)  # 不折叠, 但 base_hidden 行0 仍隐藏(预算冻结表头同理)
        self.assertTrue(v.isRowHidden(0))
        self.assertFalse(v.isRowHidden(1))

    def test_on_change_fires_with_levels(self):
        captured = []
        v = QTableView()
        v.setModel(_model(4, 5))
        ctl = TableOutlineCorner(
            v,
            levels_provider=lambda: self.levels,
            col_field=lambda c: self.fields[c],
            column_sets={1: ["a"]},
            on_change=lambda r, c: captured.append((r, c)),
        )
        ctl._on_col(1)
        ctl._on_row(2)
        self.assertEqual(captured[-1], (2, 1))


class BudgetOutlineCornerTest(unittest.TestCase):
    """项目预算视角接入: 角落控件存在, 列字段映射对(c0/c1 识别列, c≥2 走 label_map)。"""

    def _widget(self):
        from costflow.views.budget_sheet import BudgetSheetWidget

        parsed = {
            "snapshot": {
                "values": [["Cost Code", "名称", "预算金额"], ["06-11-0010", "框架人工", "100"]],
                "freeze_row": 1,
                "n_rows": 2,
                "n_cols": 3,
            },
            "header_row_number": 1,
            "column_label_map": {"0": "cost_code", "1": "item", "2": "budget"},
            "recognized": {"1": {"cost_code": "06-11-0010", "desc_zh": "框架人工"}},
        }
        return BudgetSheetWidget(parsed, editable=True)

    def test_corner_attached(self):
        w = self._widget()
        try:
            self.assertTrue(hasattr(w, "_outline_corner"))
            # 列字段映射: c0=识别码, c1=识别中文, c2=Excel A 列(label_map oc0=cost_code)。
            self.assertEqual(w._budget_col_field(0), "recog_cost_code")
            self.assertEqual(w._budget_col_field(1), "recog_desc_zh")
            self.assertEqual(w._budget_col_field(2), "cost_code")
        finally:
            w.deleteLater()

    def test_new_tab_reuses_level(self):
        from costflow.views.budget_sheet import BudgetSheetWidget

        w = self._widget()
        try:
            w._on_budget_outline_change(2, 1)  # 用户改级别
            self.assertEqual(BudgetSheetWidget._shared_level, (2, 1))  # 类级共享 → 新 tab 复用
        finally:
            w.deleteLater()

    def test_level1_minimal_level2_restores_all(self):
        # 条1: 列签1=最简(只 Cost Code + 预算金额); 列签2(未定义)= 还原全部列。
        w = self._widget()
        try:
            corner = w._outline_corner
            corner._apply_columns(1)
            self.assertFalse(w.table.isColumnHidden(0))  # recog_cost_code 恒显
            self.assertTrue(w.table.isColumnHidden(1))  # recog_desc_zh 不在最简 → 隐
            corner._apply_columns(2)  # 列签2 → 全部还原
            ncol = w.model.columnCount()
            self.assertFalse(any(w.table.isColumnHidden(c) for c in range(ncol)))
        finally:
            w.deleteLater()

    def test_custom_col_sets_session_override(self):
        from costflow.views.budget_sheet import BudgetSheetWidget

        old = BudgetSheetWidget._shared_col_sets
        BudgetSheetWidget._shared_col_sets = {1: ["recog_cost_code"]}
        try:
            w = self._widget()
            try:
                self.assertEqual(w._col_sets(), {1: ["recog_cost_code"]})
            finally:
                w.deleteLater()
        finally:
            BudgetSheetWidget._shared_col_sets = old

    def test_budget_column_options_lists_fields(self):
        w = self._widget()
        try:
            opts = dict(w._budget_column_options())
            self.assertIn("recog_cost_code", opts)
            self.assertIn("budget", opts)  # Excel C 列映射到 budget 字段
        finally:
            w.deleteLater()


class ColumnLevelDialogFlexTest(unittest.TestCase):
    """条1: CostCodeColumnLevelDialog 支持自定义 options/levels(项目预算等动态列复用)。"""

    def test_custom_options_single_level(self):
        from costflow.views.cost_code_column_level_dialog import CostCodeColumnLevelDialog

        dlg = CostCodeColumnLevelDialog(
            options=[("recog_cost_code", "Cost Code"), ("budget", "预算金额"), ("item", "清单项")],
            mandatory=["recog_cost_code"],
            defaults={1: ["recog_cost_code", "budget"]},
            levels=(1,),
        )
        try:
            res = dlg.result_sets()
            self.assertEqual(set(res.keys()), {1})  # 只配 1 级
            self.assertIn("recog_cost_code", res[1])  # 身份列恒含
            self.assertIn("budget", res[1])  # 默认勾选
            self.assertNotIn("item", res[1])  # 未勾
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
