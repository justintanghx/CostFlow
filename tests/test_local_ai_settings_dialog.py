"""大改造III F: 本地 AI 设置对话框 构建冒烟(offscreen Qt, db=None)。读小票已改全自动、无开关。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.local_ai import LocalAIStatus
from costflow.views.local_ai_settings_dialog import LocalAISettingsDialog

_app = QApplication.instance() or QApplication([])


def _fake_checker(base, **_kw):
    return LocalAIStatus(available=False, base_url=base, models=[], error="smoke")


class LocalAISettingsDialogSmoke(unittest.TestCase):
    def test_builds_ollama_config_no_vision_controls(self):
        dlg = LocalAISettingsDialog(None, db=None, checker=_fake_checker)
        self.addCleanup(dlg.deleteLater)
        # 读小票改全自动 → 不再有云视觉开关 / 智谱 Key 控件
        self.assertFalse(hasattr(dlg, "chk_cloud_vision"))
        self.assertFalse(hasattr(dlg, "edt_zhipu_key"))
        # 本地 AI(Ollama)配置仍正常
        cfg = dlg.config()
        self.assertIn("base_url", cfg)
        self.assertIn("model", cfg)


if __name__ == "__main__":
    unittest.main()
