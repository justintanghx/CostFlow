"""大改造III A3 (数据源筛选偶发空白): 候选列表为空时给说明占位行, 取代纯空白。

owner 反馈: 点筛选时下方候选区有时是空白(间歇, 与数据是否加载完成有关)。
本测试锁定: 候选池未就绪 / 无匹配时, 列表里出现一条不可勾选的说明占位行,
且占位行不进统计、不进勾选范围, 不污染真实筛选。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.project_filter import (
    _PLACEHOLDER_NO_MATCH,
    _PLACEHOLDER_NOT_READY,
    ProjectFilterWidget,
)

_app = QApplication.instance() or QApplication([])


class ProjectFilterEmptyStateTest(unittest.TestCase):
    def setUp(self):
        self.w = ProjectFilterWidget()
        self.addCleanup(self.w.deleteLater)

    def _texts(self):
        lw = self.w.list_widget
        return [lw.item(i).text() for i in range(lw.count())]

    def test_no_data_shows_not_ready_placeholder(self):
        self.w.set_project_names([])
        # 唯一一行是「未就绪」占位, 无真实候选, 不计入勾选范围。
        self.assertEqual(self._texts(), [_PLACEHOLDER_NOT_READY])
        self.assertEqual(self.w._checked_visible_names(), [])
        self.assertIn("尚未加载", self.w.lbl_stats.text())

    def test_real_names_have_no_placeholder(self):
        self.w.set_project_names(["61 Irving Ave", "1049 Woodland Ave", "6113 X"])
        self.assertEqual(set(self._texts()), {"61 Irving Ave", "1049 Woodland Ave", "6113 X"})
        # 默认全部勾选 → 都进筛选范围。
        self.assertEqual(
            set(self.w._checked_visible_names()), {"61 Irving Ave", "1049 Woodland Ave", "6113 X"}
        )

    def test_exact_search_filters_and_no_match_shows_placeholder(self):
        self.w.set_project_names(["61 Irving Ave", "1049 Woodland Ave", "6113 X"])

        # 精确匹配 "61": 命中独立的 61, 不命中 6113/1049。
        self.w.search.setText("61")
        self.w._refresh_list(mark_pending=False)
        self.assertEqual(self._texts(), ["61 Irving Ave"])

        # 无匹配 → 「无匹配」占位行, 且不进勾选范围。
        self.w.search.setText("zzzzzz")
        self.w._refresh_list(mark_pending=False)
        self.assertEqual(self._texts(), [_PLACEHOLDER_NO_MATCH])
        self.assertEqual(self.w._checked_visible_names(), [])


if __name__ == "__main__":
    unittest.main()
