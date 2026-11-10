"""超管「AI 设置」面板 (AI额度批 M3c) —— 用假 GatewayClient 固化: 载入回填 + 保存调对端点 + key 只回打码。"""

from __future__ import annotations

import re

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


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


def test_dialog_populates_from_config(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    dlg = AiGatewayAdminDialog(_FakeClient())
    # vision 用 config 覆盖; chat/translate 落到 env 默认。
    assert dlg._provider_edits["vision"].text() == "qwen,glm"
    assert dlg._model_edits["vision"].text() == "qwen-vl-max"
    assert dlg._provider_edits["chat"].text() == "deepseek,glm"
    assert "translate" not in dlg._provider_edits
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


def test_custom_provider_shows_up(qapp):
    """自定义供应商(配了 base_url / 设了 key)也铺出来 → 不被锁死在内置 3 家。"""
    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    class C(_FakeClient):
        def admin_get_config(self):
            return {
                "config": {"kimi_base_url": "https://api.moonshot.cn/v1/chat/completions"},
                "env_defaults": {
                    "vision_providers": ["glm"],
                    "chat_providers": ["deepseek"],
                },
            }

        def admin_key_status(self):
            return {"providers": {"kimi": "****zzzz"}}

    dlg = AiGatewayAdminDialog(C())
    assert "kimi" in dlg._key_status  # 自定义供应商出现
    assert "****zzzz" in dlg._key_status["kimi"].text()
    # 内置三家仍在(方便)。
    assert {"glm", "qwen", "deepseek"} <= set(dlg._key_status)


def test_add_provider_saves_base_url_and_key(qapp, monkeypatch):
    """＋添加供应商: 填 代号+接口地址+key → 存 runtime_config base_url + provider_secrets key。"""
    from PyQt6.QtWidgets import QInputDialog

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    answers = iter(
        [("kimi", True), ("https://api.moonshot.cn/v1/chat/completions", True), ("sk-k", True)]
    )
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: next(answers)))
    c = _FakeClient()
    dlg = AiGatewayAdminDialog(c)
    dlg._on_add_provider()
    assert ("kimi_base_url", "https://api.moonshot.cn/v1/chat/completions") in c.config_sets
    assert ("kimi", "sk-k") in c.key_sets


def test_gateway_action_prompts_are_english_in_english_mode(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    prompts: list[tuple[str, str]] = []
    infos: list[tuple[str, str]] = []
    answers = iter(
        [("kimi", True), ("https://api.moonshot.cn/v1/chat/completions", True), ("sk-k", True)]
    )

    def _fake_get_text(_parent, title, label, *_args, **_kwargs):
        prompts.append((title, label))
        return next(answers)

    monkeypatch.setattr(QInputDialog, "getText", staticmethod(_fake_get_text))
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )

    c = _FakeClient()
    set_language("en")
    try:
        dlg = AiGatewayAdminDialog(c)
        dlg._on_add_provider()

        monkeypatch.setattr(
            QInputDialog,
            "getText",
            staticmethod(
                lambda _parent, title, label, *_args, **_kwargs: (
                    prompts.append((title, label)) or ("sk-secret", True)
                )
            ),
        )
        dlg._on_set_key("glm", "Zhipu GLM")
    finally:
        set_language(previous_language)

    assert prompts, "expected prompt capture for add provider / set key"
    assert infos, "expected information message capture for add provider / set key"
    for title, label in prompts:
        assert not CJK_RE.search(title), f"prompt title still contains Chinese: {title!r}"
        assert not CJK_RE.search(label), f"prompt label still contains Chinese: {label!r}"
    for title, text in infos:
        assert not CJK_RE.search(title), f"info title still contains Chinese: {title!r}"
        assert not CJK_RE.search(text), f"info text still contains Chinese: {text!r}"


def test_no_client_does_not_crash(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    dlg = AiGatewayAdminDialog(None)  # 没网关/没登录 → 友好提示, 不崩
    assert "未连接" in dlg._default_label.text()


def test_unknown_gateway_error_is_sanitized(monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    monkeypatch.setattr(
        "costflow.services.error_guard.log_exception",
        lambda _exc, context="": "error.log",
    )
    message = AiGatewayAdminDialog._friendly_err(RuntimeError("secret gateway detail"))
    assert "诊断编号" in message
    assert "secret gateway detail" not in message


def test_key_and_quota_load_failures_are_not_reported_as_missing_or_blank(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

    class _FailingReadClient(_FakeClient):
        def admin_key_status(self):
            raise RuntimeError("raw key-status sentinel")

        def admin_list_quota(self):
            raise RuntimeError("raw quota sentinel")

    monkeypatch.setattr(
        "costflow.services.error_guard.log_exception",
        lambda _exc, context="": "error.log",
    )
    set_language("zh")
    dlg = AiGatewayAdminDialog(_FailingReadClient())
    assert dlg._key_status
    assert all("未设置" not in label.text() for label in dlg._key_status.values())
    assert all("无法确认密钥状态" in label.text() for label in dlg._key_status.values())
    assert all("raw key-status sentinel" not in label.text() for label in dlg._key_status.values())
    assert "无法加载默认 AI 额度" in dlg._default_label.text()
    assert "raw quota sentinel" not in dlg._default_label.text()
