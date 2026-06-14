"""条28 本批新增 UI 文字的中英翻译(修改记录弹窗 / 主数据按钮 / 新右键 / 指标面积列)。

机制: 硬编码中文经 i18n.label() 反查英文(EN 界面转, ZH 原样)。这些词条登记在
i18n_strings.UI_LABELS。本测试守住新词条翻得出 + ZH 原样 + 弹窗表头随语言。
"""

from __future__ import annotations

import unittest

from costflow.services import i18n


class UiLabelTranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("zh")  # 隔离: 复位全局语言, 不影响其它用例

    def test_new_labels_translate_to_english(self):
        i18n.set_language("en")
        cases = {
            "查看修改记录…": "View Change Log…",
            "查看本项目修改记录…": "View Project Change Log…",
            "＋新增供应商": "＋ Add Vendor",
            "－删除选中合同": "－ Delete Selected Contract",
            "导入工人名单…": "Import Worker Roster…",
            "建筑面积": "Building Area",
            "恢复": "Restore",
            "全局主数据": "Global Master Data",
        }
        for zh, en in cases.items():
            self.assertEqual(i18n.label(zh), en, zh)

    def test_labels_passthrough_in_chinese(self):
        i18n.set_language("zh")
        self.assertEqual(i18n.label("查看修改记录…"), "查看修改记录…")
        self.assertEqual(i18n.label("建筑面积"), "建筑面积")


class ChangeLogDialogI18nTest(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("zh")

    def test_dialog_headers_and_title_translate(self, *_):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        assert app is not None
        from costflow.views.change_log_dialog import ChangeLogDialog

        i18n.set_language("en")
        dlg = ChangeLogDialog([], title="修改记录")
        self.assertEqual(dlg.windowTitle(), "Change Log")
        headers = [dlg.table.horizontalHeaderItem(c).text() for c in range(dlg.table.columnCount())]
        self.assertIn("Time", headers)
        self.assertIn("Type", headers)
        self.assertIn("Action", headers)  # 操作 列


if __name__ == "__main__":
    unittest.main()
