"""大改造III E-M1: 顶部工具栏中英 retranslate(req#4)。"""

import unittest

from PyQt6.QtWidgets import QApplication

import costflow.i18n_strings  # noqa: F401 — 注册词条
from costflow.services.i18n import set_language
from costflow.views.toolbar import TopToolbar

_app = QApplication.instance() or QApplication([])


class ToolbarI18nTest(unittest.TestCase):
    def setUp(self):
        set_language("zh")
        self.tb = TopToolbar()
        self.addCleanup(self.tb.deleteLater)
        self.addCleanup(lambda: set_language("zh"))

    def test_initial_chinese(self):
        self.assertIn("导出", self.tb.btn_export.text())
        self.assertIn("撤销", self.tb.btn_undo.text())
        self.assertIn("已加载", self.tb.label_counter.text())

    def test_switch_to_english(self):
        set_language("en")
        self.tb.retranslate()
        self.assertIn("Export", self.tb.btn_export.text())
        self.assertIn("Undo", self.tb.btn_undo.text())
        self.assertIn("Columns", self.tb.btn_columns.text())
        self.assertFalse(hasattr(self.tb, "btn_save"))

    def test_menu_actions_translate(self):
        set_language("en")
        self.tb.retranslate()
        texts = [a.text() for a, _ in self.tb._i18n_actions]
        self.assertIn("Export Current View (Excel)", texts)
        self.assertNotIn("Show Split Rows", texts)
        self.assertIn("Open All Split Rows of Current Project", texts)
        self.assertNotIn("Upload Changes to Cloud", texts)

    def test_counter_format_follows_language(self):
        set_language("en")
        self.tb.retranslate()
        self.tb.set_counter(1234, 567, 89)
        text = self.tb.label_counter.text()
        self.assertIn("Loaded 1,234", text)
        self.assertIn("Shown 89", text)

    def test_split_tooltip_language(self):
        set_language("en")
        self.tb.set_split_rows_hidden(True)
        self.assertIn("split leaves only", self.tb.btn_hide_splits.toolTip())
        self.tb.set_split_rows_hidden(False)
        self.assertTrue(self.tb.btn_hide_splits.isChecked())
        self.assertIn("split leaves only", self.tb.btn_hide_splits.toolTip())


if __name__ == "__main__":
    unittest.main()
