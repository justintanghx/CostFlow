"""报告版本选择弹窗: 每项目挑 本次/上次对比 动态快照 + 预算版本(后评估用, 全量上云批 2026-06-17)。"""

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
            "budget_versions": [
                {"id": "BV2", "label": "预算最新"},
                {"id": "BV1", "label": "预算旧版"},
            ],
        },
        {"pid": "PB", "name": "项目乙", "snapshots": [{"id": "B1", "label": "唯一"}]},
    ]


class ReportVersionDialogTest(unittest.TestCase):
    def test_defaults_latest_and_second(self):
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        sel = dlg.selections()
        # 甲: 默认 本次=最新(A2), 上次对比=次新(A1), 预算版本=最新(BV2)。
        self.assertEqual(sel["PA"], {"current": "A2", "previous": "A1", "budget_version_id": "BV2"})
        # 乙: 仅 1 张快照、无预算版本 → 本次=B1, 上次对比=无, 预算版本=""。
        self.assertEqual(sel["PB"], {"current": "B1", "previous": "", "budget_version_id": ""})

    def test_user_picks_older_as_current(self):
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        cur, prev, _budget = dlg._combos["PA"]
        cur.setCurrentIndex(1)  # 选 A1(旧的)做本次
        prev.setCurrentText("（无：不做上期对比）")
        sel = dlg.selections()["PA"]
        self.assertEqual(sel["current"], "A1")
        self.assertEqual(sel["previous"], "")

    def test_same_current_and_previous_drops_previous(self):
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        cur, prev, _budget = dlg._combos["PA"]
        cur.setCurrentIndex(0)  # A2
        prev.setCurrentIndex(0)  # 也选 A2 → 自身不和自身比 → previous 置空
        self.assertEqual(dlg.selections()["PA"]["previous"], "")

    def test_user_picks_older_budget_version(self):
        # owner: 后评估可独立选预算版本。
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        _cur, _prev, budget = dlg._combos["PA"]
        self.assertIsNotNone(budget)
        budget.setCurrentIndex(1)  # 选旧预算版本 BV1
        self.assertEqual(dlg.selections()["PA"]["budget_version_id"], "BV1")

    def test_no_budget_versions_gives_empty(self):
        # 无预算版本的项目: 不出预算下拉, budget_version_id="" (后评估退回快照定格预算)。
        dlg = ReportVersionDialog(_projects())
        self.addCleanup(dlg.deleteLater)
        _cur, _prev, budget = dlg._combos["PB"]
        self.assertIsNone(budget)
        self.assertEqual(dlg.selections()["PB"]["budget_version_id"], "")


if __name__ == "__main__":
    unittest.main()
