"""大改造III F-M1: 本地 AI 设置对话框 + AI 对话框 dock(offscreen 冒烟, checker/provider 注入)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.local_ai import LocalAIStatus
from costflow.views.ai_chat_dock import AIChatDock, ChatWorker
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


class AIChatDockTest(unittest.TestCase):
    def test_send_emits_and_logs(self):
        dock = AIChatDock()
        self.addCleanup(dock.deleteLater)
        asked = []
        dock.question_asked.connect(asked.append)
        dock._input.setText("动态成本超预算的科目？")
        dock._on_send()
        self.assertEqual(asked, ["动态成本超预算的科目？"])
        self.assertEqual(dock._input.text(), "")
        self.assertIn("动态成本超预算", dock._log.toPlainText())

    def test_busy_blocks_send(self):
        dock = AIChatDock()
        self.addCleanup(dock.deleteLater)
        dock.set_busy(True)
        asked = []
        dock.question_asked.connect(asked.append)
        dock._input.setText("x")
        dock._on_send()
        self.assertEqual(asked, [])  # busy → 不发

    def test_append_methods_html_escaped(self):
        dock = AIChatDock()
        self.addCleanup(dock.deleteLater)
        dock.append_assistant("a < b & c")
        self.assertIn("a < b & c", dock._log.toPlainText())

    def test_chat_worker_runs_fn_and_emits(self):
        worker = ChatWorker(lambda: "答案")
        got = []
        worker.answered.connect(got.append)
        worker.run()  # 同步跑 run(), 不起线程
        self.assertEqual(got, ["答案"])

    def test_chat_worker_swallows_exception(self):
        def boom():
            raise RuntimeError("x")

        worker = ChatWorker(boom)
        got = []
        worker.answered.connect(got.append)
        worker.run()
        self.assertTrue(got and "失败" in got[0])


if __name__ == "__main__":
    unittest.main()
