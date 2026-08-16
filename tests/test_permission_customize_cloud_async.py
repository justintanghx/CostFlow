"""Cloud permission customization stays responsive and session-bound."""

from __future__ import annotations

import threading
import time

from PyQt6.QtWidgets import QDialog, QMessageBox

from costflow.views import user_management_dialog
from costflow.views.user_management_dialog import PermissionCustomizeDialog


class _PermissionClient:
    def __init__(self) -> None:
        self.user_id = "admin-1"
        self.session = "session-a"
        self.ready = True
        self.call_threads: list[tuple[str, int]] = []
        self.save_payload: dict | None = None
        self.save_entered = threading.Event()
        self.save_release = threading.Event()
        self.save_error: Exception | None = None

    def current_user_id(self) -> str:
        return self.user_id

    def session_id(self) -> str:
        return self.session

    @property
    def is_session_ready(self) -> bool:
        return self.ready

    def admin_list_permission_rules(self, user_id: str) -> list[dict]:
        self.call_threads.append(("rules", threading.get_ident()))
        assert user_id == "u9"
        return [
            {
                "action": "edit_scope",
                "effect": "allow",
                "scope_type": "project",
                "scope_value": "p1",
            },
            {
                "action": "import_source_data",
                "effect": "deny",
                "scope_type": "global",
                "scope_value": "",
            },
        ]

    def admin_replace_permission_profile(self, user_id: str, **payload):
        self.call_threads.append(("save", threading.get_ident()))
        self.save_payload = {"user_id": user_id, **payload}
        self.save_entered.set()
        self.save_release.wait(timeout=3)
        if self.save_error is not None:
            raise self.save_error
        return {"ok": True}


def test_cloud_permission_load_and_save_run_off_qt_thread(
    qtbot,
    monkeypatch,
) -> None:
    ui_thread = threading.get_ident()
    load_entered = threading.Event()
    load_release = threading.Event()
    client = _PermissionClient()

    def load_reference(_db, _client):
        client.call_threads.append(("reference", threading.get_ident()))
        load_entered.set()
        load_release.wait(timeout=3)
        return [("p1", "Project One")], ["type-a"]

    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        load_reference,
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)

    assert load_entered.wait(timeout=1)
    assert dlg.btn_save.isEnabled() is False
    assert dlg._scope_box.isEnabled() is False
    assert dlg.lbl_status.text()
    load_release.set()
    qtbot.waitUntil(lambda: dlg._cloud_loaded, timeout=3000)

    assert dlg.btn_save.isEnabled() is True
    assert dlg.lst_projects.count() == 1
    assert dlg.lst_projects.item(0).checkState().name == "Checked"
    assert dlg._import_checks["import_source_data"].isChecked() is False

    dlg._save()
    assert client.save_entered.wait(timeout=1)
    assert dlg.btn_save.isEnabled() is False
    assert dlg._scope_box.isEnabled() is False
    client.save_release.set()
    qtbot.waitUntil(
        lambda: dlg.result() == QDialog.DialogCode.Accepted,
        timeout=3000,
    )

    assert {name for name, _thread in client.call_threads} == {
        "reference",
        "rules",
        "save",
    }
    assert all(thread_id != ui_thread for _name, thread_id in client.call_threads)
    assert client.save_payload == {
        "user_id": "u9",
        "edit_scope_project_ids": ["p1"],
        "edit_scope_project_types": [],
        "import_denies": ["import_source_data"],
    }


def test_cloud_permission_load_rejects_stale_session_result(
    qtbot,
    monkeypatch,
) -> None:
    load_entered = threading.Event()
    load_release = threading.Event()
    client = _PermissionClient()

    def load_reference(_db, _client):
        load_entered.set()
        load_release.wait(timeout=3)
        return [("p1", "Project One")], ["type-a"]

    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        load_reference,
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)

    assert load_entered.wait(timeout=1)
    client.session = "session-b"
    load_release.set()
    qtbot.waitUntil(lambda: dlg._load_worker is None, timeout=3000)

    assert dlg._cloud_loaded is False
    assert dlg.lst_projects.count() == 0
    assert dlg.btn_save.isEnabled() is False
    assert "会话" in dlg.lbl_status.text() or "session" in dlg.lbl_status.text().lower()
    dlg.reject()


def test_cloud_permission_load_failure_is_visible_and_fail_closed(
    qtbot,
    monkeypatch,
) -> None:
    client = _PermissionClient()

    def fail_reference(_db, _client):
        raise RuntimeError("load-boom")

    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        fail_reference,
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg._load_worker is None, timeout=3000)

    assert "load-boom" not in dlg.lbl_status.text()
    assert "诊断编号" in dlg.lbl_status.text() or "diagnostics ID" in dlg.lbl_status.text()
    assert dlg.btn_save.isEnabled() is False
    assert dlg._scope_box.isEnabled() is False
    assert client.call_threads == []
    dlg.reject()


def test_cloud_permission_save_failure_is_visible_and_retryable(
    qtbot,
    monkeypatch,
) -> None:
    client = _PermissionClient()
    client.save_error = RuntimeError("save-boom")
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        lambda _db, _client: ([("p1", "Project One")], ["type-a"]),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, text: warnings.append((str(title), str(text)))),
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg._cloud_loaded, timeout=3000)

    dlg._save()
    assert client.save_entered.wait(timeout=1)
    client.save_release.set()
    qtbot.waitUntil(lambda: dlg._save_worker is None, timeout=3000)

    assert dlg.result() != QDialog.DialogCode.Accepted
    assert "save-boom" not in dlg.lbl_status.text()
    assert "诊断编号" in dlg.lbl_status.text() or "diagnostics ID" in dlg.lbl_status.text()
    assert dlg.btn_save.isEnabled() is True
    assert dlg._scope_box.isEnabled() is True
    assert warnings and "save-boom" not in warnings[0][1]
    assert "诊断编号" in warnings[0][1] or "diagnostics ID" in warnings[0][1]
    dlg.reject()


def test_cloud_permission_save_rejects_result_from_changed_session(
    qtbot,
    monkeypatch,
) -> None:
    client = _PermissionClient()
    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        lambda _db, _client: ([("p1", "Project One")], ["type-a"]),
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg._cloud_loaded, timeout=3000)

    dlg._save()
    assert client.save_entered.wait(timeout=1)
    client.session = "session-b"
    client.save_release.set()
    qtbot.waitUntil(lambda: dlg._save_worker is None, timeout=3000)

    assert dlg.result() != QDialog.DialogCode.Accepted
    assert dlg._cloud_loaded is False
    assert dlg.btn_save.isEnabled() is False
    assert "会话" in dlg.lbl_status.text() or "session" in dlg.lbl_status.text().lower()
    dlg.reject()


def test_cloud_permission_save_rejects_session_changed_after_load(
    qtbot,
    monkeypatch,
) -> None:
    client = _PermissionClient()
    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        lambda _db, _client: ([("p1", "Project One")], ["type-a"]),
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg._cloud_loaded, timeout=3000)

    client.session = "session-b"
    dlg._save()

    assert not client.save_entered.is_set()
    assert dlg._cloud_loaded is False
    assert dlg.btn_save.isEnabled() is False
    assert "会话" in dlg.lbl_status.text() or "session" in dlg.lbl_status.text().lower()
    dlg.reject()


def test_detached_permission_load_worker_is_drained_on_application_shutdown(
    qtbot,
    monkeypatch,
) -> None:
    load_entered = threading.Event()
    load_release = threading.Event()
    client = _PermissionClient()

    def load_reference(_db, _client):
        load_entered.set()
        load_release.wait(timeout=3)
        return [("p1", "Project One")], ["type-a"]

    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        load_reference,
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)
    assert load_entered.wait(timeout=1)

    dlg.reject()
    assert user_management_dialog._DETACHED_PERMISSION_WORKERS
    threading.Thread(
        target=lambda: (time.sleep(0.05), load_release.set()),
        daemon=True,
    ).start()

    assert user_management_dialog.drain_detached_permission_workers(wait_ms=1000)
    assert not user_management_dialog._DETACHED_PERMISSION_WORKERS


def test_detached_permission_save_worker_is_drained_on_application_shutdown(
    qtbot,
    monkeypatch,
) -> None:
    client = _PermissionClient()
    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        lambda _db, _client: ([("p1", "Project One")], ["type-a"]),
    )
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        object(),
        permission_client=client,
        role="editor",
    )
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg._cloud_loaded, timeout=3000)
    dlg._save()
    assert client.save_entered.wait(timeout=1)

    dlg.reject()
    assert user_management_dialog._DETACHED_PERMISSION_WORKERS
    threading.Thread(
        target=lambda: (time.sleep(0.05), client.save_release.set()),
        daemon=True,
    ).start()

    assert user_management_dialog.drain_detached_permission_workers(wait_ms=1000)
    assert not user_management_dialog._DETACHED_PERMISSION_WORKERS
