from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

_LOGIN_ACCESS_TOKEN = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1MSJ9.login"
_LOGIN_REFRESH_TOKEN = "refresh-1"


def _supported_update_info():
    """Authentication contracts start after the separately tested version check."""
    from costflow import __version__
    from costflow.services.updater import check_for_update

    return check_for_update({"latest_version": __version__}, __version__)


def _attach_login_sdk(
    client,
    *,
    session_user_id="u1",
    access_token=_LOGIN_ACCESS_TOKEN,
    refresh_token=_LOGIN_REFRESH_TOKEN,
    set_session_error=None,
):
    class _Auth:
        def __init__(self):
            self.session = None
            self.sign_out_calls = []

        def set_session(self, access, refresh):
            if set_session_error is not None:
                raise set_session_error
            self.session = SimpleNamespace(
                access_token=access_token or access,
                refresh_token=refresh_token or refresh,
                user=SimpleNamespace(id=session_user_id),
            )
            return SimpleNamespace(session=self.session)

        def get_session(self):
            return self.session

        def sign_out(self):
            self.sign_out_calls.append(True)

    sdk = SimpleNamespace(auth=_Auth())

    def ensure_client():
        if client._client is None:
            client._client = sdk
        return client._client

    client._ensure_client = ensure_client
    return sdk


def _server_ready():
    return {
        "active": True,
        "session_id": "s1",
        "user_id": "u1",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }


def _wait(qapp, predicate, timeout_ms=1500):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def test_login_form_authenticates_and_establishes_active_session_off_ui_thread(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.cloud_login_dialog import LoginForm

    ui_thread = threading.get_ident()
    calls = []
    mfa_calls = []
    completed_attempts = []

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            calls.append((threading.get_ident(), username, password, options))
            time.sleep(0.05)
            return _server_ready()

        def complete_login_attempt(self, attempt_id):
            completed_attempts.append(attempt_id)
            return True

        def current_user_id(self):
            return "u1"

        def current_role(self):
            return "editor"

        def current_org_id(self):
            return "org1"

        def current_project_ids(self):
            return ("p1", "p2")

        def current_user_needs_admin_mfa_enrollment(self):
            mfa_calls.append(threading.get_ident())
            return False

    form = LoginForm(_Client())
    form.update_panel._checked_update(_supported_update_info())
    submitted = []
    worker_at_submit = []
    form.submitted.connect(
        lambda: (submitted.append(True), worker_at_submit.append(form._login_worker))
    )
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()

        assert form.btn_login.isEnabled() is False
        assert form.lbl_login_progress.isHidden() is False
        assert form.login_progress.isHidden() is False
        assert submitted == []
        assert _wait(qapp, lambda: bool(submitted))
        assert worker_at_submit == [None]
        assert completed_attempts == [calls[0][3]["login_attempt_id"]]
        assert calls[0][0] != ui_thread
        assert mfa_calls == [calls[0][0]]
        assert form.session_result == {
            "active": True,
            "session_id": "s1",
            "user_id": "u1",
            "role": "editor",
            "org_id": "org1",
            "project_ids": ["p1", "p2"],
            "needs_admin_mfa_enrollment": False,
        }
        assert form.btn_login.isEnabled() is True
        assert form.lbl_login_progress.isHidden() is True
        assert form.login_progress.isHidden() is True
    finally:
        form.close()


def test_login_form_surfaces_session_diagnostics_and_does_not_submit(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.services.cloud import CloudSessionReadyError
    from costflow.services.i18n import t
    from costflow.views.cloud_login_dialog import LoginForm

    monkeypatch.setattr(
        "costflow.workers.cloud_session.log_exception",
        lambda _exc, context="": "error.log",
    )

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
    form.update_panel._checked_update(_supported_update_info())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()
        assert _wait(qapp, lambda: form.btn_login.isEnabled())
        assert submitted == []
        assert t("login.active_session_missing.message") in form.lbl_error.text()
        assert "diag-login-1" in form.lbl_error.text()
        assert "session registration failed" not in form.lbl_error.text()
        assert "session_not_active" not in form.lbl_error.text()
    finally:
        form.close()


def test_legacy_login_dialog_without_cloud_client_fails_closed(qapp, monkeypatch, request):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services.i18n import current_language, set_language
    from costflow.views.cloud_login_dialog import CloudLoginDialog

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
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
        assert warnings and "登录服务暂不可用" in warnings[0]
        assert dialog.edt_url.isHidden()
        assert dialog.edt_anon.isHidden()
    finally:
        dialog.close()


def test_login_form_rejects_active_heartbeat_without_authoritative_identity(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.services.i18n import t
    from costflow.views.cloud_login_dialog import LoginForm

    monkeypatch.setattr(
        "costflow.workers.cloud_session.log_exception",
        lambda _exc, context="": "error.log",
    )

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            return _server_ready()

        def current_user_id(self):
            return "u1"

        def current_role(self):
            return ""

        def current_org_id(self):
            return "org1"

        def current_project_ids(self):
            return ("p1", "p2")

        def current_user_needs_admin_mfa_enrollment(self):
            raise AssertionError("MFA lookup must not run without an authoritative role")

    form = LoginForm(_Client())
    form.update_panel._checked_update(_supported_update_info())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()

        assert _wait(qapp, lambda: form.btn_login.isEnabled())
        assert submitted == []
        assert t("login.identity_incomplete.message") in form.lbl_error.text()
        assert "identity_incomplete" not in form.lbl_error.text()
    finally:
        form.close()


def test_login_worker_clears_exact_attempt_when_mfa_readiness_fails(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.services.cloud import CloudSessionReadyError
    from costflow.views.cloud_login_dialog import LoginForm

    monkeypatch.setattr(
        "costflow.workers.cloud_session.log_exception",
        lambda _exc, context="": "error.log",
    )
    cancelled = []

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            self.attempt_id = options["login_attempt_id"]
            self.session_ready = True
            return _server_ready()

        def current_user_id(self):
            return "u1"

        def current_role(self):
            return "editor"

        def current_org_id(self):
            return "org1"

        def current_project_ids(self):
            return ("p1", "p2")

        def current_user_needs_admin_mfa_enrollment(self):
            raise CloudSessionReadyError(
                "SDK session missing",
                code="session_backend_unavailable",
            )

        def cancel_login_attempt(self, attempt_id):
            cancelled.append(attempt_id)
            if attempt_id == getattr(self, "attempt_id", ""):
                self.session_ready = False
                return True
            return False

    client = _Client()
    form = LoginForm(client)
    form.update_panel._checked_update(_supported_update_info())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()

        assert _wait(qapp, lambda: form.btn_login.isEnabled())
        assert submitted == []
        assert client.session_ready is False
        assert cancelled == [client.attempt_id]
    finally:
        form.close()


def test_login_form_ignores_repeat_submit_while_worker_is_in_flight(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtCore import QThread

    from costflow.views.cloud_login_dialog import LoginForm

    started = threading.Event()
    release = threading.Event()
    calls = []

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            calls.append((username, password, options))
            started.set()
            release.wait(1)
            return _server_ready()

        def current_user_id(self):
            return "u1"

        def current_role(self):
            return "editor"

        def current_org_id(self):
            return "org1"

        def current_project_ids(self):
            return ("p1", "p2")

        def current_user_needs_admin_mfa_enrollment(self):
            return False

    form = LoginForm(_Client())
    form.update_panel._checked_update(_supported_update_info())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("justin")
        form.edt_password.setText("Secret1!")
        form._on_login()
        form._on_login()

        assert _wait(qapp, started.is_set)
        workers = form.findChildren(QThread)
        release.set()
        assert _wait(
            qapp,
            lambda: submitted == [True] and all(not worker.isRunning() for worker in workers),
        )
        assert len(calls) == 1
        assert submitted == [True]
    finally:
        release.set()
        form.close()


def test_closing_login_form_cancels_worker_callbacks_without_stale_submit(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.cloud_login_dialog import LoginForm

    started = threading.Event()
    release = threading.Event()
    cancellations = []

    class _Client:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

        def login_and_establish_session(self, username, password, **options):
            self.attempt_id = options["login_attempt_id"]
            self.active_attempt_id = self.attempt_id
            self.session_ready = True
            started.set()
            release.wait(1)
            return _server_ready()

        def cancel_login_attempt(self, attempt_id):
            cancellations.append(attempt_id)
            if attempt_id != getattr(self, "active_attempt_id", ""):
                return False
            self.active_attempt_id = ""
            self.session_ready = False
            return True

        def current_user_id(self):
            return "u1"

        def current_role(self):
            return "editor"

        def current_org_id(self):
            return "org1"

        def current_project_ids(self):
            return ("p1", "p2")

        def current_user_needs_admin_mfa_enrollment(self):
            return False

    client = _Client()
    form = LoginForm(client)
    form.update_panel._checked_update(_supported_update_info())
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    form.edt_username.setText("justin")
    form.edt_password.setText("Secret1!")
    form._on_login()
    assert _wait(qapp, started.is_set)
    worker = form._login_worker

    close_started = time.perf_counter()
    form.close()
    assert time.perf_counter() - close_started < 0.15
    assert cancellations == [client.attempt_id]
    assert client.session_ready is False
    client.active_attempt_id = "new-attempt"
    client.session_ready = True
    release.set()

    def _worker_stopped():
        try:
            return worker is None or not worker.isRunning()
        except RuntimeError:
            return True

    assert _wait(qapp, _worker_stopped)
    assert submitted == []
    assert client.active_attempt_id == "new-attempt"
    assert client.session_ready is True


def test_cloud_client_only_becomes_session_ready_after_explicit_active_heartbeat(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    rotated_access_token = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1MSJ9.rotated"
    _attach_login_sdk(
        client,
        access_token=rotated_access_token,
        refresh_token="refresh-rotated",
    )
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }
    observed = []

    def heartbeat(*, auth_context):
        assert auth_context.access_token == rotated_access_token
        assert auth_context.refresh_token == "refresh-rotated"
        observed.append(client.is_session_ready)
        return _server_ready()

    client.session_heartbeat = heartbeat
    try:
        result = client.login_and_establish_session("justin", "Secret1!")
        assert observed == [False]
        assert result["active"] is True
        assert client.is_session_ready is True
        assert client._business_access_token == rotated_access_token
        assert client._business_refresh_token == "refresh-rotated"
        assert client.current_org_id() == "org1"
        assert client.current_project_ids() == ("p1", "p2")
    finally:
        db.close()


@pytest.mark.parametrize(
    ("refresh_token", "set_session_error", "session_user_id"),
    [
        (_LOGIN_REFRESH_TOKEN, RuntimeError("sdk unavailable"), "u1"),
        ("", None, "u1"),
        (_LOGIN_REFRESH_TOKEN, None, "u2"),
    ],
)
def test_cloud_client_never_publishes_login_without_matching_sdk_session(
    tmp_path,
    refresh_token,
    set_session_error,
    session_user_id,
):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    sdk = _attach_login_sdk(
        client,
        session_user_id=session_user_id,
        set_session_error=set_session_error,
    )
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": refresh_token,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }
    heartbeat_calls = []
    client.session_heartbeat = lambda *, auth_context: heartbeat_calls.append(auth_context)
    try:
        with pytest.raises(CloudSessionReadyError) as exc_info:
            client.login_and_establish_session("justin", "Secret1!")
        assert exc_info.value.code == "session_backend_unavailable"
        assert heartbeat_calls == []
        assert client.is_session_ready is False
        assert client.is_logged_in is False
        assert sdk.auth.sign_out_calls == []
    finally:
        db.close()


def test_cancelled_unstarted_login_worker_cannot_touch_newer_attempt(qapp, tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient
    from costflow.workers.cloud_session import CloudSessionLoginWorker

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    auth_calls = []
    client._business_api_auth_login = lambda _u, _p: auth_calls.append(True)
    worker = CloudSessionLoginWorker(
        client,
        "justin",
        "Secret1!",
        remember=True,
        remember_password=False,
    )
    old_attempt_id = worker._attempt_id
    ready_events = []
    failed_events = []
    worker.ready.connect(lambda payload: ready_events.append(payload))
    worker.failed.connect(lambda code, diagnostics_id: failed_events.append((code, diagnostics_id)))
    try:
        assert client._active_login_attempt_id == old_attempt_id
        worker.cancel_attempt()

        client.reserve_login_attempt("new-attempt")
        new_sdk = SimpleNamespace(marker="new-sdk")
        client._client = new_sdk
        client._business_access_token = "new-access"
        client._business_refresh_token = "new-refresh"
        client._session_ready = True
        client._user_id = "u2"
        client._user_role = "editor"
        client._org_id = "org2"

        worker.run()

        assert auth_calls == []
        assert client._active_login_attempt_id == "new-attempt"
        assert client._client is new_sdk
        assert client._business_access_token == "new-access"
        assert client.current_user_id() == "u2"
        assert client.current_org_id() == "org2"
        assert client.is_session_ready is True
        assert ready_events == []
        assert failed_events == []
    finally:
        worker.deleteLater()
        qapp.processEvents()
        db.close()


def test_superseded_login_cannot_hydrate_newer_attempt_sdk_client(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    ensure_started = threading.Event()
    release_ensure = threading.Event()

    class _RecordingAuth:
        def __init__(self):
            self.session = None
            self.set_session_calls = []

        def set_session(self, access, refresh):
            self.set_session_calls.append((access, refresh))
            self.session = SimpleNamespace(
                access_token=_LOGIN_ACCESS_TOKEN,
                refresh_token=_LOGIN_REFRESH_TOKEN,
                user=SimpleNamespace(id="u1"),
            )

        def get_session(self):
            return self.session

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    client.reserve_login_attempt("old-attempt")
    old_sdk = SimpleNamespace(auth=_RecordingAuth())
    new_sdk = SimpleNamespace(auth=_RecordingAuth())
    client._client = old_sdk

    def delayed_ensure_client():
        ensure_started.set()
        assert release_ensure.wait(2)
        return client._client

    client._ensure_client = delayed_ensure_client
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }
    heartbeat_calls = []
    client.session_heartbeat = lambda *, auth_context: heartbeat_calls.append(auth_context)
    failures = []

    def hydrate_old_attempt():
        try:
            client.login_and_establish_session(
                "justin",
                "Secret1!",
                login_attempt_id="old-attempt",
            )
        except Exception as exc:  # pragma: no cover - asserted through failures
            failures.append(exc)

    thread = threading.Thread(target=hydrate_old_attempt)
    thread.start()
    try:
        assert ensure_started.wait(1)
        client.reserve_login_attempt("new-attempt")
        client._client = new_sdk
        release_ensure.set()
        thread.join(2)

        assert not thread.is_alive()
        assert len(failures) == 1
        assert isinstance(failures[0], CloudSessionReadyError)
        assert failures[0].code == "login_cancelled"
        assert heartbeat_calls == []
        assert client._active_login_attempt_id == "new-attempt"
        assert client._client is new_sdk
        assert new_sdk.auth.set_session_calls == []
    finally:
        release_ensure.set()
        thread.join(2)
        db.close()


def test_remembered_settings_and_session_publish_are_exact_attempt_atomic(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, _AuthContext

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.reserve_login_attempt("old-attempt")
    context = _AuthContext(
        access_token=_LOGIN_ACCESS_TOKEN,
        refresh_token=_LOGIN_REFRESH_TOKEN,
        user_id="u1",
        email="justin@costflow.local",
        username="justin",
        role="editor",
        org_id="org1",
        project_ids=("p1", "p2"),
        force_password_change=False,
        password_policy_version="1",
    )
    first_save_started = threading.Event()
    release_save = threading.Event()
    saved = []

    def save_setting(key, value):
        saved.append((key, value))
        if len(saved) == 1:
            first_save_started.set()
            assert release_save.wait(2)

    client._save_setting = save_setting
    publish_failures = []
    reserve_completed = []

    def publish_old_attempt():
        try:
            client._persist_and_publish_login_attempt(
                context,
                attempt_id="old-attempt",
                remember=True,
                remember_password=False,
                password="Secret1!",
            )
        except Exception as exc:  # pragma: no cover - asserted through failures
            publish_failures.append(exc)

    def reserve_new_attempt():
        client.reserve_login_attempt("new-attempt")
        reserve_completed.append(True)

    publish_thread = threading.Thread(target=publish_old_attempt)
    reserve_thread = threading.Thread(target=reserve_new_attempt)
    publish_thread.start()
    try:
        assert first_save_started.wait(1)
        reserve_thread.start()
        time.sleep(0.05)
        assert reserve_completed == []

        release_save.set()
        publish_thread.join(2)
        reserve_thread.join(2)

        assert publish_failures == []
        assert reserve_completed == [True]
        assert saved
        assert client._active_login_attempt_id == "new-attempt"
        assert client.is_session_ready is False
        assert client.is_logged_in is False
    finally:
        release_save.set()
        publish_thread.join(2)
        if reserve_thread.is_alive():
            reserve_thread.join(2)
        db.close()


def test_remembered_identity_settings_roll_back_after_late_write_failure(tmp_path):
    import sqlite3

    from costflow.db import open_db
    from costflow.services.cloud import CONFIG_KEYS, CloudClient, _AuthContext

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    db.enable_cloud_authority_write_guard()
    context = _AuthContext(
        access_token=_LOGIN_ACCESS_TOKEN,
        refresh_token=_LOGIN_REFRESH_TOKEN,
        user_id="u1",
        email="justin@costflow.local",
        username="justin",
        role="editor",
        org_id="org1",
        project_ids=("p1",),
        force_password_change=False,
        password_policy_version="1",
    )
    original_save = client._save_setting
    writes = []

    def fail_after_write(key, value):
        original_save(key, value)
        writes.append(key)
        if len(writes) == 4:
            raise OSError("simulated late settings write failure")

    client._save_setting = fail_after_write
    try:
        with pytest.raises(OSError, match="late settings write failure"):
            client._persist_business_auth_settings(
                context,
                remember=True,
                remember_password=False,
                password="Secret1!",
            )

        with sqlite3.connect(db.path) as verification_connection:
            persisted = {
                row[0]
                for row in verification_connection.execute(
                    "SELECT key FROM settings WHERE key IN (?, ?, ?, ?)",
                    (
                        CONFIG_KEYS["user_id"],
                        CONFIG_KEYS["user_email"],
                        CONFIG_KEYS["username"],
                        CONFIG_KEYS["last_online_auth_ts"],
                    ),
                )
            }
        assert writes
        assert persisted == set()
        assert client._setting(CONFIG_KEYS["user_id"]) is None
        assert client._setting(CONFIG_KEYS["user_email"]) is None
        assert client._setting(CONFIG_KEYS["username"]) is None
        assert client._setting(CONFIG_KEYS["last_online_auth_ts"]) is None
    finally:
        db.close()


def test_mfa_factor_lookup_does_not_treat_missing_sdk_session_as_no_factors(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    client._session_ready = True
    client._user_id = "u1"
    client._business_access_token = _LOGIN_ACCESS_TOKEN
    client._business_refresh_token = _LOGIN_REFRESH_TOKEN
    client._client = SimpleNamespace(
        auth=SimpleNamespace(
            get_session=lambda: SimpleNamespace(session=None),
            mfa=SimpleNamespace(list_factors=lambda: SimpleNamespace(all=[])),
        )
    )
    try:
        with pytest.raises(CloudSessionReadyError) as exc_info:
            client.mfa_list_factors()
        assert exc_info.value.code == "session_backend_unavailable"
    finally:
        db.close()


def test_cloud_client_adopts_supabase_rotated_tokens_for_business_and_heartbeat(tmp_path):
    from types import SimpleNamespace

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    old_token = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1MSJ9.old"
    new_token = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1MSJ9.new"

    class _Auth:
        calls = 0

        def get_session(self):
            self.calls += 1
            return SimpleNamespace(
                access_token=new_token,
                refresh_token="refresh-2",
                user=SimpleNamespace(id="u1"),
            )

    class _Supabase:
        auth = _Auth()

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client._client = _Supabase()
    client._business_access_token = old_token
    client._business_refresh_token = "refresh-1"
    client._user_id = "u1"
    client._user_email = "justin@costflow.local"
    client._username = "justin"
    client._user_role = "editor"
    client._org_id = "org1"
    client._project_ids = ("p1",)
    client._session_ready = True
    admin_calls = []
    client._admin_request = lambda method, path, payload, *, access_token=None: (
        admin_calls.append((method, path, payload, access_token))
        or _server_ready()
    )
    try:
        assert client._access_token() == new_token
        assert client._business_refresh_token == "refresh-2"
        client.session_heartbeat()
    finally:
        db.close()

    assert _Supabase.auth.calls == 2
    assert admin_calls[0][1] == "/sessions/heartbeat"
    assert admin_calls[0][3] == new_token


def test_cloud_client_forces_refresh_when_sdk_returns_expired_session(tmp_path):
    import base64
    import json
    import time
    from types import SimpleNamespace

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    def token(*, expires_at: int, suffix: str) -> str:
        payload = base64.urlsafe_b64encode(
            json.dumps({"sub": "u1", "exp": expires_at}).encode("utf-8")
        ).decode("ascii").rstrip("=")
        return f"eyJhbGciOiJub25lIn0.{payload}.{suffix}"

    old_token = token(expires_at=int(time.time()) - 5, suffix="old")
    new_token = token(expires_at=int(time.time()) + 3600, suffix="new")

    class _Auth:
        get_calls = 0
        refresh_calls = []

        def get_session(self):
            self.get_calls += 1
            return SimpleNamespace(
                access_token=old_token,
                refresh_token="refresh-1",
                user=SimpleNamespace(id="u1"),
            )

        def refresh_session(self, refresh_token):
            self.refresh_calls.append(refresh_token)
            return SimpleNamespace(
                session=SimpleNamespace(
                    access_token=new_token,
                    refresh_token="refresh-2",
                    user=SimpleNamespace(id="u1"),
                )
            )

    class _Supabase:
        auth = _Auth()

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client._client = _Supabase()
    client._business_access_token = old_token
    client._business_refresh_token = "refresh-1"
    client._user_id = "u1"
    client._session_ready = True
    try:
        assert client._access_token() == new_token
        assert client._business_refresh_token == "refresh-2"
    finally:
        db.close()

    assert _Supabase.auth.get_calls == 1
    assert _Supabase.auth.refresh_calls == ["refresh-1"]


def test_cloud_client_never_publishes_expired_token_when_refresh_is_unavailable(tmp_path):
    import base64
    import json
    import time
    from types import SimpleNamespace

    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": "u1", "exp": int(time.time()) - 5}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    old_token = f"eyJhbGciOiJub25lIn0.{payload}.old"

    class _Auth:
        def get_session(self):
            return SimpleNamespace(
                access_token=old_token,
                refresh_token="refresh-1",
                user=SimpleNamespace(id="u1"),
            )

        def refresh_session(self, refresh_token):
            assert refresh_token == "refresh-1"
            raise OSError("temporary network outage")

    class _Supabase:
        auth = _Auth()

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client._client = _Supabase()
    client._business_access_token = old_token
    client._business_refresh_token = "refresh-1"
    client._user_id = "u1"
    client._session_ready = True
    try:
        with pytest.raises(CloudSessionReadyError) as exc_info:
            client._access_token()
        assert exc_info.value.code == "session_refresh_unavailable"
        assert client._business_access_token == old_token
        assert client.is_session_ready is True
    finally:
        db.close()


def test_cloud_client_rebuilds_poisoned_session_transport_once(tmp_path, monkeypatch):
    import base64
    import json
    import time
    from types import SimpleNamespace

    import httpx

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": "u1", "exp": int(time.time()) + 3600}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    access_token = f"eyJhbGciOiJub25lIn0.{payload}.current"

    class _Transport:
        closed = False

        def close(self):
            self.closed = True

    class _PoisonedAuth:
        _http_client = _Transport()

        def get_session(self):
            raise httpx.PoolTimeout("stale connection pool")

    class _RecoveredAuth:
        sessions = []

        def set_session(self, access, refresh):
            self.sessions.append((access, refresh))

        def get_session(self):
            return SimpleNamespace(
                access_token=access_token,
                refresh_token="refresh-1",
                user=SimpleNamespace(id="u1"),
                expires_at=int(time.time()) + 3600,
            )

    poisoned = SimpleNamespace(auth=_PoisonedAuth())
    recovered = SimpleNamespace(auth=_RecoveredAuth())
    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client._client = poisoned
    client._business_access_token = access_token
    client._business_refresh_token = "refresh-1"
    client._user_id = "u1"
    client._session_ready = True

    def ensure_client():
        if client._client is None:
            client._client = recovered
        return client._client

    monkeypatch.setattr(client, "_ensure_client", ensure_client)
    try:
        assert client._access_token() == access_token
    finally:
        db.close()

    assert poisoned.auth._http_client.closed is True
    assert recovered.auth.sessions == [(access_token, "refresh-1")]


def test_cloud_client_rejects_rotated_session_for_another_user(tmp_path):
    from types import SimpleNamespace

    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    class _Auth:
        def get_session(self):
            return SimpleNamespace(
                access_token="eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1MiJ9.new",
                refresh_token="refresh-2",
                user=SimpleNamespace(id="u2"),
            )

    class _Supabase:
        auth = _Auth()

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client._client = _Supabase()
    client._business_access_token = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1MSJ9.old"
    client._business_refresh_token = "refresh-1"
    client._user_id = "u1"
    client._session_ready = True
    try:
        with pytest.raises(CloudSessionReadyError) as exc_info:
            client._access_token()
        assert exc_info.value.code == "session_refresh_identity_mismatch"
        assert client._business_access_token.endswith(".old")
        assert client._business_refresh_token == "refresh-1"
    finally:
        db.close()


def test_cloud_client_hides_auth_identity_until_heartbeat_and_scope_are_ready(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient
    from costflow.services.cloud_runtime import (
        CloudRuntimeAuthError,
        CloudScope,
        VerifiedSnapshotStore,
        build_cloud_runtime,
    )

    class _Protector:
        def protect(self, plaintext):
            return plaintext

        def unprotect(self, ciphertext):
            return ciphertext

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    _attach_login_sdk(client)
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }
    heartbeat_started = threading.Event()
    release_heartbeat = threading.Event()
    completed = []
    failures = []

    def heartbeat(*, auth_context):
        assert auth_context.access_token == _LOGIN_ACCESS_TOKEN
        assert auth_context.user_id == "u1"
        heartbeat_started.set()
        release_heartbeat.wait()
        return _server_ready()

    client.session_heartbeat = heartbeat

    def login():
        try:
            completed.append(client.login_and_establish_session("justin", "Secret1!"))
        except Exception as exc:  # pragma: no cover - asserted through failures
            failures.append(exc)

    worker = threading.Thread(target=login)
    worker.start()
    runtime = None
    try:
        assert heartbeat_started.wait(1), failures
        assert client.is_logged_in is False
        assert client.is_session_ready is False
        assert client._access_token() == ""
        assert client.current_user_id() == ""
        assert client.current_username() == ""
        assert client.current_role() == ""
        assert client.current_org_id() == ""
        assert client.current_project_ids() == ()

        runtime = build_cloud_runtime(
            db,
            client,
            cache=VerifiedSnapshotStore(
                tmp_path / "cache.sqlite",
                protector=_Protector(),
            ),
        )
        with pytest.raises(CloudRuntimeAuthError, match="not ready"):
            runtime.load_authoritative_snapshot(
                CloudScope(
                    account_id="u1",
                    org_id="org1",
                    project_id="p1",
                    view_key="flow",
                )
            )

        release_heartbeat.set()
        worker.join(2)
        assert failures == []
        assert completed and completed[0]["active"] is True
        assert client.is_logged_in is True
        assert client.is_session_ready is True
        assert client._access_token() == _LOGIN_ACCESS_TOKEN
        assert client.current_user_id() == "u1"
        assert client.current_org_id() == "org1"
        assert client.current_project_ids() == ("p1", "p2")
    finally:
        release_heartbeat.set()
        worker.join(2)
        if runtime is not None:
            runtime._adapter.close()
        db.close()


def test_cloud_client_rejects_login_and_heartbeat_scope_mismatch(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    _attach_login_sdk(client)
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1"],
    }
    client.session_heartbeat = lambda *, auth_context: {
        "active": True,
        "session_id": "s1",
        "user_id": "u1",
        "org_id": "org2",
        "project_ids": ["p1"],
        "diagnostics_id": "diag-scope-1",
    }
    try:
        with pytest.raises(CloudSessionReadyError) as exc_info:
            client.login_and_establish_session("justin", "Secret1!")
        assert exc_info.value.code == "session_scope_mismatch"
        assert exc_info.value.diagnostics_id == "diag-scope-1"
        assert client.is_session_ready is False
        assert client.is_logged_in is False
    finally:
        db.close()


def test_cloud_client_rejects_login_and_heartbeat_user_mismatch(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    _attach_login_sdk(client)
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1"],
    }
    client.session_heartbeat = lambda *, auth_context: {
        "active": True,
        "session_id": "s1",
        "user_id": "u2",
        "org_id": "org1",
        "project_ids": ["p1"],
        "diagnostics_id": "diag-user-1",
    }
    try:
        with pytest.raises(CloudSessionReadyError) as exc_info:
            client.login_and_establish_session("justin", "Secret1!")
        assert exc_info.value.code == "session_scope_mismatch"
        assert exc_info.value.diagnostics_id == "diag-user-1"
        assert client.is_session_ready is False
        assert client.is_logged_in is False
    finally:
        db.close()


def test_cloud_client_rejects_heartbeat_without_explicit_active_and_clears_live_session(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    _attach_login_sdk(client)
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }
    client.session_heartbeat = lambda *, auth_context: {"ok": True}
    try:
        with pytest.raises(CloudSessionReadyError, match="active"):
            client.login_and_establish_session("justin", "Secret1!")
        assert client.is_session_ready is False
        assert client.is_logged_in is False
    finally:
        db.close()


def test_clear_live_session_can_fail_closed_without_remote_sign_out(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    sign_out_calls = []

    class _Auth:
        def sign_out(self):
            sign_out_calls.append(True)
            raise AssertionError("remote sign-out must not delay the fail-closed path")

    class _Supabase:
        auth = _Auth()

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client._client = _Supabase()
    client._business_access_token = "access-1"
    client._business_refresh_token = "refresh-1"
    client._session_ready = True
    client._user_id = "u1"
    client._user_email = "justin@costflow.local"
    client._username = "justin"
    client._user_role = "editor"
    client._org_id = "org1"
    client._project_ids = ("p1", "p2")
    client._user_force_password_change = True
    client._user_metadata = {"force_password_change": True}
    try:
        client.clear_live_session(revoke_remote=False)

        assert sign_out_calls == []
        assert client.is_logged_in is False
        assert client.is_session_ready is False
        assert client._business_access_token == ""
        assert client._business_refresh_token == ""
        assert client._user_id is None
        assert client._user_email is None
        assert client._username is None
        assert client._user_role is None
        assert client._org_id == ""
        assert client._project_ids == ()
        assert client._user_force_password_change is False
        assert client._user_metadata == {}
        assert client._client is None
    finally:
        db.close()


def test_admin_requests_send_exact_client_version(tmp_path, monkeypatch):
    import httpx

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    seen = []

    class _Response:
        status_code = 200
        headers = {}
        text = "{}"

        @staticmethod
        def json():
            return {"ok": True}

    class _HttpClient:
        def __init__(self, **kwargs):
            del kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            del args

        def request(self, method, url, *, headers, json):
            seen.append((method, url, dict(headers), json))
            return _Response()

    monkeypatch.setattr(httpx, "Client", _HttpClient)
    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    monkeypatch.setattr(client, "app_version", lambda: "2.2.2")
    try:
        client._admin_request("POST", "/sessions/heartbeat", {}, access_token="token")
        client._admin_public_request("POST", "/account-requests", {})
    finally:
        db.close()

    assert [call[2]["X-CostFlow-Client-Version"] for call in seen] == ["2.2.2", "2.2.2"]


def test_cloud_client_hides_published_identity_when_session_revalidation_loses_active(tmp_path):
    import pytest

    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudSessionReadyError

    db = open_db(str(tmp_path / "cloud.db"))
    client = CloudClient(db)
    client.configure("https://api.costflowx.com", "anon")
    _attach_login_sdk(client)
    client._business_api_auth_login = lambda _u, _p: {
        "access_token": _LOGIN_ACCESS_TOKEN,
        "refresh_token": _LOGIN_REFRESH_TOKEN,
        "user_id": "u1",
        "email": "justin@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }
    client.session_heartbeat = lambda *, auth_context: _server_ready()
    try:
        client.login_and_establish_session("justin", "Secret1!")
        assert client.is_logged_in is True

        client.session_heartbeat = lambda *, auth_context: {
            "active": False,
            "diagnostics_id": "diag-revalidate-1",
        }
        with pytest.raises(CloudSessionReadyError, match="active"):
            client.ensure_active_session(force=True)

        assert client.is_session_ready is False
        assert client.is_logged_in is False
        assert client._access_token() == ""
        assert client.current_user_id() == ""
        assert client.current_username() == ""
        assert client.current_role() == ""
        assert client.current_org_id() == ""
        assert client.current_project_ids() == ()
    finally:
        db.close()
