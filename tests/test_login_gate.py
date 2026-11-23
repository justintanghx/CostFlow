"""Phase 1 (登录/权限/同步) — login-gate foundations.

These tests guard the behaviour-preserving split of the DB-open path out of the
heavy costflow warm-up (``ensure_db_only`` vs ``ensure_costflow``), the session
identity boundary, and the fail-closed login gate.

They must never block on a dialog: the gate lives in ``main()`` (which the GUI
fixtures never call), while direct gate tests replace the modal login window.
"""

from __future__ import annotations

import ssl
import sys
import types

import pytest


def _authoritative_login_result(
    *, user_id: str = "u1", role: str = "editor", needs_admin_mfa: bool = False
) -> dict[str, object]:
    return {
        "active": True,
        "session_id": "s1",
        "user_id": user_id,
        "role": role,
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
        "needs_admin_mfa_enrollment": needs_admin_mfa,
    }


class _RuntimeReadyCloudMixin:
    is_session_ready = True

    def session_id(self):
        return "s1"

    def current_project_ids(self):
        return ("p1", "p2")


def _capture_runtime_binding(window, runtime, **kwargs):
    window.runtime_binding = (runtime, kwargs)


def test_ensure_db_only_is_lightweight_and_composable(qapp, tmp_path, monkeypatch):
    """``ensure_db_only`` opens the DB + cloud client but skips the heavy warm-up;
    a later ``ensure_costflow`` reuses the same DB handle and builds the cache."""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        assert w._costflow_db is None
        assert w._costflow_cache is None

        # Lightweight path: DB + cloud client only, no cache.
        w.ensure_db_only()
        assert w._costflow_db is not None
        assert w._costflow_cloud is not None
        assert w._costflow_cache is None  # heavy warm-up NOT done yet
        db_handle = w._costflow_db

        # Idempotent — second call neither reopens the DB nor rebuilds the client.
        cloud = w._costflow_cloud
        w.ensure_db_only()
        assert w._costflow_db is db_handle
        assert w._costflow_cloud is cloud

        # Full init reuses the same handle and finally builds the cache.
        w.ensure_costflow()
        assert w._costflow_cache is not None
        assert w._costflow_db is db_handle  # did not reopen the DB
    finally:
        w.close()


def test_ensure_costflow_standalone_still_full_inits(qapp, tmp_path, monkeypatch):
    """The fixtures call ``ensure_costflow()`` directly with no prior
    ``ensure_db_only``; it must still open the DB and build the cache in one shot."""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_costflow()
        assert w._costflow_db is not None
        assert w._costflow_cache is not None
    finally:
        w.close()


def test_ensure_costflow_business_api_mode_disables_legacy_sync(qapp, tmp_path, monkeypatch):
    import CostFlow
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_db_only()
        SettingsDAO(w._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "1")
        w._costflow_db.set_outbox_enabled(True)

        w.ensure_costflow()

        assert w._costflow_cache is not None
        assert w._costflow_sync_driver is None
        assert w._costflow_db.is_outbox_enabled() is False
    finally:
        w.close()


def test_business_api_cloud_client_does_not_wire_legacy_local_ui(qapp, tmp_path, monkeypatch):
    import CostFlow
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_db_only()
        SettingsDAO(w._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "1")
        w.ensure_costflow()

        assert not hasattr(w, "_v2_pause_btn")
        assert not hasattr(w, "_v2_conflict_action")
        assert not hasattr(w, "_v2_dead_action")
        assert not hasattr(w, "_v2_local_rescue_action")
        assert not hasattr(w, "_v2_reconcile_action")
        assert not hasattr(w, "_v2_restore_action")

        account_texts = [
            action.text() for action in w._v2_account_btn.menu().actions() if action.text()
        ]
        forbidden = ("同步冲突", "同步失败", "本地数据救援", "数据恢复", "数据对账")
        assert not any(label in text for text in account_texts for label in forbidden)
        assert not hasattr(w, "_v2_sync_status_snapshot")
    finally:
        w.close()


def test_manual_cloud_sync_business_api_mode_is_noop(qapp, tmp_path, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    import CostFlow
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS
    from costflow.services.i18n import set_language, t

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    set_language("en")
    w = CostFlow.MainWindow()
    messages: list[tuple[str, str]] = []
    try:
        w.ensure_db_only()
        SettingsDAO(w._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "1")
        w._costflow_db.set_outbox_enabled(True)

        monkeypatch.setattr(
            "costflow.app.controllers.persistence.QMessageBox.information",
            lambda _parent, title, message: messages.append((title, message)),
        )
        monkeypatch.setattr(
            "costflow.services.cloud.CloudClient",
            lambda _db: (_ for _ in ()).throw(AssertionError("legacy CloudClient used")),
        )

        w._cloud_sync_action(direction="upload")

        assert messages == [(t("ui.chrome.cloud_sync"), t("ui.cloud_sync.business_api_mode"))]
        assert w._costflow_db.is_outbox_enabled() is False
    finally:
        w.close()
        set_language(previous_language)


def test_session_context_defaults_to_local():
    """A fresh session is the offline ``local`` super-admin identity."""
    from costflow.services.session import LOCAL_USER_ID, SessionContext

    s = SessionContext()
    assert s.user_id == LOCAL_USER_ID == "local"
    assert s.is_local
    assert s.roles == ()
    assert s.label == "local"


def test_session_context_apply_and_reset():
    """``apply_login`` fills the real identity; ``reset_local`` returns to default."""
    from costflow.services.session import SessionContext

    s = SessionContext()
    s.apply_login(
        user_id="u-123",
        username="zhangsan",
        display_name="张三",
        roles=["editor"],
        is_offline=True,
    )
    assert s.user_id == "u-123"
    assert not s.is_local
    assert s.username == "zhangsan"
    assert s.label == "张三"
    assert s.roles == ("editor",)
    assert s.is_offline is True

    s.reset_local()
    assert s.is_local
    assert s.user_id == "local"
    assert s.roles == ()
    assert s.is_offline is False


def test_main_window_has_local_session_by_default(qapp, tmp_path, monkeypatch):
    """MainWindow starts with the local identity; ``_current_user_id`` reflects it."""
    import CostFlow

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        assert w.session.user_id == "local"
        assert w._current_user_id() == "local"
    finally:
        w.close()


def test_username_to_email_mapping():
    from costflow.services.cloud import INTERNAL_EMAIL_DOMAIN, username_to_email

    assert INTERNAL_EMAIL_DOMAIN == "costflow.local"
    assert username_to_email("zhangsan") == "zhangsan@costflow.local"
    assert username_to_email("  ZhangSan ") == "zhangsan@costflow.local"
    assert username_to_email("admin@costflow.local") == "admin@costflow.local"
    assert username_to_email("") == ""
    assert username_to_email("   ") == ""


def _patch_business_api_login(client, seen=None, **overrides):
    payload = {
        "access_token": "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1aWQtMSJ9.login",
        "refresh_token": "refresh-1",
        "user_id": "uid-1",
        "email": "zhangsan@costflow.local",
        "role": "editor",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
        "force_password_change": False,
        "password_policy_version": "phase9a-strong-v1",
    }
    payload.update(overrides)

    def fake_login(username, password):
        if seen is not None:
            seen["username"] = username
            seen["password"] = password
        return dict(payload)

    client._business_api_auth_login = fake_login
    session = types.SimpleNamespace(
        access_token=payload["access_token"],
        refresh_token=payload["refresh_token"],
        user=types.SimpleNamespace(id=payload["user_id"]),
    )

    class _Auth:
        def set_session(self, access_token, refresh_token):
            assert access_token == payload["access_token"]
            assert refresh_token == payload["refresh_token"]
            return types.SimpleNamespace(session=session)

        def get_session(self):
            return session

    sdk = types.SimpleNamespace(auth=_Auth())

    def ensure_client():
        if client._client is None:
            client._client = sdk
        return client._client

    client._ensure_client = ensure_client
    client.session_heartbeat = lambda *, auth_context: {
        "ok": True,
        "active": True,
        "session_id": client.session_id(),
        "user_id": "uid-1",
        "org_id": "org1",
        "project_ids": ["p1", "p2"],
    }


def test_login_with_username_maps_and_remembers(tmp_path):
    """login_with_username calls the business API auth facade and persists
    remembered identity only after session readiness. Without the separate
    remember-password opt-in, no password ciphertext is persisted."""
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")

    seen = {}
    _patch_business_api_login(client, seen)

    assert client.remembered_user() is None
    ok = client.login_with_username("ZhangSan", "secret", remember=True)
    assert ok is True
    assert seen == {"username": "ZhangSan", "password": "secret"}
    assert client._access_token() == "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ1aWQtMSJ9.login"
    assert client.is_logged_in
    assert client.current_username() == "ZhangSan"

    # Remembered identity is available only to prefill the next online gate.
    remembered = client.remembered_user()
    assert remembered is not None
    assert remembered["user_id"] == "uid-1"
    assert remembered["username"] == "ZhangSan"
    assert "password" not in remembered

    # A fresh client over the same DB can read remembered prefill data, but it
    # must not publish that identity as a live login before a new heartbeat.
    client2 = CloudClient(db)
    assert client2.restore_user_from_settings() == "uid-1"
    assert client2.is_logged_in is False
    assert client2.is_session_ready is False
    assert client2._access_token() == ""
    assert client2.current_user_id() == ""
    assert client2.current_username() == ""
    assert client2.current_org_id() == ""
    assert client2.current_project_ids() == ()
    assert client2.remembered_user()["user_id"] == "uid-1"

    # Logout clears the remember flag; no remembered prefill next launch.
    client2.logout()
    assert client2.remembered_user() is None

    db.close()


def test_login_with_username_persists_force_password_change(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")
    _patch_business_api_login(client, force_password_change=True)

    assert client.login_with_username("ZhangSan", "Secret1!", remember=True) is True
    assert client.current_user_requires_password_change() is True
    remembered = client.remembered_user()
    assert remembered is not None
    assert remembered["force_password_change"] is True

    client2 = CloudClient(db)
    client2.restore_user_from_settings()
    assert client2.remembered_user_requires_password_change() is True
    db.close()


def test_login_with_username_records_online_relogin_timestamp(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import (
        CONFIG_KEYS,
        OFFLINE_RELOGIN_GRACE_SECONDS,
        CloudClient,
    )

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")
    _patch_business_api_login(client)

    assert client.login_with_username("ZhangSan", "Secret1!", remember=True) is True
    last = float(client._setting(CONFIG_KEYS["last_online_auth_ts"]) or 0.0)
    assert last > 0.0
    assert client.offline_relogin_expired(now=last + OFFLINE_RELOGIN_GRACE_SECONDS - 1) is False
    assert client.offline_relogin_expired(now=last + OFFLINE_RELOGIN_GRACE_SECONDS + 1) is True
    db.close()


def test_admin_mfa_enrollment_required_only_for_admin_without_verified_totp(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")
    client._session_ready = True
    client._user_id = "admin-1"
    client._business_access_token = "token"
    client._user_role = "super_admin"
    client._client = types.SimpleNamespace(
        auth=types.SimpleNamespace(
            get_session=lambda: types.SimpleNamespace(
                access_token="token",
                user=types.SimpleNamespace(id="admin-1"),
            ),
            mfa=types.SimpleNamespace(
                list_factors=lambda: types.SimpleNamespace(
                    all=[
                        types.SimpleNamespace(
                            id="f1",
                            factor_type="totp",
                            status="unverified",
                            friendly_name="PC-1",
                        )
                    ]
                )
            )
        )
    )

    assert client.current_user_needs_admin_mfa_enrollment() is True

    client._client.auth.mfa = types.SimpleNamespace(
        list_factors=lambda: types.SimpleNamespace(
            all=[
                types.SimpleNamespace(
                    id="f1",
                    factor_type="totp",
                    status="verified",
                    friendly_name="PC-1",
                )
            ]
        )
    )
    assert client.current_user_needs_admin_mfa_enrollment() is False

    client._user_role = "editor"
    client._client.auth.mfa = types.SimpleNamespace(
        list_factors=lambda: (_ for _ in ()).throw(AssertionError)
    )
    assert client.current_user_needs_admin_mfa_enrollment() is False
    db.close()


def test_mfa_prepare_totp_enrollment_replaces_unverified_factor(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")
    client._session_ready = True
    client._user_id = "admin-1"
    client._business_access_token = "token"
    seen = {"unenroll": []}

    class _Mfa:
        def list_factors(self):
            return types.SimpleNamespace(
                all=[
                    types.SimpleNamespace(
                        id="old-factor",
                        factor_type="totp",
                        status="unverified",
                        friendly_name="old",
                    )
                ]
            )

        def unenroll(self, params):
            seen["unenroll"].append(params["factor_id"])

        def enroll(self, params):
            seen["enroll"] = params
            return types.SimpleNamespace(
                id="new-factor",
                friendly_name=params["friendly_name"],
                totp=types.SimpleNamespace(
                    qr_code="data:image/svg+xml;utf-8,<svg></svg>",
                    secret="SECRET123",
                    uri="otpauth://totp/CostFlow",
                ),
            )

    client._client = types.SimpleNamespace(
        auth=types.SimpleNamespace(
            get_session=lambda: types.SimpleNamespace(
                access_token="token",
                user=types.SimpleNamespace(id="admin-1"),
            ),
            mfa=_Mfa(),
        )
    )

    payload = client.mfa_prepare_totp_enrollment()

    assert seen["unenroll"] == ["old-factor"]
    assert seen["enroll"]["factor_type"] == "totp"
    assert payload["factor_id"] == "new-factor"
    assert payload["secret"] == "SECRET123"
    db.close()


def test_mfa_verify_totp_code_updates_live_user_state(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")
    client._session_ready = True
    client._user_id = "admin-1"
    client._business_access_token = "old-token"

    class _User:
        id = "admin-1"
        email = "admin@costflow.local"
        app_metadata = {"role": "super_admin"}
        user_metadata = {"force_password_change": False}

    class _Mfa:
        def challenge_and_verify(self, params):
            assert params == {"factor_id": "factor-1", "code": "123456"}
            return types.SimpleNamespace(
                access_token="token",
                refresh_token="refresh",
                user=_User(),
            )

    client._client = types.SimpleNamespace(
        auth=types.SimpleNamespace(
            get_session=lambda: types.SimpleNamespace(
                access_token="old-token",
                user=types.SimpleNamespace(id="admin-1"),
            ),
            mfa=_Mfa(),
        )
    )

    rsp = client.mfa_verify_totp_code("factor-1", "123 456")

    assert rsp["access_token"] == "token"
    assert client._access_token() == "token"
    assert client.current_user_id() == "admin-1"
    assert client.current_role() == "super_admin"
    db.close()


def test_secret_protect_roundtrip():
    """The stored password survives encrypt→decrypt; ciphertext isn't the plaintext."""
    from costflow.services.cloud import _protect_secret, _unprotect_secret

    blob = _protect_secret("hunter2!")
    assert blob and "hunter2!" not in blob  # not stored in clear
    assert _unprotect_secret(blob) == "hunter2!"
    assert _unprotect_secret("") == ""
    assert _unprotect_secret("garbage") == ""


def test_legacy_reversible_password_blob_is_rejected_and_removed(tmp_path):
    import base64

    from costflow.db import open_db
    from costflow.services.cloud import CONFIG_KEYS, CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client._save_setting(CONFIG_KEYS["remember_pw"], "1")
    client._save_setting(
        CONFIG_KEYS["password_enc"],
        "p:" + base64.b64encode(b"legacy-plaintext").decode("ascii"),
    )

    assert client.remembered_password() is None
    assert client._setting(CONFIG_KEYS["remember_pw"]) == "0"
    assert client._setting(CONFIG_KEYS["password_enc"]) == ""
    db.close()


def test_dpapi_failure_rejects_login_without_partial_credential_persistence(tmp_path, monkeypatch):
    import pytest

    from costflow.db import open_db
    from costflow.services import cloud as cloud_mod

    db = open_db(str(tmp_path / "t.db"))
    client = cloud_mod.CloudClient(db)
    client.configure("https://api.costflowx.com", "anon-key")
    _patch_business_api_login(client, email="justin@costflow.local")
    monkeypatch.setattr(
        cloud_mod,
        "_protect_secret",
        lambda _password: (_ for _ in ()).throw(
            cloud_mod.SecretProtectionError("DPAPI unavailable")
        ),
    )

    with pytest.raises(cloud_mod.CloudSessionReadyError, match="secure credential"):
        client.login_with_username("justin", "s3cret!", remember_password=True)

    persisted = {
        row["key"]: row["value"]
        for row in db.fetchall(
            "SELECT key, value FROM settings WHERE key LIKE 'cloud.%' ORDER BY key"
        )
    }
    assert "cloud.user_id" not in persisted
    assert "cloud.username" not in persisted
    assert "cloud.password_enc" not in persisted
    assert client.is_session_ready is False
    db.close()


def test_cloud_tls_helpers_use_system_ca_and_hostname_verification():
    from costflow.services.cloud import _cloud_ssl_context, _cloud_tls_ca_pem, _httpx_verify_value

    assert _cloud_tls_ca_pem() is None
    context = _cloud_ssl_context()
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert isinstance(_httpx_verify_value(), ssl.SSLContext)


def test_login_remember_password_stores_and_clears(tmp_path):
    """remember_password=True stores the encrypted password for pre-fill; a plain
    remember does not; logout clears it."""
    from costflow.db import open_db
    from costflow.services.cloud import CONFIG_KEYS, CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")
    _patch_business_api_login(client, email="justin@costflow.local")

    # Opt into remember-password: password is recoverable but never stored in clear.
    assert client.login_with_username("justin", "s3cret!", remember_password=True)
    assert client.remembered_password() == "s3cret!"
    assert "s3cret!" not in (client._setting(CONFIG_KEYS["password_enc"]) or "")

    # A login without remember-password clears the stored password.
    assert client.login_with_username("justin", "s3cret!", remember=True)
    assert client.remembered_password() is None

    # And so does logout.
    client.login_with_username("justin", "s3cret!", remember_password=True)
    assert client.remembered_password() == "s3cret!"
    client.logout()
    assert client.remembered_password() is None
    db.close()


def test_cloud_client_builds_supabase_httpx_client_with_system_ca(tmp_path, monkeypatch):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("https://example.invalid:8443", "anon-key")
    seen = {}

    class _FakeHttpxClient:
        def __init__(self, *, verify=None, trust_env=True):
            seen["verify"] = verify
            seen["trust_env"] = trust_env

    class _FakeOptions:
        def __init__(self, httpx_client=None, auto_refresh_token=True):
            seen["httpx_client"] = httpx_client
            seen["auto_refresh_token"] = auto_refresh_token

    def _fake_create_client(url, key, options=None):
        seen["url"] = url
        seen["key"] = key
        seen["options"] = options
        return object()

    monkeypatch.setitem(sys.modules, "httpx", types.SimpleNamespace(Client=_FakeHttpxClient))
    monkeypatch.setitem(
        sys.modules,
        "supabase",
        types.SimpleNamespace(create_client=_fake_create_client),
    )
    monkeypatch.setitem(
        sys.modules,
        "supabase.lib.client_options",
        types.SimpleNamespace(SyncClientOptions=_FakeOptions),
    )

    client._ensure_client()

    assert seen["url"] == "https://example.invalid:8443"
    assert seen["key"] == "anon-key"
    assert isinstance(seen["verify"], ssl.SSLContext)
    assert seen["verify"].check_hostname is True
    assert seen["verify"].verify_mode == ssl.CERT_REQUIRED
    assert seen["trust_env"] is False
    assert seen["auto_refresh_token"] is False
    db.close()


def test_login_gate_dialog_prefills_password_when_remembered(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.cloud_login_dialog import LoginGateDialog

    class _Cli:
        is_configured = True

        def remembered_user(self):
            return {"user_id": "u", "username": "justin"}

        def remembered_password(self):
            return "s3cret!"

    dlg = LoginGateDialog(_Cli())
    try:
        assert dlg.edt_username.text() == "justin"
        assert dlg.edt_password.text() == "s3cret!"
        assert dlg.chk_remember_pw.isChecked()
    finally:
        dlg.close()


def test_login_rejected_uses_specific_bilingual_credentials_message():
    from costflow.services.i18n import current_language, set_language
    from costflow.views.cloud_login_dialog import _login_failure_message

    original = current_language()
    try:
        set_language("zh")
        zh = _login_failure_message("login_rejected", "diag-login-rejected")
        assert "用户名、密码或动态验证码无效" in zh
        assert "diag-login-rejected" in zh

        set_language("en")
        en = _login_failure_message("login_rejected", "diag-login-rejected")
        assert "username, password, or verification code is invalid" in en
        assert "diag-login-rejected" in en
    finally:
        set_language(original)


def test_login_lockout_tells_the_user_to_wait_in_both_languages():
    from costflow.services.i18n import current_language, set_language
    from costflow.views.cloud_login_dialog import _login_failure_message

    original = current_language()
    try:
        set_language("zh")
        zh = _login_failure_message("login_temporarily_locked", "diag-lockout")
        assert "暂时锁定" in zh
        assert "不要连续点击登录" in zh
        assert "diag-lockout" in zh

        set_language("en")
        en = _login_failure_message("login_temporarily_locked", "diag-lockout")
        assert "temporarily locked" in en
        assert "do not repeatedly click Log In" in en
        assert "diag-lockout" in en
    finally:
        set_language(original)


def test_login_form_has_no_phase9a_registration_entry(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.cloud_login_dialog import LoginForm

    class _Cli:
        is_configured = True

        def remembered_user(self):
            return None

        def remembered_password(self):
            return None

    form = LoginForm(_Cli())
    try:
        assert form.stack.count() == 1
        assert not hasattr(form, "btn_mode")
        assert not hasattr(form, "btn_signup")
        assert not hasattr(form, "edt_su_user")
    finally:
        form.close()


def test_run_login_gate_fails_closed_when_not_configured(qapp, tmp_path, monkeypatch):
    """An unconfigured cloud endpoint cannot admit a legacy local identity."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)  # exercise real logic
    import CostFlow
    from costflow.services import cloud as cloud_mod
    from costflow.views.cloud_login_dialog import run_login_gate

    # Simulate a build with no embedded server (offline single-machine).
    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_ANON_KEY", "")
    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_db_only()
        assert w._costflow_cloud is not None
        assert not w._costflow_cloud.is_configured
        assert run_login_gate(w) is False
        assert w.session.is_local  # unchanged
    finally:
        w.close()


def test_run_login_gate_blocks_when_session_context_rejects_identity(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog, QMessageBox

    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod

    class _Cloud(_RuntimeReadyCloudMixin):
        is_configured = True

        def __init__(self):
            self.clear_count = 0

        def current_user_requires_password_change(self):
            return False

        def current_user_needs_admin_mfa_enrollment(self):
            raise AssertionError("MFA status must come from the completed login worker")

        def current_user_id(self):
            return "u1"

        def current_username(self):
            return "justin"

        def current_role(self):
            return "editor"

        def clear_live_session(self, *, revoke_remote=False):
            assert revoke_remote is False
            self.clear_count += 1

    class _RejectingSession:
        def apply_login(self, **_kwargs):
            raise RuntimeError("session apply rejected")

    class _Window:
        _costflow_cloud = _Cloud()
        session = _RejectingSession()
        _costflow_session_readonly_reason = None

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result()

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)
    monkeypatch.setattr(
        "costflow.services.error_guard.log_exception",
        lambda _exc, context="": "error.log",
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, _title, message: warnings.append(str(message)),
    )

    window = _Window()
    assert gate_mod.run_login_gate(window) is False
    assert window._costflow_cloud.clear_count == 1
    assert window._costflow_session_readonly_reason == "desktop_identity_apply_failed"
    assert warnings
    assert "session apply rejected" not in warnings[-1]
    assert "诊断编号" in warnings[-1]


def test_run_login_gate_always_shows_dialog_even_when_remembered(qapp, tmp_path, monkeypatch, request):
    """A remembered user is NO LONGER silently auto-admitted — the login window is
    always shown. Under the conftest (exec→Rejected), the gate returns False and the
    session is not filled, proving no silent entry happened."""
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    import CostFlow
    from costflow.views.cloud_login_dialog import run_login_gate

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_db_only()
        cloud = w._costflow_cloud
        cloud.configure("http://example.invalid", "anon")
        cloud._save_setting("cloud.user_id", "uid-9")
        cloud._save_setting("cloud.username", "lucy")
        cloud._save_setting("cloud.remember", "1")

        assert run_login_gate(w) is False  # dialog shown + rejected → no auto-admit
        assert w.session.is_local
    finally:
        w.close()


def test_login_gate_dialog_prefills_remembered_but_never_offers_offline_authority(qapp, request):
    """A remembered username is only a convenience; 2.2.2 still requires cloud."""
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.cloud_login_dialog import LoginGateDialog

    class _Cli:
        is_configured = True

        def remembered_user(self):
            return {"user_id": "uid-9", "username": "lucy"}

    dlg = LoginGateDialog(_Cli())
    try:
        assert dlg.edt_username.text() == "lucy"  # pre-filled
        assert dlg.btn_offline.isHidden()
        assert not dlg.offline_login
        dlg._on_offline()
        assert dlg.offline_login is False
        assert dlg.form.lbl_error.text()
    finally:
        dlg.close()


def test_login_gate_dialog_hides_offline_when_password_change_required(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.cloud_login_dialog import LoginGateDialog

    class _Cli:
        is_configured = True

        def remembered_user(self):
            return {
                "user_id": "uid-9",
                "username": "lucy",
                "force_password_change": True,
            }

        def remembered_password(self):
            return None

        def remembered_user_requires_password_change(self):
            return True

    dlg = LoginGateDialog(_Cli())
    try:
        assert dlg.edt_username.text() == "lucy"
        assert dlg.btn_offline.isHidden()
        assert dlg.form.lbl_error.text()
    finally:
        dlg.close()


def test_login_gate_rejects_programmatic_offline_entry(qapp, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog

    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod
    from costflow.services.session import SessionContext

    class _Cloud:
        is_configured = True

        def __init__(self):
            self.clear_count = 0

        def remembered_user(self):
            return {"user_id": "u-off", "username": "lucy"}

        def offline_relogin_readonly_reason(self):
            return "已超过 7 天未在线重新登录，本次离线进入仅允许只读。"

        def clear_live_session(self, *, revoke_remote=False):
            assert revoke_remote is False
            self.clear_count += 1

    class _Window:
        _costflow_cloud = _Cloud()
        session = SessionContext()
        _costflow_db = None
        _costflow_session_readonly_reason = None

    class _LoginWindow:
        offline_login = True

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)

    window = _Window()
    assert gate_mod.run_login_gate(window) is False
    assert window.session.is_local
    assert window.session.is_offline is False
    assert window._costflow_session_readonly_reason
    assert window._costflow_cloud.clear_count == 1


def test_login_gate_online_clears_session_readonly(qapp, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog

    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod
    from costflow.services.session import SessionContext

    class _Cloud(_RuntimeReadyCloudMixin):
        is_configured = True

        def current_user_requires_password_change(self):
            return False

        def current_user_id(self):
            return "u1"

        def current_username(self):
            return "justin"

    class _Window:
        _costflow_cloud = _Cloud()
        session = SessionContext()
        _costflow_db = None
        _costflow_session_readonly_reason = "readonly"

        def _v2_configure_cloud_runtime(self, runtime, **kwargs):
            _capture_runtime_binding(self, runtime, **kwargs)

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result()

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)

    window = _Window()
    assert gate_mod.run_login_gate(window) is True
    assert window.session.user_id == "u1"
    assert window.session.is_offline is False
    assert window._costflow_session_readonly_reason is None
    assert window.runtime_binding[1] == {
        "account_id": "u1",
        "org_id": "org1",
        "project_id": "__org__",
        "authorized_project_ids": ("p1", "p2"),
    }


def test_login_gate_fails_closed_when_cloud_authority_controller_is_missing(qapp, monkeypatch):
    from PyQt6.QtWidgets import QDialog

    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod
    from costflow.services.session import SessionContext

    class _Cloud(_RuntimeReadyCloudMixin):
        is_configured = True

        def __init__(self):
            self.clear_count = 0

        def current_user_requires_password_change(self):
            return False

        def current_user_id(self):
            return "u1"

        def current_username(self):
            return "justin"

        def clear_live_session(self, *, revoke_remote=False):
            assert revoke_remote is False
            self.clear_count += 1

    class _Window:
        _costflow_cloud = _Cloud()
        _costflow_db = None
        session = SessionContext()
        _costflow_session_readonly_reason = None

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result()

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)

    window = _Window()
    assert gate_mod.run_login_gate(window) is False
    assert window._costflow_cloud.clear_count == 1
    assert window.session.is_local
    assert window._costflow_session_readonly_reason == "desktop_authority_attach_failed"


def test_cloud_authority_composition_accepts_empty_edit_scope_for_org_snapshot(monkeypatch):
    from costflow.services.cloud_runtime import CloudScope, SessionReady
    from costflow.views.cloud_login_dialog import _configure_cloud_authority

    class _Runtime:
        def ensure_session_ready(self):
            return SessionReady(user_id="u1", session_id="s1", active=True)

        def load_authoritative_snapshot(self, scope):
            assert scope == CloudScope(
                account_id="u1",
                org_id="org1",
                project_id="__org__",
                view_key="cost_summary",
            )
            return {"revision": "cost-summary-r1", "rows": ["authoritative-row"]}

    runtime = _Runtime()
    monkeypatch.setattr(
        "costflow.services.cloud_runtime.build_cloud_runtime",
        lambda _db, _cloud: runtime,
    )

    class _Window:
        _costflow_db = None

        def _v2_configure_cloud_runtime(self, configured_runtime, **kwargs):
            assert kwargs["project_id"] == "__org__"
            assert kwargs["authorized_project_ids"] == ()
            scope = CloudScope(
                account_id=kwargs["account_id"],
                org_id=kwargs["org_id"],
                project_id=kwargs["project_id"],
                view_key="cost_summary",
            )
            self.first_snapshot = configured_runtime.load_authoritative_snapshot(scope)

    for role in ("guest", "admin"):
        window = _Window()
        _configure_cloud_authority(
            window,
            object(),
            {
                "active": True,
                "user_id": "u1",
                "role": role,
                "org_id": "org1",
                "project_ids": [],
            },
        )
        assert window.first_snapshot == {
            "revision": "cost-summary-r1",
            "rows": ["authoritative-row"],
        }


def test_run_login_gate_returns_false_when_dialog_cancelled(qapp, tmp_path, monkeypatch, request):
    """Configured + not remembered → modal gate shown; conftest makes exec()
    Rejected → gate returns False (main() would exit), session untouched."""
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    import CostFlow
    from costflow.views.cloud_login_dialog import run_login_gate

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    w = CostFlow.MainWindow()
    try:
        w.ensure_db_only()
        w._costflow_cloud.configure("http://example.invalid", "anon")  # no remember
        assert run_login_gate(w) is False
        assert w.session.is_local
    finally:
        w.close()


def test_run_login_gate_requires_password_change_before_session_apply(qapp, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog

    import costflow.views.account_dialogs as account_mod
    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod

    applied = []

    class _Cloud(_RuntimeReadyCloudMixin):
        is_configured = True

        def current_user_requires_password_change(self):
            return True

        def current_user_id(self):
            return "u1"

        def current_username(self):
            return "justin"

        def clear_live_session(self, *, revoke_remote=False):
            assert revoke_remote is False
            applied.append(("cleared", "", False))

    class _Window:
        _costflow_cloud = _Cloud()
        _costflow_db = None

        def _v2_configure_cloud_runtime(self, runtime, **kwargs):
            _capture_runtime_binding(self, runtime, **kwargs)

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result()

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    class _ChangePasswordDialog:
        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)
    monkeypatch.setattr(account_mod, "ChangePasswordDialog", _ChangePasswordDialog)
    monkeypatch.setattr(
        gate_mod,
        "_apply_session",
        lambda window, user_id, username, *, role, offline, display_name="", avatar_url="": applied.append(
            (user_id, username, role, offline)
        ),
    )

    assert gate_mod.run_login_gate(_Window()) is True
    assert applied == [("u1", "justin", "editor", False)]


def test_run_login_gate_requires_admin_mfa_enrollment_before_session_apply(qapp, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog

    import costflow.views.account_dialogs as account_mod
    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod

    applied = []

    class _Cloud(_RuntimeReadyCloudMixin):
        is_configured = True

        def current_user_requires_password_change(self):
            return False

        def current_user_needs_admin_mfa_enrollment(self):
            return True

        def current_user_id(self):
            return "admin-1"

        def current_username(self):
            return "admin"

    class _Window:
        _costflow_cloud = _Cloud()
        _costflow_db = None

        def _v2_configure_cloud_runtime(self, runtime, **kwargs):
            _capture_runtime_binding(self, runtime, **kwargs)

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result(
            user_id="admin-1",
            role="admin",
            needs_admin_mfa=True,
        )

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    class _AdminMfaEnrollmentDialog:
        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)
    monkeypatch.setattr(account_mod, "AdminMfaEnrollmentDialog", _AdminMfaEnrollmentDialog)
    monkeypatch.setattr(
        gate_mod,
        "_apply_session",
        lambda window, user_id, username, *, role, offline, display_name="", avatar_url="": applied.append(
            (user_id, username, role, offline)
        ),
    )

    assert gate_mod.run_login_gate(_Window()) is True
    assert applied == [("admin-1", "admin", "admin", False)]


def test_run_login_gate_returns_false_when_admin_mfa_cancelled(qapp, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog

    import costflow.views.account_dialogs as account_mod
    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod

    cleared = {"count": 0}

    class _Cloud:
        is_configured = True

        def current_user_requires_password_change(self):
            return False

        def current_user_needs_admin_mfa_enrollment(self):
            return True

        def current_user_id(self):
            return "admin-1"

        def current_username(self):
            return "admin"

        def clear_live_session(self, *, revoke_remote=False):
            cleared["count"] += 1
            cleared["revoke_remote"] = revoke_remote

    class _Window:
        _costflow_cloud = _Cloud()

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result(
            user_id="admin-1",
            role="admin",
            needs_admin_mfa=True,
        )

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    class _AdminMfaEnrollmentDialog:
        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Rejected

    applied = []
    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)
    monkeypatch.setattr(account_mod, "AdminMfaEnrollmentDialog", _AdminMfaEnrollmentDialog)
    monkeypatch.setattr(
        gate_mod,
        "_apply_session",
        lambda window, user_id, username, *, role, offline, display_name="", avatar_url="": applied.append(
            (user_id, username, role, offline)
        ),
    )

    assert gate_mod.run_login_gate(_Window()) is False
    assert cleared["count"] == 1
    assert cleared["revoke_remote"] is False
    assert applied == []


def test_run_login_gate_returns_false_when_forced_password_change_cancelled(qapp, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from PyQt6.QtWidgets import QDialog

    import costflow.views.account_dialogs as account_mod
    import costflow.views.cloud_login_dialog as gate_mod
    import costflow.views.shell.login_window as login_window_mod

    cleared = {"count": 0}

    class _Cloud:
        is_configured = True

        def current_user_requires_password_change(self):
            return True

        def current_user_id(self):
            return "u1"

        def current_username(self):
            return "justin"

        def clear_live_session(self, *, revoke_remote=False):
            cleared["count"] += 1
            cleared["revoke_remote"] = revoke_remote

    class _Window:
        _costflow_cloud = _Cloud()

    class _LoginWindow:
        offline_login = False
        session_result = _authoritative_login_result()

        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Accepted

    class _ChangePasswordDialog:
        def __init__(self, client, parent=None):
            self.client = client
            self.parent = parent

        def exec(self):
            return QDialog.DialogCode.Rejected

    applied = []
    monkeypatch.setattr(login_window_mod, "LoginWindow", _LoginWindow)
    monkeypatch.setattr(account_mod, "ChangePasswordDialog", _ChangePasswordDialog)
    monkeypatch.setattr(
        gate_mod,
        "_apply_session",
        lambda window, user_id, username, *, role, offline, display_name="", avatar_url="": applied.append(
            (user_id, username, role, offline)
        ),
    )

    assert gate_mod.run_login_gate(_Window()) is False
    assert cleared["count"] == 1
    assert cleared["revoke_remote"] is False
    assert applied == []


def test_ensure_default_config_embeds_server_without_ui(tmp_path, monkeypatch):
    """Embedded URL + anon key auto-configure the client (so the UI shows no server
    fields); an empty embedded anon key leaves the cloud gate unconfigured."""
    from costflow.db import open_db
    from costflow.services import cloud as cloud_mod

    db = open_db(str(tmp_path / "t.db"))

    # Empty embedded anon key (the shipped default until server setup) → offline.
    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_ANON_KEY", "")
    c = cloud_mod.CloudClient(db)
    assert c.ensure_default_config() is False
    assert not c.is_configured

    # Once the build embeds both, the client auto-configures — user sees no fields.
    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_URL", "http://embedded.invalid:8000")
    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_ANON_KEY", "embedded-anon")
    c2 = cloud_mod.CloudClient(db)
    assert c2.ensure_default_config() is True
    assert c2.is_configured
    assert c2._setting("cloud.supabase_url") == "http://embedded.invalid:8000"

    db.close()


def test_ensure_default_config_upgrades_changed_endpoint(tmp_path, monkeypatch):
    """A stored endpoint that differs from the embedded default is upgraded
    in place (e.g. http→https once TLS is switched on)."""
    from costflow.db import open_db
    from costflow.services import cloud as cloud_mod

    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_URL", "https://server.invalid:8443")
    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_ANON_KEY", "anon-v2")
    db = open_db(str(tmp_path / "t.db"))
    c = cloud_mod.CloudClient(db)
    c.configure("http://server.invalid:8000", "anon-v1")  # older stored endpoint
    assert c._setting("cloud.supabase_url") == "http://server.invalid:8000"

    c.ensure_default_config()
    assert c.is_configured
    assert c._setting("cloud.supabase_url") == "https://server.invalid:8443"
    assert c._setting("cloud.supabase_anon_key") == "anon-v2"
    db.close()


def test_validation_profile_keeps_normal_login_and_device_data_separate(tmp_path):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    probe = """
import json, sys
from costflow.db import open_db
from costflow.paths import db_path
from costflow.services.business_api_client import load_business_api_url
from costflow.services.cloud import CloudClient, DEFAULT_ADMIN_API_URL, DEFAULT_SUPABASE_URL
from costflow.services.cloud_ai import DEFAULT_GATEWAY_URL

path = db_path(sys.argv[1])
db = open_db(path, device_settings_only=True)
assert CloudClient(db).ensure_default_config()
print(json.dumps([path, load_business_api_url(db), DEFAULT_SUPABASE_URL, DEFAULT_ADMIN_API_URL, DEFAULT_GATEWAY_URL]))
db.close()
"""
    paths = []
    for profile, prefix in (("validation", "/costflow-validation"), ("production", "")):
        output = subprocess.check_output(
            [sys.executable, "-B", "-c", probe, str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "COSTFLOW_DESKTOP_PROFILE": profile}, text=True,
        )
        path, business, services, admin, ai = json.loads(output.strip().splitlines()[-1])
        base = "https://api.costflowx.com" + prefix
        assert business == (base if prefix else base + "/business-api")
        assert (services, admin, ai) == (base, base + "/admin-api", base + "/ai")
        paths.append(Path(path))
    assert paths[0].is_file() and paths[1].is_file() and paths[0] != paths[1]


def test_ensure_default_config_enforces_business_api_cloud_authority(tmp_path, monkeypatch):
    from costflow.db import SettingsDAO, open_db
    from costflow.services import cloud as cloud_mod
    from costflow.services.business_api_client import (
        DEFAULT_BUSINESS_API_URL,
        SETTING_BUSINESS_API_URL,
    )
    from costflow.services.business_api_read_models import (
        SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK,
        SETTING_BUSINESS_API_READ_MODELS,
    )
    from costflow.services.cloud_ai import DEFAULT_GATEWAY_URL, SETTING_GATEWAY_URL

    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_URL", "https://server.invalid:8443")
    monkeypatch.setattr(cloud_mod, "DEFAULT_SUPABASE_ANON_KEY", "anon-v2")
    db = open_db(str(tmp_path / "t.db"))
    dao = SettingsDAO(db)
    dao.set(SETTING_BUSINESS_API_READ_MODELS, "0")
    dao.set(SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "1")
    dao.set(SETTING_BUSINESS_API_URL, "http://old-local.invalid/business-api")
    dao.set(SETTING_GATEWAY_URL, "https://124.223.205.189:8443")

    c = cloud_mod.CloudClient(db)
    assert c.ensure_default_config() is True

    assert dao.get(SETTING_BUSINESS_API_URL) == DEFAULT_BUSINESS_API_URL
    assert dao.get(SETTING_BUSINESS_API_READ_MODELS) == "1"
    assert dao.get(SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK) == "0"
    assert dao.get(SETTING_GATEWAY_URL) == DEFAULT_GATEWAY_URL
    db.close()


def test_change_password_uses_business_authority_and_clears_remembered_secret(
    tmp_path, monkeypatch
):
    """Password changes use Business API authority and discard the old DPAPI blob."""
    import costflow.services.business_api_client as api_mod
    from costflow.db import open_db
    from costflow.services.cloud import CONFIG_KEYS, CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://x", "anon")

    seen = {}

    class _Api:
        def auth_change_password(self, current_password, new_password):
            seen["passwords"] = (current_password, new_password)
            return {"ok": True}

    monkeypatch.setattr(api_mod, "build_business_api_client_from_cloud", lambda *_a, **_k: _Api())
    monkeypatch.setattr(client, "mfa_verified_totp_factor_id", lambda: "")
    client._session_ready = True
    client._business_access_token = "token"
    client._user_id = "u1"
    client._user_email = "justin@costflow.local"
    client._username = "justin"
    client._user_force_password_change = True
    client._save_setting(CONFIG_KEYS["remember_pw"], "1")
    client._save_setting(CONFIG_KEYS["password_enc"], "d:old-ciphertext")

    ok = client.change_password("oldpw", "Newpw123!")
    assert ok is True
    assert seen["passwords"] == ("oldpw", "Newpw123!")
    assert client.current_user_requires_password_change() is False
    assert client._setting(CONFIG_KEYS["force_password_change"]) == "0"
    assert client._setting(CONFIG_KEYS["remember_pw"]) == "0"
    assert client._setting(CONFIG_KEYS["password_enc"]) == ""
    db.close()


def test_change_password_rejects_weak_password_before_reauth(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudPasswordChangeError

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://x", "anon")

    client._session_ready = True
    client._business_access_token = "token"
    client._user_id = "u1"
    client._user_email = "justin@costflow.local"
    client._username = "justin"

    with pytest.raises(CloudPasswordChangeError) as caught:
        client.change_password("oldpw", "newpw123")
    assert caught.value.code == "password.policy.strong"
    db.close()


@pytest.mark.parametrize(
    "code",
    ("password_change_outcome_unknown", "password_changed_security_pending"),
)
def test_uncertain_password_change_clears_old_secret_and_keeps_restricted_session(
    tmp_path, monkeypatch, code
):
    import costflow.services.business_api_client as api_mod
    from costflow.db import open_db
    from costflow.services.business_api_client import BusinessApiUnavailable
    from costflow.services.cloud import CONFIG_KEYS, CloudClient, CloudPasswordChangeError

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://x", "anon")

    class _Api:
        def auth_change_password(self, current_password, new_password):
            del current_password, new_password
            raise BusinessApiUnavailable(
                "provider detail",
                code=code,
                diagnostics_id="diag-password-pending",
            )

    monkeypatch.setattr(api_mod, "build_business_api_client_from_cloud", lambda *_a, **_k: _Api())
    monkeypatch.setattr(client, "mfa_verified_totp_factor_id", lambda: "")
    client._session_ready = True
    client._business_access_token = "token"
    client._user_id = "u1"
    client._user_email = "justin@costflow.local"
    client._username = "justin"
    client._save_setting(CONFIG_KEYS["remember_pw"], "1")
    client._save_setting(CONFIG_KEYS["password_enc"], "d:old-ciphertext")

    with pytest.raises(CloudPasswordChangeError) as raised:
        client.change_password("Current1!", "NewPass1!")

    assert raised.value.code == code
    assert raised.value.diagnostics_id == "diag-password-pending"
    assert client.is_session_ready is True
    assert client.current_user_requires_password_change() is True
    assert client._setting(CONFIG_KEYS["force_password_change"]) == "1"
    assert client._setting(CONFIG_KEYS["remember_pw"]) == "0"
    assert client._setting(CONFIG_KEYS["password_enc"]) == ""
    db.close()


def test_change_password_verifies_current_password_before_totp_and_retries_with_aal2(
    tmp_path, monkeypatch
):
    import costflow.services.business_api_client as api_mod
    from costflow.db import open_db
    from costflow.services.business_api_client import BusinessApiError
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://x", "anon")
    client._session_ready = True
    client._business_access_token = "aal1-token"
    client._user_id = "u1"
    client._username = "justin"
    events = []
    monkeypatch.setattr(client, "mfa_verified_totp_factor_id", lambda: "factor-1")

    def verify(factor_id, code):
        events.append(("mfa", factor_id, code))
        client._business_access_token = "aal2-token"
        return {"access_token": "aal2-token"}

    monkeypatch.setattr(client, "mfa_verify_totp_code", verify)

    class _Api:
        def auth_change_password(self, current_password, new_password):
            events.append(
                (
                    "business",
                    client._access_token(),
                    current_password,
                    new_password,
                )
            )
            if client._access_token() == "aal1-token":
                raise BusinessApiError(
                    "MFA required",
                    code="mfa_aal2_required",
                )
            return {"ok": True}

    monkeypatch.setattr(api_mod, "build_business_api_client_from_cloud", lambda *_a, **_k: _Api())

    assert client.change_password("Current1!", "NewPass1!", mfa_totp_code="123456")
    assert events == [
        ("business", "aal1-token", "Current1!", "NewPass1!"),
        ("mfa", "factor-1", "123456"),
        ("business", "aal2-token", "Current1!", "NewPass1!"),
    ]
    db.close()


def test_logout_relocks_and_closes_when_relogin_cancelled(qapp, tmp_path, monkeypatch):
    """退出登录 must LOCK the app: re-run the gate; a cancelled re-login closes the
    window so the user cannot keep operating while logged out."""
    from PyQt6.QtWidgets import QMessageBox

    import CostFlow
    import costflow.views.cloud_login_dialog as gate_mod

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    w = CostFlow.MainWindow()
    w.ensure_db_only()
    # Re-login cancelled.
    monkeypatch.setattr(gate_mod, "run_login_gate", lambda window: False)
    closed = {"n": 0}
    monkeypatch.setattr(type(w), "close", lambda self: closed.__setitem__("n", closed["n"] + 1))

    w._v2_logout()
    assert closed["n"] == 1  # logged out → gate denied → window closed


def test_logout_then_successful_relogin_keeps_window_open(qapp, tmp_path, monkeypatch):
    """A successful re-login after logout resumes in place (window NOT closed)."""
    from PyQt6.QtWidgets import QMessageBox

    import CostFlow
    import costflow.views.cloud_login_dialog as gate_mod

    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: str(tmp_path))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    w = CostFlow.MainWindow()
    w.ensure_db_only()
    w.session.apply_login(user_id="u1", username="justin")
    monkeypatch.setattr(gate_mod, "run_login_gate", lambda window: True)
    closed = {"n": 0}
    monkeypatch.setattr(type(w), "close", lambda self: closed.__setitem__("n", closed["n"] + 1))

    w._v2_logout()
    assert closed["n"] == 0  # re-logged-in → window stays open


def test_startup_login_exception_fails_closed_before_main_window_show(monkeypatch):
    import costflow.app.main_window as main_window_module
    from costflow.services.i18n import t

    reports = []

    class _Window:
        def ensure_db_only(self, *, device_settings_only=False):
            assert device_settings_only is True
            raise RuntimeError("database unavailable")

    admitted = main_window_module._run_startup_login_gate(
        _Window(),
        login_gate=lambda *_args, **_kwargs: pytest.fail("gate must not run"),
        error_reporter=lambda _parent, title, message: reports.append((title, message)),
    )

    assert admitted is False
    assert len(reports) == 1
    title, message = reports[0]
    assert title == t("status.cloud.login_failed_title")
    assert message.startswith(t("status.cloud.startup_failed"))
    assert "database unavailable" not in message.casefold()


def test_cloud_startup_macro_arms_authority_before_show_and_close_fails_closed():
    from costflow.app.controllers.cloud_authority import (
        CloudAuthorityMixin,
        run_cloud_startup_gate,
    )
    from costflow.app.main_window import MainWindow
    from costflow.services.i18n import t
    from costflow.views.grid_columns import ViewMode

    startup_events = []

    class _Database:
        def __init__(self, *, fail_guard=False):
            self.fail_guard = fail_guard

        def enable_cloud_authority_write_guard(self):
            startup_events.append("write_guard")
            if self.fail_guard:
                raise RuntimeError("write guard unavailable")

    class _StartupWindow:
        def __init__(self, *, fail_guard=False, first_read=True):
            self._costflow_db = _Database(fail_guard=fail_guard)
            self._v2_cloud_runtime = None
            self.first_read = first_read

        def ensure_db_only(self, *, device_settings_only=False):
            assert device_settings_only is True
            startup_events.append("ensure_db_only")
            return self._costflow_db

        def _v2_configure_cloud_runtime(self, runtime):
            startup_events.append("attach_runtime")
            self._v2_cloud_runtime = runtime

        def _v2_cloud_authority_active(self):
            return self._v2_cloud_runtime is not None

        def _v2_request_authoritative_view(self):
            startup_events.append("first_authoritative_read")
            return self.first_read

        def show(self):
            startup_events.append("show")

    def active_login_gate(window, *, login_parent):
        assert login_parent is None
        startup_events.append("active_heartbeat_login_gate")
        window._v2_configure_cloud_runtime(object())
        return True

    window = _StartupWindow()
    admitted = run_cloud_startup_gate(
        window,
        login_gate=active_login_gate,
        error_reporter=lambda *_args: None,
    )
    if admitted:
        window.show()
    assert startup_events == [
        "ensure_db_only",
        "active_heartbeat_login_gate",
        "attach_runtime",
        "write_guard",
        "first_authoritative_read",
        "show",
    ]

    startup_events.clear()
    failed_window = _StartupWindow(fail_guard=True)
    admitted = run_cloud_startup_gate(
        failed_window,
        login_gate=active_login_gate,
        error_reporter=lambda *_args: None,
    )
    if admitted:
        failed_window.show()
    assert admitted is False
    assert startup_events == [
        "ensure_db_only",
        "active_heartbeat_login_gate",
        "attach_runtime",
        "write_guard",
    ]

    startup_events.clear()
    failed_window = _StartupWindow(first_read=False)
    admitted = run_cloud_startup_gate(
        failed_window,
        login_gate=active_login_gate,
        error_reporter=lambda *_args: None,
    )
    if admitted:
        failed_window.show()
    assert admitted is False
    assert startup_events == [
        "ensure_db_only",
        "active_heartbeat_login_gate",
        "attach_runtime",
        "write_guard",
        "first_authoritative_read",
    ]

    class _Worker:
        def __init__(self, name):
            self.name = name
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

        def isRunning(self):
            return True

    class _AuthorityState:
        cancelled = False

        def cancel(self):
            self.cancelled = True
            return 1

    class _ClosingWindow(CloudAuthorityMixin):
        def __init__(self):
            self.snapshot = _Worker("snapshot")
            self.mutation = _Worker("mutation")
            self.job = _Worker("job")
            self.listener = _Worker("sse")
            self._v2_cloud_runtime = object()
            self._v2_cloud_authority_state = _AuthorityState()
            self._v2_cloud_snapshot_worker = self.snapshot
            self._v2_cloud_mutation_worker = self.mutation
            self._v2_cloud_job_worker = self.job
            self._v2_cloud_change_worker = self.listener
            self._v2_cloud_change_scope = object()
            self._v2_cloud_workers = [
                self.snapshot,
                self.mutation,
                self.job,
                self.listener,
            ]
            self._v2_cloud_job_workers_by_scope = {("scope",): self.job}
            self._v2_cloud_job_scope_by_generation = {7: ("scope",)}
            self._v2_cloud_mutation_queue = [{"context": {}}]
            self._v2_cloud_active_mutation = {"context": {}}
            self._v2_cloud_mutation_generation = 5
            self._v2_cloud_job_generation = 6
            self._v2_cloud_change_generation = 7
            self._v2_view_mode = ViewMode.FLOW
            self.source_refresh_workers = {}
            self.cleared_modes = []
            self.empty_message = ""
            self.waited_workers = []

        def _v2_clear_cloud_publication_state(self, mode):
            self.cleared_modes.append(mode)

        def _v2_publish_cloud_empty_state(self, mode, message, *, tone="error"):
            del tone
            self._v2_clear_cloud_publication_state(mode)
            self.empty_message = str(message)

        def _v2_stop_worker_for_update_apply(self, worker, label, *, wait_ms=1500):
            del label, wait_ms
            if worker is not None:
                worker.cancel()
                self.waited_workers.append(worker)

    closing = _ClosingWindow()
    MainWindow._v2_stop_running_qthreads_for_close(closing)

    assert all(
        worker.cancelled
        for worker in (closing.snapshot, closing.mutation, closing.job, closing.listener)
    )
    assert set(closing.waited_workers) == {
        closing.snapshot,
        closing.mutation,
        closing.job,
        closing.listener,
    }
    assert closing._v2_cloud_authority_state.cancelled is True
    assert closing._v2_cloud_mutation_generation > 5
    assert closing._v2_cloud_job_generation > 6
    assert closing._v2_cloud_change_generation > 7
    assert closing._v2_cloud_mutation_queue == []
    assert closing._v2_cloud_active_mutation is None
    assert closing._v2_cloud_job_workers_by_scope == {}
    assert closing._v2_cloud_job_scope_by_generation == {}
    assert set(closing.cleared_modes) == set(ViewMode)
    assert closing.empty_message == t("status.cloud.session_closed").format(
        reason=t("status.cloud.session_reason.unknown")
    )
    assert closing._v2_cloud_authority_active() is True
    assert closing._v2_cloud_runtime_instance() is None


def test_presence_heartbeat_preserves_verified_state_when_auth_backend_unavailable(monkeypatch):
    import threading

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services.cloud import CloudSessionReadyError

    class _ImmediateThread:
        def __init__(self, *, target, daemon):
            assert daemon is True
            self._target = target

        def start(self):
            self._target()

    class _Cloud:
        clear_calls = 0

        @staticmethod
        def session_heartbeat():
            raise CloudSessionReadyError(
                "authentication backend unavailable",
                code="auth_backend_unavailable",
            )

        def clear_live_session(self):
            self.clear_calls += 1

    class _Window:
        _costflow_cloud = _Cloud()
        _v2_pending_session_loss = None
        _v2_presence_warned = False
        _v2_cloud_publication_error = ""
        _v2_cloud_snapshot = object()
        _v2_cloud_flow_next_cursor = "cursor-201"
        _v2_verified_snapshot_store = object()

        @staticmethod
        def _v2_flush_presence_warning():
            return None

        def _v2_record_session_loss(self, cloud, exc):
            CloudAuthorityMixin._v2_record_session_loss(self, cloud, exc)

    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    window = _Window()

    CloudAuthorityMixin._v2_heartbeat_tick(window)

    assert window._costflow_cloud.clear_calls == 0
    assert window._v2_pending_session_loss is None
    assert "auth_backend_unavailable" in window._v2_cloud_publication_error
    assert window._v2_cloud_snapshot is _Window._v2_cloud_snapshot
    assert window._v2_cloud_flow_next_cursor == "cursor-201"
    assert window._v2_verified_snapshot_store is _Window._v2_verified_snapshot_store


def test_stop_presence_can_end_session_without_blocking_the_ui_thread(monkeypatch):
    import threading

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    events = []
    started_targets = []

    class _Timer:
        def stop(self):
            events.append("timer_stopped")

    class _Cloud:
        is_logged_in = True

        def session_end(self):
            events.append("session_ended")

    class _Thread:
        def __init__(self, *, target, daemon):
            assert daemon is True
            self._target = target

        def start(self):
            events.append("thread_started")
            started_targets.append(self._target)

        def is_alive(self):
            return False

    class _Window:
        _v2_presence_timer = _Timer()
        _costflow_cloud = _Cloud()

    monkeypatch.setattr(threading, "Thread", _Thread)
    window = _Window()

    CloudAuthorityMixin._v2_stop_presence(window, wait_for_server=False)

    assert events == ["timer_stopped", "thread_started"]
    assert window._v2_presence_timer is None
    assert len(started_targets) == 1

    CloudAuthorityMixin._v2_stop_presence(window, wait_for_server=False)

    assert events == ["timer_stopped", "thread_started"]

    started_targets[0]()

    assert events == ["timer_stopped", "thread_started", "session_ended"]


def test_presence_heartbeat_reregisters_session_unknown_once(monkeypatch):
    import threading

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services.cloud import CloudSessionReadyError

    class _ImmediateThread:
        def __init__(self, *, target, daemon):
            assert daemon is True
            self._target = target

        def start(self):
            self._target()

    class _Cloud:
        registrations = []
        clear_calls = 0

        @staticmethod
        def session_heartbeat():
            raise CloudSessionReadyError("missing", code="session_unknown")

        def ensure_active_session(self, *, force):
            self.registrations.append(force)
            return {"active": True, "others_online": 0}

        def clear_live_session(self):
            self.clear_calls += 1

    class _Window:
        _costflow_cloud = _Cloud()
        _v2_pending_session_loss = None
        _v2_presence_warned = False

        @staticmethod
        def _v2_flush_presence_warning():
            return None

        def _v2_record_session_loss(self, cloud, exc):
            CloudAuthorityMixin._v2_record_session_loss(self, cloud, exc)

    monkeypatch.setattr(threading, "Thread", _ImmediateThread)
    window = _Window()

    CloudAuthorityMixin._v2_heartbeat_tick(window)

    assert window._costflow_cloud.registrations == [True]
    assert window._costflow_cloud.clear_calls == 0
    assert window._v2_pending_session_loss is None


def test_pending_session_loss_closes_business_window_and_invokes_hook(monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    events = []

    class _Window:
        _v2_pending_session_loss = {
            "reason_code": "session_not_active",
            "diagnostics_id": "diag-1",
        }
        _v2_pending_warning = None
        _v2_presence_warned = False

        def _v2_stop_presence(self):
            events.append("stop")

        def _v2_on_cloud_session_lost(self, reason):
            events.append(("hook", reason))

        def show(self):
            events.append("show")

        def raise_(self):
            events.append("raise")

        def activateWindow(self):
            events.append("activate")

        def close(self):
            events.append("close")

    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda _parent, title, message: events.append(("critical", title, message)),
    )
    window = _Window()

    CloudAuthorityMixin._v2_flush_presence_warning(window)

    assert window._costflow_session_readonly_reason == "session_not_active"
    assert events[0] == "stop"
    assert events.index("show") < events.index("raise") < events.index("activate")
    assert any(event[0] == "hook" for event in events if isinstance(event, tuple))
    critical = next(event for event in events if isinstance(event, tuple) and event[0] == "critical")
    assert "session_not_active" not in critical[2]
    assert "diag-1" in critical[2]
    assert "close" in events


def test_delayed_heartbeat_loss_is_queued_back_to_qt_ui_thread(qapp, monkeypatch):
    import threading
    import time

    from PyQt6.QtCore import QObject, Qt, pyqtSignal

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    monkeypatch.setattr(
        "costflow.app.controllers.cloud_authority.log_exception",
        lambda _exc, context="": "error.log",
    )

    ui_thread = threading.get_ident()
    delivered = []

    class _Cloud:
        clear_calls = 0
        revoke_remote_values = []

        def clear_live_session(self, *, revoke_remote=True):
            self.clear_calls += 1
            self.revoke_remote_values.append(revoke_remote)

    class _Bridge(QObject):
        _v2_session_loss_signal = pyqtSignal()
        _v2_pending_session_loss = None

    cloud = _Cloud()
    bridge = _Bridge()
    bridge._v2_session_loss_signal.connect(
        lambda: delivered.append(threading.get_ident()),
        Qt.ConnectionType.QueuedConnection,
    )

    def delayed_failure():
        time.sleep(0.05)
        CloudAuthorityMixin._v2_record_session_loss(
            bridge,
            cloud,
            RuntimeError("late heartbeat failure"),
        )

    worker = threading.Thread(target=delayed_failure)
    worker.start()
    deadline = time.monotonic() + 1.0
    while not delivered and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    worker.join(1)

    assert delivered == [ui_thread]
    assert cloud.clear_calls == 1
    assert cloud.revoke_remote_values == [False]
    assert bridge._v2_pending_session_loss["reason_code"] == "session_lost"
    assert bridge._v2_pending_session_loss["diagnostics_id"]
    assert "late heartbeat failure" not in str(bridge._v2_pending_session_loss)


def test_change_password_rejects_empty(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient, CloudPasswordChangeError

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    for current, new in (("", "NewPass1!"), ("oldpw", "")):
        with pytest.raises(CloudPasswordChangeError) as caught:
            client.change_password(current, new)
        assert caught.value.code == "password_fields_required"
    db.close()
