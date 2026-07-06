"""大改造III 反馈5: 成本拍照项目选择浮层(搜索 + 类型/经办人筛选 + 单/多选)。"""

import re
import unittest

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QPushButton

from costflow.services.i18n import set_language
from costflow.views.project_picker_dialog import ProjectPickerDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_app = QApplication.instance() or QApplication([])


def _projects():
    return [
        {"pid": "S0001", "name": "甲项目", "project_type": "SFH", "cost_owner": "Alice"},
        {"pid": "S0002", "name": "乙项目", "project_type": "ADU", "cost_owner": "Bob"},
        {"pid": "S0003", "name": "丙项目", "project_type": "SFH", "cost_owner": "Bob"},
    ]


class ProjectPickerDialogTest(unittest.TestCase):
    def test_lists_all_then_multi_select(self):
        dlg = ProjectPickerDialog(_projects(), multi=True)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg._list.count(), 3)
        dlg._list.item(0).setCheckState(Qt.CheckState.Checked)
        dlg._list.item(2).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(dlg.selected_ids(), ["S0001", "S0003"])

    def test_filter_by_project_type(self):
        dlg = ProjectPickerDialog(_projects(), multi=True)
        self.addCleanup(dlg.deleteLater)
        i = dlg._type_cb.findText("SFH")
        dlg._type_cb.setCurrentIndex(i)
        # 仅 SFH 两个项目。
        pids = {dlg._list.item(r).data(Qt.ItemDataRole.UserRole) for r in range(dlg._list.count())}
        self.assertEqual(pids, {"S0001", "S0003"})

    def test_filter_by_cost_owner(self):
        dlg = ProjectPickerDialog(_projects(), multi=True)
        self.addCleanup(dlg.deleteLater)
        i = dlg._owner_cb.findText("Bob")
        dlg._owner_cb.setCurrentIndex(i)
        pids = {dlg._list.item(r).data(Qt.ItemDataRole.UserRole) for r in range(dlg._list.count())}
        self.assertEqual(pids, {"S0002", "S0003"})

    def test_search_by_name(self):
        dlg = ProjectPickerDialog(_projects(), multi=True)
        self.addCleanup(dlg.deleteLater)
        dlg._search.setText("乙")
        self.assertEqual(dlg._list.count(), 1)
        self.assertEqual(dlg._list.item(0).data(Qt.ItemDataRole.UserRole), "S0002")

    def test_selection_survives_filter_change(self):
        # 勾选后改筛选, 已选保留(再放开筛选仍勾着)。
        dlg = ProjectPickerDialog(_projects(), multi=True)
        self.addCleanup(dlg.deleteLater)
        dlg._list.item(0).setCheckState(Qt.CheckState.Checked)  # S0001 (SFH)
        dlg._owner_cb.setCurrentIndex(dlg._owner_cb.findText("Bob"))  # 过滤掉 S0001
        dlg._owner_cb.setCurrentIndex(0)  # 放开
        self.assertIn("S0001", dlg.selected_ids())

    def test_single_select_mode(self):
        dlg = ProjectPickerDialog(_projects(), multi=False)
        self.addCleanup(dlg.deleteLater)
        dlg._list.item(1).setSelected(True)
        self.assertEqual(dlg.selected_ids(), ["S0002"])

    def test_english_mode_retranslates_system_text(self):
        set_language("en")
        self.addCleanup(lambda: set_language("zh"))
        dlg = ProjectPickerDialog(_projects(), multi=True)
        self.addCleanup(dlg.deleteLater)
        texts = [
            dlg.windowTitle(),
            dlg._type_cb.itemText(0),
            dlg._owner_cb.itemText(0),
            dlg._search.placeholderText(),
            dlg._count.text(),
        ]
        texts.extend(widget.text() for widget in dlg.findChildren(QPushButton) if widget.text())
        self.assertEqual(texts[0], "Choose Project")
        self.assertEqual(texts[1], "All")
        self.assertEqual(texts[2], "All")
        self.assertEqual(texts[3], "Search project name / ID...")
        self.assertEqual(texts[4], "0 selected")
        self.assertFalse(
            any(CJK_RE.search(text) for text in texts),
            f"project picker still contains Chinese system text: {texts}",
        )


if __name__ == "__main__":
    unittest.main()
