"""大改造III F-M6: 文件翻译弹窗(offscreen Qt) —— 只测构造 + 结果填表(不触发模态弹窗)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.doc_intelligence.file_translate import FileTranslation
from costflow.views.file_translate_dialog import FileTranslateDialog

_app = QApplication.instance() or QApplication([])


class FileTranslateDialogTest(unittest.TestCase):
    def test_builds_with_two_directions(self):
        dlg = FileTranslateDialog(None, translator=lambda t, dst: t.upper())
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.cmb.count(), 2)
        self.assertEqual(dlg.cmb.itemData(0), "zh")
        self.assertEqual(dlg.cmb.itemData(1), "en")

    def test_on_done_fills_bilingual_table(self):
        dlg = FileTranslateDialog(None, translator=lambda t, dst: t)
        self.addCleanup(dlg.deleteLater)
        dlg._on_done(FileTranslation(kind="image", pairs=[("Hello", "你好"), ("World", "世界")]))
        self.assertEqual(dlg.table.rowCount(), 2)
        self.assertEqual(dlg.table.item(0, 0).text(), "Hello")
        self.assertEqual(dlg.table.item(1, 1).text(), "世界")
