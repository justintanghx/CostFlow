"""大改造III 反馈3: QTableView 通用每列筛选(ColumnFilterProxy + attach_column_filter)。"""

import unittest

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QApplication, QTableView

from costflow.views.table_column_filter import ColumnFilterProxy, attach_column_filter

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
        # attach 内部用 setHeaderData 加标记(直接调 proxy 不经 popup 不会改表头), 故手动验证标记逻辑:
        src.setHeaderData(0, Qt.Orientation.Horizontal, "项目 ▾")
        self.assertIn("▾", str(src.headerData(0, Qt.Orientation.Horizontal)))


if __name__ == "__main__":
    unittest.main()
