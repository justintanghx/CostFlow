"""Phase 1 (登录/权限/同步) — login-gate foundations.

These tests guard the behaviour-preserving split of the DB-open path out of the
heavy costflow warm-up (``ensure_db_only`` vs ``ensure_costflow``), and — in
later commits — the session identity and the login-gate bypasses.

They must never block on a dialog: the gate lives in ``main()`` (which the GUI
fixtures never call) and every gate path honours ``PYTEST_CURRENT_TEST``.
"""

from __future__ import annotations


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


def test_login_with_username_maps_and_remembers(tmp_path):
    """login_with_username maps username→internal email, calls GoTrue, and (on
    success) persists username + remember flag so the gate can re-admit offline.
    The password is never persisted."""
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")

    seen = {}

    class _User:
        id = "uid-1"
        email = "zhangsan@costflow.local"

    class _Resp:
        user = _User()

    class _Auth:
        def sign_in_with_password(self, creds):
            seen.update(creds)
            return _Resp()

    class _FakeClient:
        auth = _Auth()

    client._client = _FakeClient()  # _ensure_client returns this (no network)

    assert client.remembered_user() is None
    ok = client.login_with_username("ZhangSan", "secret", remember=True)
    assert ok is True
    assert seen["email"] == "zhangsan@costflow.local"  # mapped + lower-cased
    assert seen["password"] == "secret"
    assert client.is_logged_in
    assert client.current_username() == "ZhangSan"

    # Remembered identity is available for the offline gate, without a password.
    remembered = client.remembered_user()
    assert remembered is not None
    assert remembered["user_id"] == "uid-1"
    assert remembered["username"] == "ZhangSan"
    assert "password" not in remembered

    # A fresh client over the same DB restores the username + remembered identity.
    client2 = CloudClient(db)
    client2.restore_user_from_settings()
    assert client2.current_username() == "ZhangSan"
    assert client2.remembered_user()["user_id"] == "uid-1"

    # Logout clears the remember flag → no offline auto-admit next launch.
    client2.logout()
    assert client2.remembered_user() is None

    db.close()


def test_secret_protect_roundtrip():
    """The stored password survives encrypt→decrypt; ciphertext isn't the plaintext."""
    from costflow.services.cloud import _protect_secret, _unprotect_secret

    blob = _protect_secret("hunter2!")
    assert blob and "hunter2!" not in blob  # not stored in clear
    assert _unprotect_secret(blob) == "hunter2!"
    assert _unprotect_secret("") == ""
    assert _unprotect_secret("garbage") == ""


def test_login_remember_password_stores_and_clears(tmp_path):
    """remember_password=True stores the (encrypted) password for pre-fill; a plain
    remember does not; logout clears it."""
    from costflow.db import open_db
    from costflow.services.cloud import CONFIG_KEYS, CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://example.invalid", "anon-key")

    class _User:
        id = "uid-1"
        email = "justin@costflow.local"

    class _Resp:
        user = _User()

    class _Auth:
        def sign_in_with_password(self, creds):
            return _Resp()

    class _FakeClient:
        auth = _Auth()

    client._client = _FakeClient()

    # Opt into 记住密码 → password is recoverable but never stored in clear.
    assert client.login_with_username("justin", "s3cret!", remember_password=True)
    assert client.remembered_password() == "s3cret!"
    assert "s3cret!" not in (client._setting(CONFIG_KEYS["password_enc"]) or "")

    # A login without 记住密码 clears the stored password.
    assert client.login_with_username("justin", "s3cret!", remember=True)
    assert client.remembered_password() is None

    # And so does logout.
    client.login_with_username("justin", "s3cret!", remember_password=True)
    assert client.remembered_password() == "s3cret!"
    client.logout()
    assert client.remembered_password() is None
    db.close()


def test_login_gate_dialog_prefills_password_when_remembered(qapp):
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


def test_run_login_gate_bypasses_when_not_configured(qapp, tmp_path, monkeypatch):
    """Unconfigured server (offline single-machine) → gate passes, session stays local."""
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
        assert run_login_gate(w) is True
        assert w.session.is_local  # unchanged
    finally:
        w.close()


def test_run_login_gate_always_shows_dialog_even_when_remembered(qapp, tmp_path, monkeypatch):
    """A remembered user is NO LONGER silently auto-admitted — the login window is
    always shown. Under the conftest (exec→Rejected), the gate returns False and the
    session is not filled, proving no silent entry happened."""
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


def test_login_gate_dialog_prefills_remembered_and_offers_offline(qapp):
    """The dialog pre-fills the remembered username and exposes an explicit offline
    entry button; clicking it flags offline_login and accepts (no auto-admit)."""
    from PyQt6.QtWidgets import QDialog

    from costflow.views.cloud_login_dialog import LoginGateDialog

    class _Cli:
        is_configured = True

        def remembered_user(self):
            return {"user_id": "uid-9", "username": "lucy"}

    dlg = LoginGateDialog(_Cli())
    try:
        assert dlg.edt_username.text() == "lucy"  # pre-filled
        assert not dlg.btn_offline.isHidden()  # offline entry offered
        assert not dlg.offline_login
        dlg._on_offline()
        assert dlg.offline_login is True
        assert dlg.result() == QDialog.DialogCode.Accepted
    finally:
        dlg.close()


def test_run_login_gate_returns_false_when_dialog_cancelled(qapp, tmp_path, monkeypatch):
    """Configured + not remembered → modal gate shown; conftest makes exec()
    Rejected → gate returns False (main() would exit), session untouched."""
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


def test_ensure_default_config_embeds_server_without_ui(tmp_path, monkeypatch):
    """Embedded URL + anon key auto-configure the client (so the UI shows no server
    fields); an empty embedded anon key keeps the app offline (gate auto-passes)."""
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


def test_change_password_reauths_then_updates(tmp_path):
    """change_password re-authenticates with the current password, then updates."""
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client.configure("http://x", "anon")

    seen = {}

    class _User:
        id = "u1"
        email = "justin@costflow.local"

    class _Resp:
        user = _User()

    class _Auth:
        def sign_in_with_password(self, creds):
            seen["login"] = creds
            return _Resp()

        def update_user(self, attrs):
            seen["update"] = attrs
            return _Resp()

    class _Fake:
        auth = _Auth()

    client._client = _Fake()
    client._user_id = "u1"
    client._user_email = "justin@costflow.local"
    client._username = "justin"

    ok = client.change_password("oldpw", "newpw123")
    assert ok is True
    assert seen["login"]["password"] == "oldpw"  # re-auth with the current pw
    assert seen["login"]["email"] == "justin@costflow.local"
    assert seen["update"]["password"] == "newpw123"  # then update to the new pw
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


def test_change_password_rejects_empty(tmp_path):
    from costflow.db import open_db
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client._user_email = "justin@costflow.local"
    assert client.change_password("", "newpw123") is False
    assert client.change_password("oldpw", "") is False
    db.close()
