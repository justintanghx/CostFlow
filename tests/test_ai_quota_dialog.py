from __future__ import annotations

import pytest

from costflow.services.i18n import t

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
