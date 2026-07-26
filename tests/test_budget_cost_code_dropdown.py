"""大改造III(owner 2026-06-13): 项目预算视角「识别Cost Code」列(col 0)改用与流程视角
识别Cost Code **一模一样**的搜索浮层下拉(grid.FilterDropdownEditor), 但**单选**。
"""

import unittest

import pytest
from PyQt6.QtCore import QModelIndex
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QStyleOptionViewItem, QWidget

from costflow.views.budget_sheet import CostCodeComboDelegate

pytestmark = pytest.mark.ui

_app = QApplication.instance() or QApplication([])

_OPTS = ["06-11-0010 Framing Labor", "09-91-0010 Painting"]


class BudgetCostCodeDropdownTest(unittest.TestCase):
    def setUp(self):
        self._parent = QWidget()  # 持有引用, 防 GC 删掉编辑器子控件
        self._delegate = CostCodeComboDelegate(_OPTS)

    def _editor(self):
        return self._delegate.createEditor(self._parent, QStyleOptionViewItem(), QModelIndex())

    def test_options_lead_with_empty_for_clearing(self):
        self.assertEqual(self._delegate._options[0], "")  # 首位空串 = 可清空
        self.assertIn("06-11-0010 Framing Labor", self._delegate._options)

    def test_editor_is_the_flow_view_filter_dropdown(self):
        # 与流程视角识别Cost Code 同款控件类型(搜索浮层下拉)。
        editor_type = type(self._editor())
        self.assertEqual(
            (editor_type.__module__, editor_type.__qualname__),
            ("costflow.views.grid", "FilterDropdownEditor"),
        )

    def test_editor_is_single_select(self):
        ed = self._editor()
        self.assertEqual(
            ed._list.selectionMode(),
            QAbstractItemView.SelectionMode.SingleSelection,  # owner: 只允许单选
        )

    def test_editor_carries_options(self):
        ed = self._editor()
        texts = [ed._list.item(i).text() for i in range(ed._list.count())]
        self.assertIn("06-11-0010 Framing Labor", texts)
        self.assertIn("", texts)  # 可清空项


if __name__ == "__main__":
    unittest.main()
