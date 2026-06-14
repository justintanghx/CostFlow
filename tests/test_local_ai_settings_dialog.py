"""大改造III F: 本地 AI 设置对话框 —— 含"云视觉读小票"段 的构建冒烟(offscreen Qt, db=None)。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.services.local_ai import LocalAIStatus
from costflow.views.local_ai_settings_dialog import LocalAISettingsDialog

_app = QApplication.instance() or QApplication([])


def _fake_checker(base, **_kw):
    return LocalAIStatus(available=False, base_url=base, models=[], error="smoke")


class LocalAISettingsDialogSmoke(unittest.TestCase):
    def test_builds_with_cloud_vision_section(self):
        dlg = LocalAISettingsDialog(None, db=None, checker=_fake_checker)
        self.addCleanup(dlg.deleteLater)
        # 新增的"云视觉读小票"控件都在
        self.assertTrue(hasattr(dlg, "chk_cloud_vision"))
        self.assertTrue(hasattr(dlg, "edt_zhipu_key"))
        # db=None → 云视觉来源 off → 不勾
        self.assertFalse(dlg.chk_cloud_vision.isChecked())
        # 本地 AI 配置仍正常返回(没被新段破坏)
        cfg = dlg.config()
        self.assertIn("base_url", cfg)
        self.assertIn("model", cfg)


if __name__ == "__main__":
    unittest.main()
