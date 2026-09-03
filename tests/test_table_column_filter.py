"""大改造III 反馈3: QTableView 通用每列筛选(ColumnFilterProxy + attach_column_filter)。"""

import unittest

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QApplication, QTableView

from costflow.views.excel_header_menu import HeaderFilterSpec
from costflow.views.table_column_filter import (
    PINNED_TOTAL_ROW_ROLE,
    ColumnFilterProxy,
    ExcelColumnFilterProxy,
    _ColumnFilterPopup,
    attach_column_filter,
    attach_excel_column_filter,
)

_app = QApplication.instance() or QApplication([])


def _model():
    m = QStandardItemModel(0, 2)
    m.setHorizontalHeaderLabels(["项目", "金额"])
    for proj, amt in [("甲", "100"), ("乙", "200"), ("甲", "300"), ("", "50")]:
        m.appendRow([QStandardItem(proj), QStandardItem(amt)])
    return m


class ColumnFilterProxyTest(unittest.TestCase):
    def test_filter_by_allowed_set(self):
        proxy = ColumnFilterProxy()
        proxy.setSourceModel(_model())
        self.assertEqual(proxy.rowCount(), 4)
        proxy.set_column_filter(0, {"甲"})
        self.assertEqual(proxy.rowCount(), 2)  # 两行「甲」
        self.assertTrue(proxy.is_filtered(0))
        self.assertEqual(proxy.filtered_columns(), {0})

    def test_blank_value_filterable(self):
        proxy = ColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.set_column_filter(0, {""})  # 只留空项目
        self.assertEqual(proxy.rowCount(), 1)

    def test_clear_restores(self):
        proxy = ColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.set_column_filter(0, {"甲"})
        proxy.set_column_filter(0, None)  # 放开
        self.assertEqual(proxy.rowCount(), 4)
        self.assertFalse(proxy.is_filtered(0))

    def test_multi_column_and(self):
        proxy = ColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.set_column_filter(0, {"甲"})
        proxy.set_column_filter(1, {"300"})
        self.assertEqual(proxy.rowCount(), 1)  # 甲 且 300


class AttachColumnFilterTest(unittest.TestCase):
    def test_attach_sets_proxy_and_header_marker(self):
        view = QTableView()
        self.addCleanup(view.deleteLater)
        src = _model()
        proxy = attach_column_filter(view, src)
        self.assertIs(view.model(), proxy)
        self.assertIsInstance(proxy, ColumnFilterProxy)
        # 应用筛选 → 表头加 ▾ 标记。
        proxy.set_column_filter(0, {"甲"})
        # 语言切换重写表头后，活动筛选标记应附着到新文案，不能写回旧中文。
        src.setHeaderData(0, Qt.Orientation.Horizontal, "Project")
        self.assertEqual(src.headerData(0, Qt.Orientation.Horizontal), "Project ▾")

    def test_popup_translates_blank_label_without_changing_blank_identity(self):
        from costflow.services.i18n import set_language

        try:
            set_language("en")
            popup = _ColumnFilterPopup(["", "A"], None, lambda _allowed: None)
            self.addCleanup(popup.deleteLater)
            blank = popup._list.item(0)
            self.assertEqual(blank.text(), "(blank)")
            self.assertEqual(blank.data(Qt.ItemDataRole.UserRole), "")
            self.assertIn("", popup.selected_values())
        finally:
            set_language("zh")


class ExcelColumnFilterProxyTest(unittest.TestCase):
    """item5: 指标/付款列筛选改用与科目视角一致的 ExcelHeaderMenu(HeaderFilterSpec)。"""

    def test_checklist_filter(self):
        proxy = ExcelColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.set_spec(0, HeaderFilterSpec(column_key="0", selected_values={"甲"}))
        self.assertEqual(proxy.rowCount(), 2)
        self.assertTrue(proxy.is_filtered(0))

    def test_empty_spec_clears(self):
        proxy = ExcelColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.set_spec(0, HeaderFilterSpec(column_key="0"))  # 空 spec → 不筛
        self.assertEqual(proxy.rowCount(), 4)
        self.assertFalse(proxy.is_filtered(0))

    def test_numeric_range_filter(self):
        proxy = ExcelColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.set_spec(1, HeaderFilterSpec(column_key="1", num_min=150.0))
        # 金额 ≥150 → 200, 300 两行。
        self.assertEqual(proxy.rowCount(), 2)

    def test_numeric_sort_not_lexicographic(self):
        # "100"/"200"/"300"/"50": 数值升序末位应是 300, 不是字符串序的 "50"。
        proxy = ExcelColumnFilterProxy()
        proxy.setSourceModel(_model())
        proxy.sort(1, Qt.SortOrder.AscendingOrder)
        vals = [proxy.data(proxy.index(r, 1)) for r in range(proxy.rowCount())]
        self.assertEqual(vals, ["50", "100", "200", "300"])

    def test_attach_sets_excel_proxy(self):
        view = QTableView()
        self.addCleanup(view.deleteLater)
        source = _model()
        proxy = attach_excel_column_filter(view, source)
        self.assertIs(view.model(), proxy)
        self.assertIsInstance(proxy, ExcelColumnFilterProxy)
        proxy.set_spec(0, HeaderFilterSpec(column_key="0", selected_values={"甲"}))
        source.setHeaderData(0, Qt.Orientation.Horizontal, "Project")
        self.assertEqual(source.headerData(0, Qt.Orientation.Horizontal), "Project ▾")

    def test_pinned_total_is_not_filtered_and_stays_last_for_both_sorts(self):
        source = _model()
        source.appendRow([QStandardItem("合计"), QStandardItem("650")])
        for column in range(source.columnCount()):
            source.item(source.rowCount() - 1, column).setData(
                True, PINNED_TOTAL_ROW_ROLE
            )
        proxy = ExcelColumnFilterProxy()
        proxy.setSourceModel(source)

        proxy.set_spec(0, HeaderFilterSpec(column_key="0", selected_values={"甲"}))

        self.assertEqual(proxy.visible_source_rows(), [0, 2])
        self.assertEqual(proxy.rowCount(), 3)
        for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
            proxy.sort(1, order)
            last = proxy.index(proxy.rowCount() - 1, 0)
            self.assertTrue(last.data(PINNED_TOTAL_ROW_ROLE))


if __name__ == "__main__":
    unittest.main()
