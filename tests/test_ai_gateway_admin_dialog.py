"""超管「AI 设置」面板 (AI额度批 M3c) —— 用假 GatewayClient 固化: 载入回填 + 保存调对端点 + key 只回打码。"""

from __future__ import annotations


class _FakeClient:
    def __init__(self):
        self.config_sets: list[tuple[str, str]] = []
        self.key_sets: list[tuple[str, str]] = []

    def admin_get_config(self):
        return {
            "config": {"vision_providers": "qwen,glm", "vision_qwen_model": "qwen-vl-max"},
            "env_defaults": {
                "vision_providers": ["glm", "qwen"],
                "chat_providers": ["deepseek", "glm"],
                "translate_providers": ["tencent", "glm"],
            },
        }

    def admin_key_status(self):
        return {"providers": {"glm": "****1234"}}

    def admin_list_quota(self):
        return {"defaults": {"daily": 50, "monthly": 500, "tasks": ["vision", "chat"]}}

    def admin_set_config(self, key, value):
        self.config_sets.append((key, value))
        return {"ok": True}

    def admin_set_key(self, provider, api_key):
        self.key_sets.append((provider, api_key))
        return {"ok": True}


def test_dialog_populates_from_config(qapp):
    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    dlg = AiGatewayAdminDialog(_FakeClient())
    # vision 用 config 覆盖; chat/translate 落到 env 默认。
    assert dlg._provider_edits["vision"].text() == "qwen,glm"
    assert dlg._model_edits["vision"].text() == "qwen-vl-max"
    assert dlg._provider_edits["chat"].text() == "deepseek,glm"
    assert dlg._provider_edits["translate"].text() == "tencent,glm"
    # key 只显打码; 未设的显「未设置」。
    assert "****1234" in dlg._key_status["glm"].text()
    assert dlg._key_status["qwen"].text() == "未设置"
    # 默认额度提示。
    assert "50" in dlg._default_label.text()
    assert "500" in dlg._default_label.text()


def test_save_config_calls_set_config(qapp):
    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    c = _FakeClient()
    dlg = AiGatewayAdminDialog(c)
    dlg._provider_edits["chat"].setText("glm,deepseek")
    dlg._model_edits["chat"].setText("glm-4-flash")
    dlg._on_save_config()
    assert ("chat_providers", "glm,deepseek") in c.config_sets
    assert ("chat_glm_model", "glm-4-flash") in c.config_sets


def test_set_key_calls_set_key(qapp, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("sk-secret", True)))
    c = _FakeClient()
    dlg = AiGatewayAdminDialog(c)
    dlg._on_set_key("glm", "智谱 GLM")
    assert ("glm", "sk-secret") in c.key_sets  # key 经端点送服务器(明文不入本地/不回显)


def test_no_client_does_not_crash(qapp):
    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    dlg = AiGatewayAdminDialog(None)  # 没网关/没登录 → 友好提示, 不崩
    assert "未连接" in dlg._default_label.text()
