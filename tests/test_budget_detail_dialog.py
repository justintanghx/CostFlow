"""科目视角重做 Step 3: 右键「查看该码预算明细」弹窗。

纯函数 ``budget_detail_rows``(规范化明细行: 拆解行加 ↳ 前缀、金额格式化)单测 + 弹窗离屏冒烟
(检索过滤 + 拖选求和状态栏)。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.budget_detail_dialog import BudgetDetailDialog, budget_detail_rows

_app = QApplication.instance() or QApplication([])


class BudgetDetailRowsTest(unittest.TestCase):
    def test_breakdown_prefixed_and_amounts_formatted(self):
        rows = budget_detail_rows(
            [
                {
                    "item": "Range",
                    "quantity": "1",
                    "unit": "EA",
                    "unit_price": "8750",
                    "budget": "8750",
                },
                {"item": "Hood", "budget": "3281.25", "is_breakdown": True},
                {"item": "", "budget": "0"},  # 空金额 → 留空
            ]
        )
        self.assertEqual(rows[0]["item"], "Range")
        self.assertEqual(rows[0]["budget"], "8,750.00")
        self.assertEqual(rows[1]["item"], "↳ Hood")  # 拆解行加前缀
        self.assertEqual(rows[1]["budget"], "3,281.25")
        self.assertEqual(rows[2]["budget"], "")  # 0/空 → 空

    def test_currency_symbols_stripped(self):
        rows = budget_detail_rows([{"item": "x", "unit_price": "$1,234.50", "budget": "($100)"}])
        self.assertEqual(rows[0]["unit_price"], "1,234.50")
        self.assertEqual(rows[0]["budget"], "-100.00")  # 会计负括号


class BudgetDetailDialogSmokeTest(unittest.TestCase):
    def _dlg(self):
        d = BudgetDetailDialog(
            "11-31-0020",
            "家用电器材料",
            [
                {"item": "Range", "unit": "EA", "budget": "8750"},
                {"item": "Hood", "unit": "EA", "budget": "3281.25"},
                {"item": "Fridge", "unit": "EA", "budget": "13125"},
            ],
        )
        self.addCleanup(d.deleteLater)
        return d

    def test_builds_and_default_sum(self):
        d = self._dlg()
        self.assertEqual(d._table.rowCount(), 3)
        # 无选中 → 状态栏显可见行预算合计 8750+3281.25+13125 = 25156.25。
        self.assertIn("25,156.25", d._status.text())

    def test_search_filters_rows(self):
        d = self._dlg()
        d._search.setText("hood")
        hidden = [d._table.isRowHidden(r) for r in range(3)]
        self.assertEqual(hidden.count(False), 1)  # 只剩 Hood 一行可见

    def test_selected_budget_cells_sum(self):
        from PyQt6.QtCore import Qt

        d = self._dlg()
        bcol = d._budget_col()
        # 选中前两行的预算金额格 → 合计 8750 + 3281.25 = 12031.25。
        d._table.item(0, bcol).setSelected(True)
        d._table.item(1, bcol).setSelected(True)
        d._update_sum()
        self.assertIn("12,031.25", d._status.text())
        _ = Qt  # 占位避免未用告警


if __name__ == "__main__":
    unittest.main()
