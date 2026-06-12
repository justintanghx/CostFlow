"""大改造III 第二验收批 item1: 报告版本选择弹窗(每项目挑 本次/上次对比 动态快照)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.report_version_dialog import ReportVersionDialog

_app = QApplication.instance() or QApplication([])


def _projects():
    return [
        {
            "pid": "PA",
            "name": "项目甲",
            "snapshots": [
                {"id": "A2", "label": "最新"},
                {"id": "A1", "label": "上次"},
            ],
        },
        {"pid": "PB", "name": "项目乙", "snapshots": [{"id": "B1", "label": "唯一"}]},
    ]


class ReportVersionDialogTest(unittest.TestCase):
    def test_defaults_latest_and_second(self):
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        sel = dlg.selections()
        # 甲: 默认 本次=最新(A2), 上次对比=次新(A1)。
        self.assertEqual(sel["PA"], {"current": "A2", "previous": "A1"})
        # 乙: 仅 1 张 → 本次=B1, 上次对比=无("")。
        self.assertEqual(sel["PB"], {"current": "B1", "previous": ""})

    def test_user_picks_older_as_current(self):
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        cur, prev = dlg._combos["PA"]
        cur.setCurrentIndex(1)  # 选 A1(旧的)做本次
        prev.setCurrentText("（无：不做上期对比）")
        self.assertEqual(dlg.selections()["PA"], {"current": "A1", "previous": ""})

    def test_same_current_and_previous_drops_previous(self):
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        cur, prev = dlg._combos["PA"]
        cur.setCurrentIndex(0)  # A2
        prev.setCurrentIndex(0)  # 也选 A2 → 自身不和自身比 → previous 置空
        self.assertEqual(dlg.selections()["PA"], {"current": "A2", "previous": ""})


if __name__ == "__main__":
    unittest.main()
