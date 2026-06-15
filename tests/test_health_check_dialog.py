"""大改造III F-M5: 本地体检 / 附件搜索弹窗(offscreen Qt)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.doc_intelligence.anomaly import Finding
from costflow.views.health_check_dialog import HealthCheckDialog

_app = QApplication.instance() or QApplication([])


class HealthCheckDialogTest(unittest.TestCase):
    def test_anomaly_tab_lists_findings(self):
        findings = [
            Finding("duplicate_payment", "high", "dup", [1, 2]),
            Finding("round_amount", "low", "round", [3]),
        ]
        dlg = HealthCheckDialog(None, findings=findings)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(len(dlg._findings), 2)

    def test_search_uses_search_fn(self):
        called = {}

        def fake_search(q):
            called["q"] = q
            return [{"record_id": 7, "file_path": "C:/a/inv.png", "line_count": 5}]

        dlg = HealthCheckDialog(None, findings=[], search_fn=fake_search)
        self.addCleanup(dlg.deleteLater)
        dlg._q.setText("lumber")
        dlg._do_search()
        self.assertEqual(called["q"], "lumber")
        self.assertEqual(dlg._results.rowCount(), 1)
        self.assertEqual(dlg._results.item(0, 1).text(), "C:/a/inv.png")
