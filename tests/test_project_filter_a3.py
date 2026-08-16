"""大改造III A3 (数据源筛选偶发空白): 候选列表为空时给说明占位行, 取代纯空白。

owner 反馈: 点筛选时下方候选区有时是空白(间歇, 与数据是否加载完成有关)。
本测试锁定: 候选池未就绪 / 无匹配时, 列表里出现一条不可勾选的说明占位行,
且占位行不进统计、不进勾选范围, 不污染真实筛选。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.i18n import set_language, t
from costflow.views.project_filter import MATCH_FUZZY, MODE_EXCLUDE, ProjectFilterWidget

_app = QApplication.instance() or QApplication([])


class ProjectFilterEmptyStateTest(unittest.TestCase):
    def setUp(self):
        set_language("zh")
        self.w = ProjectFilterWidget()
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(lambda: set_language("zh"))

    def _texts(self):
        lw = self.w.list_widget
        return [lw.item(i).text() for i in range(lw.count())]

    def test_no_data_shows_not_ready_placeholder(self):
        self.w.set_project_names([])
        # 唯一一行是「未就绪」占位, 无真实候选, 不计入勾选范围。
        self.assertEqual(self._texts(), [t("project_filter.placeholder.not_ready")])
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
        self.assertEqual(self._texts(), [t("project_filter.placeholder.no_match")])
        self.assertEqual(self.w._checked_visible_names(), [])

    def test_retranslate_preserves_stable_filter_state_and_checked_projects(self):
        self.w.set_project_names(["61 Irving Ave", "1049 Woodland Ave"])
        self.w.mode_combo.setCurrentIndex(self.w.mode_combo.findData(MODE_EXCLUDE))
        self.w.match_combo.setCurrentIndex(self.w.match_combo.findData(MATCH_FUZZY))
        self.w._select_only_visible(self.w.list_widget.item(0))
        selected_before = set(self.w._checked_visible_names())
        zh_mode = self.w.mode_combo.currentText()
        try:
            set_language("en")
            self.w.retranslate_ui()
            self.assertEqual(self.w.mode_combo.currentData(), MODE_EXCLUDE)
            self.assertEqual(self.w.match_combo.currentData(), MATCH_FUZZY)
            self.assertEqual(set(self.w._checked_visible_names()), selected_before)
            self.assertNotEqual(self.w.mode_combo.currentText(), zh_mode)
        finally:
            set_language("zh")

    def test_empty_project_bucket_keeps_stable_identity_across_languages(self):
        from PyQt6.QtCore import Qt

        from costflow.constants import EMPTY_PROJECT_BUCKET_ID

        self.w.set_project_names([EMPTY_PROJECT_BUCKET_ID, "空项目名称"])
        identities = {
            self.w.list_widget.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.w.list_widget.count())
        }
        self.assertEqual(identities, {EMPTY_PROJECT_BUCKET_ID, "空项目名称"})
        self.assertIn(t("bucket.project.empty"), self._texts())
        try:
            set_language("en")
            self.w.retranslate_ui()
            self.assertIn("Empty Project Name", self._texts())
            identities_after = {
                self.w.list_widget.item(index).data(Qt.ItemDataRole.UserRole)
                for index in range(self.w.list_widget.count())
            }
            self.assertEqual(identities_after, identities)
        finally:
            set_language("zh")

    def test_combo_filter_retranslate_preserves_semantic_condition(self):
        from costflow.views.combo_filter import (
            MODE_EXCLUDE,
            SCOPE_ALL,
            ComboFilterPanel,
        )

        panel = ComboFilterPanel([("payee", "收款单位"), ("amount", "金额")])
        self.addCleanup(panel.deleteLater)
        row = panel._rows[0]
        row.col_combo.set_checked_keys({"payee"})
        row.mode_combo.setCurrentIndex(row.mode_combo.findData(MODE_EXCLUDE))
        row.scope_combo.setCurrentIndex(row.scope_combo.findData(SCOPE_ALL))
        row.terms_edit.setText("Vendor A")
        before = row.to_condition()
        zh_mode = row.mode_combo.currentText()

        set_language("en")
        panel.retranslate_ui()
        after = row.to_condition()

        self.assertEqual(after, before)
        self.assertEqual(row.mode_combo.currentData(), MODE_EXCLUDE)
        self.assertEqual(row.scope_combo.currentData(), SCOPE_ALL)
        self.assertNotEqual(row.mode_combo.currentText(), zh_mode)

        cold_start = ComboFilterPanel(
            [("payee", "收款单位"), ("amount", "金额")]
        )
        self.addCleanup(cold_start.deleteLater)
        cold_row = cold_start._rows[0]
        labels = [
            cold_row.col_combo._model.item(index).text()
            for index in range(cold_row.col_combo._model.rowCount())
        ]
        self.assertFalse(any("\u4e00" <= char <= "\u9fff" for label in labels for char in label))


if __name__ == "__main__":
    unittest.main()
