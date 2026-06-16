"""每用户「AI 额度」对话框 (M3b) —— 载入回填(默认/限值) + 保存调 admin_set_quota(None=默认)。"""

from __future__ import annotations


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

    dlg = AiQuotaDialog(_FakeClient(), "u1", "张三")
    assert "3" in dlg._usage_label.text()
    assert "20" in dlg._usage_label.text()
    # daily_limit=10 → 不勾默认, 数值 10。
    assert not dlg._daily_default.isChecked()
    assert dlg._daily_spin.value() == 10
    # monthly_limit=None → 勾「用全员默认」。
    assert dlg._monthly_default.isChecked()
    # 提示带全员默认值。
    assert "50" in dlg._hint.text()


def test_quota_dialog_save(qapp):
    from costflow.views.ai_quota_dialog import AiQuotaDialog

    c = _FakeClient()
    dlg = AiQuotaDialog(c, "u1", "张三")
    dlg._daily_default.setChecked(False)
    dlg._daily_spin.setValue(5)
    dlg._monthly_default.setChecked(True)  # 用默认 → None
    dlg._on_save()
    assert c.set_calls == [("u1", 5, None)]


def test_quota_dialog_no_client(qapp):
    from costflow.views.ai_quota_dialog import AiQuotaDialog

    dlg = AiQuotaDialog(None, "u1", "张三")
    assert "未连接" in dlg._usage_label.text()
