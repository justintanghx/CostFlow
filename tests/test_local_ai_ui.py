"""大改造III F-M1: 本地 AI 设置对话框(offscreen 冒烟, checker 注入)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.local_ai import LocalAIStatus
from costflow.views.local_ai_settings_dialog import LocalAISettingsDialog

_app = QApplication.instance() or QApplication([])


class LocalAISettingsDialogTest(unittest.TestCase):
    def test_detect_available_with_model(self):
        def checker(base):
            return LocalAIStatus(available=True, base_url=base, models=["phi4:latest"])

        dlg = LocalAISettingsDialog(db=None, checker=checker)
        self.addCleanup(dlg.deleteLater)
        dlg.edt_model.setText("phi4")
        dlg._on_detect()
        self.assertIn("✅", dlg.lbl_status.text())
        self.assertIn("phi4", dlg.lbl_status.text())

    def test_detect_unavailable_shows_install_hint(self):
        def checker(base):
            return LocalAIStatus(available=False, base_url=base, error="connection refused")

        dlg = LocalAISettingsDialog(db=None, checker=checker)
        self.addCleanup(dlg.deleteLater)
        dlg._on_detect()
        self.assertIn("❌", dlg.lbl_status.text())
        self.assertIn("Ollama", dlg.lbl_status.text())

    def test_detect_connected_but_model_missing(self):
        def checker(base):
            return LocalAIStatus(available=True, base_url=base, models=["llama3:8b"])

        dlg = LocalAISettingsDialog(db=None, checker=checker)
        self.addCleanup(dlg.deleteLater)
        dlg.edt_model.setText("phi4")
        dlg._on_detect()
        self.assertIn("⚠", dlg.lbl_status.text())
        self.assertIn("ollama pull phi4", dlg.lbl_status.text())

    def test_accept_saves_config(self):
        from costflow.db import open_db
        from costflow.services.local_ai import load_config

        db = open_db(":memory:")
        dlg = LocalAISettingsDialog(db=db, checker=lambda b: LocalAIStatus(True, b, []))
        self.addCleanup(dlg.deleteLater)
        dlg.edt_base_url.setText("http://host:9999")
        dlg.edt_model.setText("phi4-mini")
        dlg.chk_enabled.setChecked(True)
        dlg.accept()
        cfg = load_config(db)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["base_url"], "http://host:9999")
        self.assertEqual(cfg["model"], "phi4-mini")


if __name__ == "__main__":
    unittest.main()
