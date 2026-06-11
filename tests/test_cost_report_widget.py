"""大改造III D-M1b: 成本报告复合控件(拍照列表 + 两子标签 + 拍照按钮)offscreen 冒烟。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.views.cost_report_widget import TAB_DYNAMIC, TAB_POST, CostReportWidget

_app = QApplication.instance() or QApplication([])


def _snaps():
    return [
        {
            "id": "S2",
            "label": "期中",
            "created_at": "1700000000",
            "author": "alice",
            "total_dynamic": 200000.0,
            "project_name": "560 Madrone",
        },
        {
            "id": "S1",
            "label": "",
            "created_at": "1699000000",
            "author": "bob",
            "total_dynamic": 100000.0,
            "project_name": "560 Madrone",
        },
    ]


class CostReportWidgetTest(unittest.TestCase):
    def test_tabs_and_load(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        self.assertEqual(
            [w._tabs.tabText(i) for i in range(w._tabs.count())], [TAB_DYNAMIC, TAB_POST]
        )
        w.load_snapshots(_snaps())
        self.assertEqual(w._snap_list.count(), 2)

    def test_capture_button_emits(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        fired = []
        w.snapshot_requested.connect(lambda: fired.append(True))
        w._btn_capture.click()
        self.assertEqual(fired, [True])

    def test_report_button_emits(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        fired = []
        w.report_requested.connect(lambda: fired.append(True))
        w._btn_report.click()
        self.assertEqual(fired, [True])

    def test_select_snapshot_emits_id(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots(_snaps())
        captured = []
        w.snapshot_selected.connect(captured.append)
        w._snap_list.setCurrentRow(0)  # 最新「期中」= S2
        self.assertEqual(w.current_snapshot_id(), "S2")
        self.assertEqual(captured[-1], "S2")

    def test_set_report_html(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.set_report_html(dynamic_html="<h1>动态报告</h1>")
        self.assertIn("动态报告", w._report_dynamic.toHtml())

    def test_empty_snapshots_hint(self):
        w = CostReportWidget()
        self.addCleanup(w.deleteLater)
        w.load_snapshots([])
        self.assertEqual(w._snap_list.count(), 0)


if __name__ == "__main__":
    unittest.main()
