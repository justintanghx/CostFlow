from __future__ import annotations

import threading
import time


def _wait(qapp, predicate, timeout_ms=1500):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def test_login_form_authenticates_and_establishes_active_session_off_ui_thread(qapp):
    from costflow.views.cloud_login_dialog import LoginForm

    ui_thread = threading.get_ident()
    calls = []

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            calls.append((threading.get_ident(), username, password, options))
            time.sleep(0.05)
            return {"active": True, "session_id": "s1"}

    form = LoginForm(_Client())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()

        assert form.btn_login.isEnabled() is False
        assert submitted == []
        assert _wait(qapp, lambda: bool(submitted))
        assert calls[0][0] != ui_thread
        assert form.btn_login.isEnabled() is True
    finally:
        form.close()


def test_login_form_surfaces_session_diagnostics_and_does_not_submit(qapp):
    from costflow.services.cloud import CloudSessionReadyError
    from costflow.views.cloud_login_dialog import LoginForm

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            raise CloudSessionReadyError(
                "session registration failed",
                code="session_not_active",
                diagnostics_id="diag-login-1",
            )

    form = LoginForm(_Client())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()
        assert _wait(qapp, lambda: form.btn_login.isEnabled())
        assert submitted == []
        assert "session_not_active" in form.lbl_error.text()
        assert "diag-login-1" in form.lbl_error.text()
    finally:
        form.close()


def test_legacy_login_dialog_without_cloud_client_fails_closed(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.cloud_login_dialog import CloudLoginDialog

    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *args: warnings.append(str(args[-1])),
    )
    dialog = CloudLoginDialog(client=None)
    try:
        dialog.edt_email.setText("justin@costflow.local")
        dialog.edt_password.setText("Secret1!")
        dialog._on_login()

        assert dialog.result() == 0
        assert warnings and "活动会话" in warnings[0]
        assert dialog.edt_url.isHidden()
        assert dialog.edt_anon.isHidden()
    finally:
        dialog.close()


def test_cloud_client_only_becomes_session_ready_after_explicit_active_heartbeat(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": "token-1",
        "refresh_token": "refresh-1",
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
    }
    observed = []

    def heartbeat():
        observed.append(client.is_session_ready)
        return {"ok": True, "active": True, "session_id": "s1"}

    client.session_heartbeat = heartbeat
    try:
        result = client.login_and_establish_session("justin", "Secret1!")
        assert observed == [False]
        assert result["active"] is True
        assert client.is_session_ready is True
    finally:
        db.close()


def test_cloud_client_rejects_heartbeat_without_explicit_active_and_clears_live_session(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": "token-1",
        "refresh_token": "refresh-1",
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
    }
    client.session_heartbeat = lambda: {"ok": True}
    try:
        with pytest.raises(CloudSessionReadyError, match="active"):
            client.login_and_establish_session("justin", "Secret1!")
        assert client.is_session_ready is False
        assert client.is_logged_in is False
    finally:
        db.close()
