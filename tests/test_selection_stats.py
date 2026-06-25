"""owner 2026-06-26 (560 后续): 选区合计全视角通用逻辑守卫。

主网格(GridModel, 有 is_amount)只合计金额列; widget 视图(QStandardItemModel 无列元数据)合计**任何
能解析成数字**的选中单元格(Excel 式)。钉死 MainWindow._selection_amount_values 纯逻辑。
"""

import unittest

from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication([])


def _model(row_values):
    m = QStandardItemModel(1, len(row_values))
    for c, v in enumerate(row_values):
        m.setItem(0, c, QStandardItem(str(v)))
    return m


class SelectionAmountValuesTest(unittest.TestCase):
    def test_widget_model_sums_any_numeric(self):
        # cols=None(widget 视图: 付款/项目预算/指标) → 任何能解析的数字都计, 文本/破折号跳过。
        from costflow.app.main_window import MainWindow

        m = _model(["100.00", "abc", "1,234.56", "—", "$50", "12%"])
        idxs = [m.index(0, c) for c in range(6)]
        vals = MainWindow._selection_amount_values(m, idxs, None)
        self.assertEqual(sorted(vals), [12.0, 50.0, 100.0, 1234.56])  # abc/— 跳过; $ , % 去符号

    def test_main_grid_only_amount_columns(self):
        # cols 非 None(主网格 GridModel) → 只合计 is_amount 金额列, 跳过工程量/文本等非金额列。
        from costflow.app.main_window import MainWindow
        from costflow.views.grid_columns import GridColumn

        m = _model(["100", "200", "300"])
        idxs = [m.index(0, c) for c in range(3)]
        cols = [
            GridColumn("a", "A", "g", is_amount=True),
            GridColumn("b", "B", "g", is_amount=False),  # 非金额列(如工程量) → 不计
            GridColumn("c", "C", "g", is_amount=True),
        ]
        vals = MainWindow._selection_amount_values(m, idxs, cols)
        self.assertEqual(sorted(vals), [100.0, 300.0])  # 跳过 b=200

    def test_empty_selection(self):
        from costflow.app.main_window import MainWindow

        self.assertEqual(MainWindow._selection_amount_values(_model(["1"]), [], None), [])


if __name__ == "__main__":
    unittest.main()
