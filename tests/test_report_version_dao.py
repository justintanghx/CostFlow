"""大改造III 反馈6: 成本报告版本缓存(ReportVersionDAO) + 历次回看 widget。"""

import json
import os
import tempfile
import unittest

from costflow.db import ReportVersionDAO, open_db


class ReportVersionDAOTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = h.name
        h.close()
        self.db = open_db(self.db_path)
        self.dao = ReportVersionDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for s in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + s)
                except FileNotFoundError:
                    pass

    def test_create_list_get_roundtrip(self):
        rid = self.dao.create_version(
            "local",
            report_type="dynamic",
            title="560 Madrone 2024年6月第24周动态成本报告",
            html="<div>报告正文</div>",
            generated_by="alice@x.com",
            scope_type="project",
            scope_key="S0042",
            generated_at="1700000100",
            extra={"project_ids": ["S0042"]},
        )
        rows = self.dao.list_versions("local")
        self.assertEqual(len(rows), 1)
        self.assertEqual(str(rows[0]["report_type"]), "dynamic")
        self.assertEqual(str(rows[0]["generated_by"]), "alice@x.com")
        got = self.dao.get_version(rid)
        payload = json.loads(got["raw_json"])
        self.assertIn("第24周动态成本报告", payload["title"])
        self.assertEqual(payload["html"], "<div>报告正文</div>")
        self.assertEqual(payload["project_ids"], ["S0042"])

    def test_filter_by_type_and_newest_first(self):
        self.dao.create_version(
            "local", report_type="dynamic", title="d1", html="x", generated_at="1700000100"
        )
        self.dao.create_version(
            "local", report_type="post_eval", title="p1", html="y", generated_at="1700000200"
        )
        self.dao.create_version(
            "local", report_type="dynamic", title="d2", html="z", generated_at="1700000300"
        )
        dyn = self.dao.list_versions("local", report_type="dynamic")
        self.assertEqual([json.loads(r["raw_json"])["title"] for r in dyn], ["d2", "d1"])
        post = self.dao.list_versions("local", report_type="post_eval")
        self.assertEqual(len(post), 1)

    def test_soft_delete_hides(self):
        rid = self.dao.create_version("local", report_type="dynamic", title="t", html="h")
        self.dao.soft_delete_version("local", rid)
        self.assertEqual(self.dao.list_versions("local"), [])
        self.assertEqual(len(self.dao.list_versions("local", include_deleted=True)), 1)


class CostReportWidgetVersionViewTest(unittest.TestCase):
    def test_show_report_version_switches_tab(self):
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication

        from costflow.views.cost_report_widget import CostReportWidget

        self._app = QApplication.instance() or QApplication([])
        w = CostReportWidget()

        def _dispose() -> None:
            w.close()
            w.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self._app.processEvents()

        self.addCleanup(_dispose)
        w.show_report_version(
            "post_eval",
            "<div>后评估历史版本</div>",
            meta={"report_id": "report-1", "snapshot_version": "report_snapshot:abc"},
        )
        self.assertIs(w._tabs.currentWidget(), w._report_post)
        self.assertIn("后评估历史版本", w.current_report_html())
        self.assertEqual(w.current_report_snapshot_meta()["report_id"], "report-1")


if __name__ == "__main__":
    unittest.main()
