from __future__ import annotations

import pytest

from costflow.services.i18n import current_language, set_language, t

pytestmark = pytest.mark.ui


class _FakeClient:
    def __init__(self):
        self.set_calls: list[tuple] = []

    def admin_get_quota(self, uid):
        return {
            "daily_limit": 10,
            "monthly_limit": None,
            "daily_used": 3,
            "monthly_used": 20,
            "default_daily": 50,
            "default_monthly": 500,
        }

    def admin_set_quota(self, uid, daily, monthly):
        self.set_calls.append((uid, daily, monthly))
        return {"ok": True}


def test_quota_dialog_loads(qapp):
    from costflow.views.ai_quota_dialog import AiQuotaDialog

    dlg = AiQuotaDialog(_FakeClient(), "u1", "Zhang San")
    assert "3" in dlg._usage_label.text()
    assert "20" in dlg._usage_label.text()
    assert not dlg._daily_default.isChecked()
    assert dlg._daily_spin.value() == 10
    assert dlg._monthly_default.isChecked()
    assert "50" in dlg._hint.text()


def test_quota_dialog_save(qapp):
    from costflow.views.ai_quota_dialog import AiQuotaDialog

    client = _FakeClient()
    dlg = AiQuotaDialog(client, "u1", "Zhang San")
    dlg._daily_default.setChecked(False)
    dlg._daily_spin.setValue(5)
    dlg._monthly_default.setChecked(True)
    dlg._on_save()
    assert client.set_calls == [("u1", 5, None)]


def test_quota_dialog_no_client(qapp):
    from costflow.views.ai_quota_dialog import AiQuotaDialog

    dlg = AiQuotaDialog(None, "u1", "Zhang San")
    assert dlg._usage_label.text() == t("dlg.ai_quota.no_client")


def test_quota_dialog_unknown_error_is_sanitized_and_bilingual(monkeypatch):
    previous_language = current_language()
    from costflow.views.ai_quota_dialog import AiQuotaDialog

    monkeypatch.setattr(
        "costflow.services.error_guard.log_exception",
        lambda _exc, context="": "error.log",
    )
    try:
        for language, marker in (("zh", "诊断编号"), ("en", "diagnostics id")):
            set_language(language)
            message = AiQuotaDialog._friendly_err(RuntimeError("secret backend detail"))
            rendered = message.lower() if language == "en" else message
            assert marker in rendered
            assert "secret backend detail" not in message
    finally:
        set_language(previous_language)


def test_quota_dialog_load_failure_uses_load_copy(qapp, monkeypatch, request):
    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.ai_quota_dialog import AiQuotaDialog

    class _FailingClient:
        def admin_get_quota(self, _user_id):
            raise RuntimeError("raw quota load detail")

    monkeypatch.setattr(
        "costflow.services.error_guard.log_exception",
        lambda _exc, context="": "error.log",
    )
    set_language("zh")
    dlg = AiQuotaDialog(_FailingClient(), "u1", "Test")
    assert "无法加载 AI 额度" in dlg._usage_label.text()
    assert "raw quota load detail" not in dlg._usage_label.text()
