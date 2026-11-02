"""Phase 2 用户管理 — client admin API + management window.

The privileged work lives on the server-side admin helper (admin_service/); the
client only sends the admin's own login token. These tests mock the HTTP layer so
no network/server is needed, and guard that:
  * the master key is never sent (only the caller's Bearer token),
  * offline sessions are refused with a clear message,
  * server error details surface to the user,
  * the management window renders the returned accounts.
"""

from __future__ import annotations

import ssl
import time

import httpx
import pytest

from costflow.db import open_db
from costflow.services.cloud import DEFAULT_ADMIN_API_URL, CloudClient


class _FakeResp:
    def __init__(self, status, data=None, text=""):
        self.status_code = status
        self._data = data if data is not None else {}
        self.text = text

    def json(self):
        return self._data


class _FakeHttpx:
    """Records the single request and replays a canned response."""

    last = {}

    def __init__(self, response, **kwargs):
        self._response = response
        _FakeHttpx.last["init"] = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def request(self, method, url, headers=None, json=None):
        _FakeHttpx.last.update(method=method, url=url, headers=headers or {}, json=json)
        return self._response


def _client_with_token(tmp_path, token="tok-123"):
    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("https://x", "anon")

    class _Sess:
        access_token = token

    class _Auth:
        def get_session(self):
            return _Sess() if token else None

    class _Fake:
        auth = _Auth()

    client._client = _Fake()
    if token:
        # Admin/session calls are available only after the server heartbeat has
        # published the authenticated identity and scope.
        client._business_access_token = token
        client._user_id = "u1"
        client._user_email = "admin@costflow.local"
        client._username = "admin"
        client._user_role = "super_admin"
        client._org_id = "org1"
        client._project_ids = ("p1",)
        client._session_ready = True
    return client, db


def _patch_httpx(monkeypatch, response):
    monkeypatch.setattr(httpx, "Client", lambda **kw: _FakeHttpx(response, **kw))


def test_admin_api_url_defaults_to_embedded(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    assert client.admin_api_url() == DEFAULT_ADMIN_API_URL.rstrip("/")
    db.close()


def test_admin_api_url_ignores_stale_local_production_override(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client._save_setting("cloud.admin_api_url", "https://124.223.205.189:8443/admin-api")

    assert client.admin_api_url() == DEFAULT_ADMIN_API_URL.rstrip("/")
    db.close()


def test_admin_api_url_allows_only_explicit_dev_test_injection(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db, admin_api_url="https://admin.test.invalid")

    assert client.admin_api_url() == "https://admin.test.invalid"
    db.close()


def test_admin_list_users_sends_caller_token_not_master_key(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)
    _patch_httpx(monkeypatch, _FakeResp(200, {"users": [{"username": "a"}, {"username": "b"}]}))

    users = client.admin_list_users()
    assert [u["username"] for u in users] == ["a", "b"]
    sent = _FakeHttpx.last
    assert sent["method"] == "GET"
    assert sent["url"].endswith("/admin/users")
    # Caller's own token, never the master key.
    assert sent["headers"]["Authorization"] == "Bearer tok-123"
    # Public TLS uses the system trust store with mandatory hostname verification.
    assert "verify" in sent["init"]
    assert isinstance(sent["init"]["verify"], ssl.SSLContext)
    assert sent["init"]["verify"].check_hostname is True
    assert sent["init"]["verify"].verify_mode == ssl.CERT_REQUIRED
    db.close()


def test_admin_create_user_payload(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)
    _patch_httpx(monkeypatch, _FakeResp(201, {"user_id": "u1", "username": "zhangsan"}))

    out = client.admin_create_user(
        "zhangsan", "secret6", display_name="张三", department="工程", role="editor"
    )
    assert out["username"] == "zhangsan"
    body = _FakeHttpx.last["json"]
    assert body == {
        "username": "zhangsan",
        "password": "secret6",
        "display_name": "张三",
        "department": "工程",
        "role": "editor",
    }
    assert _FakeHttpx.last["url"].endswith("/admin/users")
    db.close()


def test_admin_reset_and_role_and_active_paths(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)

    _patch_httpx(monkeypatch, _FakeResp(200, {"ok": True}))
    client.admin_reset_password("u9", "newpass", access_token="aal2-token")
    assert _FakeHttpx.last["url"].endswith("/admin/users/u9/password")
    assert _FakeHttpx.last["json"] == {"new_password": "newpass"}
    assert _FakeHttpx.last["headers"]["Authorization"] == "Bearer aal2-token"

    client.admin_set_role("u9", "admin")
    assert _FakeHttpx.last["url"].endswith("/admin/users/u9/role")
    assert _FakeHttpx.last["json"] == {"role": "admin"}

    client.admin_set_active("u9", False)
    assert _FakeHttpx.last["url"].endswith("/admin/users/u9/active")
    assert _FakeHttpx.last["json"] == {"active": False}
    db.close()


def test_admin_permission_profile_paths(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)

    _patch_httpx(
        monkeypatch,
        _FakeResp(
            200,
            {
                "rules": [
                    {
                        "action": "edit_scope",
                        "effect": "allow",
                        "scope_type": "project",
                        "scope_value": "p1",
                    }
                ]
            },
        ),
    )
    rules = client.admin_list_permission_rules("u9")
    assert rules[0]["scope_value"] == "p1"
    assert _FakeHttpx.last["url"].endswith("/admin/users/u9/permission-rules")
    assert _FakeHttpx.last["headers"]["Authorization"] == "Bearer tok-123"

    _patch_httpx(monkeypatch, _FakeResp(200, {"ok": True}))
    client.admin_replace_permission_profile(
        "u9",
        edit_scope_project_ids=["p1"],
        edit_scope_project_types=["type-a"],
        import_denies=["import_source_data"],
    )
    assert _FakeHttpx.last["url"].endswith("/admin/users/u9/permission-profile")
    assert _FakeHttpx.last["json"] == {
        "edit_scope_project_ids": ["p1"],
        "edit_scope_project_types": ["type-a"],
        "import_denies": ["import_source_data"],
    }
    db.close()


def test_admin_request_refuses_when_offline(tmp_path):
    """No live session (offline 'remember me' launch) → clear, not a crash."""
    client, db = _client_with_token(tmp_path, token="")  # get_session() → None
    with pytest.raises(RuntimeError, match="在线登录"):
        client.admin_list_users()
    db.close()


def test_admin_request_surfaces_server_error_detail(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)
    _patch_httpx(monkeypatch, _FakeResp(403, {"detail": "需要管理员权限"}))
    with pytest.raises(RuntimeError, match="需要管理员权限"):
        client.admin_list_users()
    db.close()


def test_user_management_dialog_renders_rows(qapp, tmp_path, request):
    from costflow.services.i18n import current_language, set_language
    from costflow.views.user_management_dialog import UserManagementDialog, role_label

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    assert role_label("super_admin") == "超级管理员"
    assert role_label("editor") == "编辑者"

    class _FakeClient:
        is_configured = True

        def admin_list_users(self):
            return [
                {"username": "bob", "display_name": "Bob", "role": "editor", "active": True},
                {"username": "amy", "display_name": "Amy", "role": "admin", "active": False},
            ]

    dlg = UserManagementDialog(_FakeClient())
    try:
        assert dlg.table.rowCount() == 2
        # Sorted by username: amy then bob.
        assert dlg.table.item(0, 0).text() == "amy"
        assert dlg.table.item(0, 3).text() == "管理员(旧)"
        assert dlg.table.item(0, 4).text() == "已停用"
        assert dlg.table.item(1, 0).text() == "bob"
    finally:
        dlg.close()


def test_permission_customize_dialog_uses_cloud_admin_api(qapp, tmp_path, monkeypatch):
    from costflow.db import open_db
    from costflow.views import user_management_dialog
    from costflow.views.user_management_dialog import PermissionCustomizeDialog

    db = open_db(str(tmp_path / "t.db"))
    monkeypatch.setattr(
        user_management_dialog,
        "_cloud_permission_reference",
        lambda _db, _client: ([("p1", "Project One")], ["type-a"]),
    )

    class _PermissionClient:
        def __init__(self):
            self.replaced = None

        def admin_list_permission_rules(self, user_id):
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

        def admin_replace_permission_profile(self, user_id, **payload):
            self.replaced = {"user_id": user_id, **payload}

    permission_client = _PermissionClient()
    dlg = PermissionCustomizeDialog(
        "u9",
        "tester",
        db,
        permission_client=permission_client,
        role="editor",
    )
    try:
        deadline = time.monotonic() + 3.0
        while not dlg._cloud_loaded and time.monotonic() < deadline:
            qapp.processEvents()
        assert dlg._cloud_loaded is True
        assert dlg.lst_projects.item(0).checkState().name == "Checked"
        assert dlg._import_checks["import_source_data"].isChecked() is False
        dlg._save()
        deadline = time.monotonic() + 3.0
        while permission_client.replaced is None and time.monotonic() < deadline:
            qapp.processEvents()
        qapp.processEvents()
        assert permission_client.replaced == {
            "user_id": "u9",
            "edit_scope_project_ids": ["p1"],
            "edit_scope_project_types": [],
            "import_denies": ["import_source_data"],
        }
    finally:
        dlg.close()
        db.close()


def test_cloud_permission_reference_uses_validated_api_without_sqlite_business_reads(
    tmp_path, monkeypatch
):
    from costflow.db import open_db
    from costflow.project_map import Project, ProjectIndex, VendorIndex
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView
    from costflow.views.user_management_dialog import _cloud_permission_reference

    db = open_db(str(tmp_path / "t.db"))
    db.enable_cloud_authority_write_guard()
    monkeypatch.setattr(
        read_models,
        "load_master_indexes_for_desktop",
        lambda _db, _client: read_models.MasterIndexReadResult(
            projects=ProjectIndex([Project("p1", "Project One")]),
            vendors=VendorIndex([]),
            source="api_live",
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda _db, _client: read_models.ReadModelViewResult(
            view=PresentedView(
                view_key="project_info",
                rows=(
                    PresentedRow(
                        row_key="p1",
                        section="confirmed",
                        values={"project_id": "p1", "project_type": "type-a"},
                        lineage={},
                    ),
                ),
                hidden_columns=(),
                custom_columns=(),
            ),
            source="api_live",
        ),
    )
    try:
        assert _cloud_permission_reference(db, object()) == (
            [("p1", "Project One")],
            ["type-a"],
        )
        counters = db.cloud_authority_runtime_counters()
        assert counters["shared_business_reads"] == 0
        assert counters["shared_business_writes"] == 0
    finally:
        db.close()


# --- account requests (注册申请) -------------------------------------------


def test_submit_account_request_is_disabled_for_phase9a(tmp_path, monkeypatch):
    """Phase 9A allows only administrator-created accounts."""
    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)  # never logged in
    _FakeHttpx.last = {}
    _patch_httpx(monkeypatch, _FakeResp(201, {"ok": True}))

    with pytest.raises(RuntimeError, match="disabled for Phase 9A"):
        client.submit_account_request(
            "zhangsan", display_name="张三", department="工程", note="新同事"
        )
    assert "method" not in _FakeHttpx.last
    db.close()


def test_submit_account_request_rejects_empty_username(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    assert client.submit_account_request("  ") is False
    db.close()


def test_admin_list_and_decide_requests(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)

    _patch_httpx(monkeypatch, _FakeResp(200, {"requests": [{"id": "r1", "username": "amy"}]}))
    reqs = client.admin_list_account_requests()
    assert reqs[0]["username"] == "amy"
    assert _FakeHttpx.last["url"].endswith("/account-requests")
    assert _FakeHttpx.last["headers"]["Authorization"] == "Bearer tok-123"

    _patch_httpx(monkeypatch, _FakeResp(200, {"ok": True}))
    client.admin_approve_request("r1", "initpass", role="editor")
    assert _FakeHttpx.last["url"].endswith("/account-requests/r1/approve")
    assert _FakeHttpx.last["json"] == {"password": "initpass", "role": "editor"}

    client.admin_reject_request("r1")
    assert _FakeHttpx.last["url"].endswith("/account-requests/r1/reject")
    db.close()


def test_account_requests_dialog_renders(qapp):
    from costflow.views.user_management_dialog import AccountRequestsDialog

    class _FakeClient:
        def admin_list_account_requests(self):
            return [
                {
                    "id": "r1",
                    "username": "amy",
                    "display_name": "Amy",
                    "department": "财务",
                    "note": "新人",
                    "created_at": "2026-06-14T10:00:00",
                },
            ]

    dlg = AccountRequestsDialog(_FakeClient())
    try:
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 0).text() == "amy"
        assert dlg.table.item(0, 2).text() == "财务"
    finally:
        dlg.close()


def test_admin_update_user_profile_path(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)
    _patch_httpx(monkeypatch, _FakeResp(200, {"user_id": "u1", "display_name": "张三"}))
    client.admin_update_user("u1", display_name="张三", department="工程", role="admin")
    assert _FakeHttpx.last["url"].endswith("/admin/users/u1/profile")
    assert _FakeHttpx.last["json"] == {
        "display_name": "张三",
        "department": "工程",
        "role": "admin",
    }
    db.close()


def test_edit_user_dialog_prefills_and_returns_values(qapp):
    from costflow.views.user_management_dialog import _EditUserDialog

    dlg = _EditUserDialog(
        {"username": "justin", "display_name": "", "department": "管理", "role": "super_admin"}
    )
    try:
        assert dlg.edt_department.text() == "管理"  # pre-filled from the user
        dlg.edt_display.setText("贾斯汀")
        v = dlg.values()
        assert v == {"display_name": "贾斯汀", "department": "管理", "role": "super_admin"}
    finally:
        dlg.close()


def test_user_management_password_dialogs_enforce_strong_policy(qapp):
    from PyQt6.QtWidgets import QDialog

    from costflow.views.user_management_dialog import (
        _ApproveRequestDialog,
        _CreateUserDialog,
        _PasswordDialog,
    )

    create = _CreateUserDialog()
    try:
        create.edt_username.setText("justin")
        create.edt_password.setText("newpass")
        create._validate()
        assert create.result() != QDialog.DialogCode.Accepted
        assert create.lbl_error.text()
    finally:
        create.close()

    create_ok = _CreateUserDialog()
    try:
        create_ok.edt_username.setText("justin")
        create_ok.edt_password.setText("NewPass1!")
        create_ok._validate()
        assert create_ok.result() == QDialog.DialogCode.Accepted
    finally:
        create_ok.close()

    reset = _PasswordDialog("justin")
    try:
        reset.edt_new.setText("newpass")
        reset.edt_confirm.setText("newpass")
        reset._validate()
        assert reset.result() != QDialog.DialogCode.Accepted
        assert reset.lbl_error.text()

        reset.edt_new.setText("NewPass1!")
        reset.edt_confirm.setText("NewPass1!")
        reset._validate()
        assert reset.result() != QDialog.DialogCode.Accepted
        assert "6" in reset.lbl_error.text()

        for invalid_code in ("123 456", "abc123456", "１２３４５６"):
            reset.edt_totp.setText(invalid_code)
            reset._validate()
            assert reset.result() != QDialog.DialogCode.Accepted
            assert "6" in reset.lbl_error.text()

        reset.edt_totp.setText("123456")
        reset._validate()
        assert reset.result() == QDialog.DialogCode.Accepted
        assert reset.totp_code() == "123456"
        reset.clear_secrets()
        assert reset.password() == ""
        assert reset.totp_code() == ""
    finally:
        reset.close()

    reset_cancel = _PasswordDialog("justin")
    try:
        reset_cancel.edt_new.setText("NewPass1!")
        reset_cancel.edt_confirm.setText("NewPass1!")
        reset_cancel.edt_totp.setText("123456")
        reset_cancel.reject()
        assert reset_cancel.password() == ""
        assert reset_cancel.totp_code() == ""
    finally:
        reset_cancel.close()

    approve = _ApproveRequestDialog("justin")
    try:
        approve.edt_password.setText("NewPass1!")
        approve._validate()
        assert approve.result() == QDialog.DialogCode.Accepted
    finally:
        approve.close()


def test_password_reset_worker_binds_aal2_token_and_clears_secrets(qapp):
    from costflow.workers.business_api_read_worker import ReadGenerationGuard
    from costflow.workers.permission_profile_worker import AdminPasswordResetWorker

    events = []

    class _Client:
        def mfa_verified_totp_factor_id(self):
            events.append("factor")
            return "factor-1"

        def mfa_verify_totp_code(self, factor_id, code):
            events.append(("verify", factor_id, code))
            return {"access_token": "aal2-token"}

        def admin_reset_password(self, user_id, new_password, *, access_token=None):
            events.append(("reset", user_id, new_password, access_token))
            return {"ok": True}

    guard = ReadGenerationGuard()
    generation = guard.begin()
    identity = ("client", "admin", "session", True)
    worker = AdminPasswordResetWorker(
        generation=generation,
        guard=guard,
        expected_session_identity=identity,
        current_session_identity=lambda: identity,
        client=_Client(),
        user_id="target-id",
        new_password="NewPass1!",
        totp_code="123456",
    )
    completed = []
    failed = []
    worker.completed.connect(lambda worker_generation, result: completed.append((worker_generation, result)))
    worker.failed.connect(lambda worker_generation, error: failed.append((worker_generation, error)))

    worker.run()

    assert events == [
        "factor",
        ("verify", "factor-1", "123456"),
        ("reset", "target-id", "NewPass1!", "aal2-token"),
    ]
    assert completed == [(generation, {"ok": True})]
    assert failed == []
    assert worker._new_password == ""
    assert worker._totp_code == ""


def test_admin_password_reset_runs_in_real_qthread_and_detaches_on_ui_thread(
    qapp, qtbot, monkeypatch
):
    import threading

    from PyQt6 import sip
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.user_management_dialog import UserManagementDialog

    main_thread_id = threading.get_ident()
    calls = []

    class _Client:
        current_user_id = "admin-id"
        session_id = "session-id"
        is_session_ready = True

        def admin_list_users(self):
            return []

        def mfa_verified_totp_factor_id(self):
            calls.append(("factor", threading.get_ident()))
            return "factor-1"

        def mfa_verify_totp_code(self, factor_id, code):
            calls.append(("verify", threading.get_ident(), factor_id, code))
            return {"access_token": "aal2-token"}

        def admin_reset_password(self, user_id, new_password, *, access_token=None):
            calls.append(
                (
                    "reset",
                    threading.get_ident(),
                    user_id,
                    new_password,
                    access_token,
                )
            )
            return {"ok": True}

    information_threads = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *_args, **_kwargs: information_threads.append(threading.get_ident()),
    )
    window = UserManagementDialog(_Client())
    qtbot.addWidget(window)

    window._start_admin_password_reset(
        {"user_id": "target-id", "username": "target-user"},
        "NewPass1!",
        "123456",
    )
    worker = window._reset_worker
    assert worker is not None
    assert not window.btn_reset.isEnabled()

    qtbot.waitUntil(
        lambda: window._reset_worker is None and sip.isdeleted(worker),
        timeout=5_000,
    )

    worker_thread_ids = {entry[1] for entry in calls}
    assert worker_thread_ids and main_thread_id not in worker_thread_ids
    assert information_threads == [main_thread_id]
    assert sip.isdeleted(worker)
    assert window.btn_reset.isEnabled()


def test_reset_password_dialog_clears_inputs_before_starting_worker(qapp, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QDialog

    from costflow.views import user_management_dialog as module

    events = []

    class _Dialog:
        def __init__(self, username, parent):
            assert username == "target-user"
            assert parent is window

        def exec(self):
            return QDialog.DialogCode.Accepted

        def password(self):
            return "NewPass1!"

        def totp_code(self):
            return "123456"

        def clear_secrets(self):
            events.append("cleared")

        def deleteLater(self):
            events.append("deleted")

    window = SimpleNamespace(
        _reset_worker=None,
        _selected=lambda: {"user_id": "target-id", "username": "target-user"},
        _start_admin_password_reset=lambda row, password, totp_code: events.append(
            ("started", dict(row), password, totp_code)
        ),
    )
    monkeypatch.setattr(module, "_PasswordDialog", _Dialog)

    module.UserManagementDialog._on_reset_password(window)

    assert events == [
        (
            "started",
            {"user_id": "target-id", "username": "target-user"},
            "NewPass1!",
            "123456",
        ),
        "cleared",
        "deleted",
    ]


# --- online sessions / device tracking (Phase 3) ---------------------------


def test_session_heartbeat_payload_and_machine_id_persists(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)
    _patch_httpx(
        monkeypatch,
        _FakeResp(200, {"ok": True, "others_online": 1, "other_devices": ["PC-2"]}),
    )
    r = client.session_heartbeat()
    assert r["others_online"] == 1 and r["other_devices"] == ["PC-2"]
    body = _FakeHttpx.last["json"]
    assert body["session_id"] and body["machine_id"] and body["device_name"]
    assert _FakeHttpx.last["url"].endswith("/sessions/heartbeat")
    assert _FakeHttpx.last["headers"]["Authorization"] == "Bearer tok-123"

    # machine_id is stable across a fresh client over the same DB.
    mid = client.machine_id()
    client2 = CloudClient(db)
    assert client2.machine_id() == mid
    db.close()


def test_session_end_list_and_force_offline(tmp_path, monkeypatch):
    client, db = _client_with_token(tmp_path)

    _patch_httpx(monkeypatch, _FakeResp(200, {"ok": True}))
    client.session_end()
    assert _FakeHttpx.last["url"].endswith("/sessions/end")
    assert "session_id" in _FakeHttpx.last["json"]

    _patch_httpx(monkeypatch, _FakeResp(200, {"sessions": [{"username": "a", "online": True}]}))
    rows = client.admin_list_sessions()
    assert rows[0]["online"] is True
    assert _FakeHttpx.last["url"].endswith("/sessions")

    _patch_httpx(monkeypatch, _FakeResp(200, {"ok": True}))
    client.admin_force_offline("sid-1")
    assert _FakeHttpx.last["url"].endswith("/sessions/sid-1/force-offline")
    db.close()


def test_online_sessions_dialog_renders(qapp, request):
    from costflow.services.i18n import current_language, set_language
    from costflow.views.online_sessions_dialog import OnlineSessionsDialog

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    class _Cli:
        def admin_list_sessions(self):
            return [
                {
                    "session_id": "s2",
                    "username": "amy",
                    "device_name": "PC-2",
                    "app_version": "1.0",
                    "last_seen_at": "2026-06-14T09:10:00",
                    "online": False,
                },
                {
                    "session_id": "s1",
                    "username": "justin",
                    "device_name": "PC-1",
                    "app_version": "1.0",
                    "last_seen_at": "2026-06-14T10:05:00",
                    "online": True,
                },
            ]

    dlg = OnlineSessionsDialog(_Cli())
    try:
        assert dlg.table.rowCount() == 2
        # Online sorts first.
        assert dlg.table.item(0, 1).text() == "justin"
        assert "在线" in dlg.table.item(0, 0).text()
        assert "离线" in dlg.table.item(1, 0).text()
    finally:
        dlg.close()
