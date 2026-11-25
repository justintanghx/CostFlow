from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from costflow.db import open_db
from costflow.services.cloud import CloudClient, CloudSessionReadyError


def receipt(*, permitted=True):
    return {
        "status": "authenticated",
        "access_token": "cf_lark_mock_costflow_token",
        "session_id": "mock-session-id",
        "expires_in": 3600,
        "business_access": permitted,
        "user": {
            "user_id": "new-user",
            "display_name": "Employee",
            "role": "editor" if permitted else "pending_permissions",
            "org_id": "company",
            "project_ids": ["p1"] if permitted else [],
            "force_password_change": False,
        },
    }


def test_lark_handoff_requires_fresh_proof_and_preserves_login_ownership(tmp_path, monkeypatch):
    from costflow.services import business_api_client as api

    db = open_db(str(tmp_path / "device.db"))
    cloud = CloudClient(db)
    result = receipt()
    proof = deepcopy(result["user"])
    monkeypatch.setattr(
        api,
        "build_business_api_client",
        lambda *args, **kwargs: SimpleNamespace(
            auth_me=lambda: proof, _base_url="https://costflow.example/business-api"
        ),
    )
    monkeypatch.setattr(
        api,
        "build_business_api_client_from_cloud",
        lambda *args: SimpleNamespace(auth_me=lambda: proof),
    )
    monkeypatch.setattr(
        cloud, "_ensure_client", lambda: pytest.fail("Lark must not hydrate a GoTrue SDK session")
    )
    proof["display_name"] = "Fresh Employee"
    proof["avatar_url"] = "https://image.larksuitecdn.com/fresh"
    cloud.reserve_login_attempt("first")
    cloud.reserve_login_attempt("newer")
    with pytest.raises(CloudSessionReadyError, match="cancelled|superseded"):
        cloud.accept_lark_login(result, attempt_id="first")
    assert not cloud.is_session_ready
    ready = cloud.accept_lark_login(result, attempt_id="newer")
    assert ready["active"] is True
    assert ready["display_name"] == "Fresh Employee"
    assert ready["avatar_url"].endswith("/fresh")
    assert cloud._access_token() == result["access_token"]
    assert cloud.session_id() == result["session_id"]
    assert cloud.current_role() == "editor"
    assert cloud._business_refresh_token == ""
    assert cloud.session_heartbeat()["user_id"] == "new-user"
    proof["role"] = "guest"
    with pytest.raises(CloudSessionReadyError, match="scope changed"):
        cloud.session_heartbeat()
    cloud.clear_live_session()
    assert not cloud.is_session_ready
    db.close()


def test_pending_or_changed_identity_is_never_published_to_business_runtime(tmp_path, monkeypatch):
    from costflow.services import business_api_client as api

    db = open_db(str(tmp_path / "device.db"))
    cloud = CloudClient(db)
    cloud.reserve_login_attempt("attempt")
    with pytest.raises(CloudSessionReadyError, match="permissions are pending"):
        cloud.accept_lark_login(receipt(permitted=False), attempt_id="attempt")
    monkeypatch.setattr(
        api,
        "build_business_api_client",
        lambda *args, **kwargs: SimpleNamespace(
            auth_me=lambda: {**receipt()["user"], "user_id": "another-user"}
        ),
    )
    with pytest.raises(CloudSessionReadyError, match="identity proof changed"):
        cloud.accept_lark_login(receipt(), attempt_id="attempt")
    assert not cloud.is_session_ready
    db.close()


@pytest.mark.parametrize("permitted", [False, True])
def test_worker_uses_system_browser_transaction_and_publishes_only_mapped_sessions(
    qapp, monkeypatch, permitted
):
    from costflow.workers import lark_login as worker_module

    events = []
    result = receipt(permitted=permitted)
    url = "https://accounts.larksuite.com/open-apis/authen/v1/authorize?" + urlencode(
        {"state": "random-state", "code_challenge": "challenge", "code_challenge_method": "S256"}
    )

    class Client:
        db = None

        def reserve_login_attempt(self, attempt):
            self.attempt = attempt

        def _require_active_login_attempt(self, attempt):
            assert attempt == self.attempt

        def cancel_login_attempt(self, attempt):
            events.append("cancel")

        def accept_lark_login(self, incoming, **kwargs):
            assert incoming is result
            events.append("publish")
            return {"active": True}

    api = SimpleNamespace(
        _base_url="https://costflow.example/business-api",
        lark_login_start=lambda: {
            "authorization_url": url,
            "poll_secret": "poll-secret",
            "expires_in": 300,
        },
        lark_login_poll=lambda secret: (
            result if secret == "poll-secret" else pytest.fail("wrong transaction secret")
        ),
    )
    monkeypatch.setattr(worker_module, "build_business_api_client", lambda *args, **kwargs: api)
    worker = worker_module.LarkLoginWorker(Client())
    browsers, ready, errors = [], [], []
    worker.browser_requested.connect(browsers.append)
    worker.ready.connect(ready.append)
    worker.failed.connect(lambda *args: errors.append(args))
    worker.run()
    assert browsers == [url]
    assert not errors
    assert bool(ready[0].get("permissions_pending")) is not permitted
    assert ("publish" in events) is permitted
    worker._receipt = None


def test_worker_cancellation_and_untrusted_browser_target_do_not_publish(qapp, monkeypatch):
    from costflow.workers import lark_login as worker_module

    client = SimpleNamespace(
        db=None,
        reserve_login_attempt=lambda attempt: None,
        cancel_login_attempt=lambda attempt: True,
    )
    calls = []
    monkeypatch.setattr(
        worker_module, "build_business_api_client", lambda *args, **kwargs: calls.append(True)
    )
    cancelled = worker_module.LarkLoginWorker(client)
    cancelled.cancel_attempt()
    cancelled.run()
    assert not calls
    monkeypatch.setattr(
        worker_module,
        "build_business_api_client",
        lambda *args, **kwargs: SimpleNamespace(
            _base_url="https://costflow.example",
            lark_login_start=lambda: {
                "authorization_url": "https://attacker.example/authorize",
                "poll_secret": "secret",
                "expires_in": 300,
            },
        ),
    )
    worker = worker_module.LarkLoginWorker(client)
    browsers, errors = [], []
    worker.browser_requested.connect(browsers.append)
    worker.failed.connect(lambda *args: errors.append(args))
    worker.run()
    assert not browsers
    assert errors == [("lark_login_failed", "")]


def test_pending_dialog_has_no_business_entry_and_lark_login_defaults_visible(
    qapp, tmp_path, monkeypatch, request
):
    from costflow.services.i18n import current_language, set_language
    from costflow.views import lark_login_dialog
    from costflow.views.cloud_login_dialog import LoginForm
    from costflow.views.lark_login_dialog import LarkPermissionsPendingDialog

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    monkeypatch.setattr(lark_login_dialog, "revoke_lark_receipt", lambda *args: (True, ""))
    db = open_db(str(tmp_path / "device.db"))
    cloud = CloudClient(db)
    form = LoginForm(cloud)
    assert not form.btn_lark.isHidden()
    form.cancel_login()
    form.deleteLater()
    cloud._save_setting("cloud.lark_login_enabled", "0")
    disabled_form = LoginForm(cloud)
    assert disabled_form.btn_lark.isHidden()
    disabled_form.cancel_login()
    disabled_form.deleteLater()
    cloud._save_setting("cloud.lark_login_enabled", "invalid")
    invalid_form = LoginForm(cloud)
    assert invalid_form.btn_lark.isHidden()
    invalid_form.cancel_login()
    invalid_form.deleteLater()
    cloud._save_setting("cloud.lark_login_enabled", "1")
    enabled_form = LoginForm(cloud)
    assert not enabled_form.btn_lark.isHidden()
    enabled_form.cancel_login()
    enabled_form.deleteLater()
    dialog = LarkPermissionsPendingDialog(db, receipt(permitted=False))
    assert "权限" in dialog.status_label.text() or "permissions" in dialog.status_label.text()
    assert not cloud.is_session_ready
    dialog.reject()
    from PyQt6.QtTest import QTest

    for _ in range(50):
        qapp.processEvents()
        if dialog._receipt is None:
            break
        QTest.qWait(10)
    assert dialog._receipt is None
    db.close()


def test_lark_status_changes_close_existing_desktop_authority():
    from costflow.app.controllers.cloud_authority import _is_terminal_cloud_session_error
    from costflow.services.cloud import is_temporary_session_failure

    assert _is_terminal_cloud_session_error(
        SimpleNamespace(code="lark_membership_or_permissions_changed")
    )
    assert _is_terminal_cloud_session_error(SimpleNamespace(code="lark_session_invalid_or_expired"))
    assert not _is_terminal_cloud_session_error(SimpleNamespace(code="lark_unavailable"))
    assert not _is_terminal_cloud_session_error(SimpleNamespace(code="lark_proof_indeterminate"))
    assert not _is_terminal_cloud_session_error(SimpleNamespace(code="lark_directory_incomplete"))
    assert is_temporary_session_failure(SimpleNamespace(code="lark_unavailable"))


@pytest.mark.parametrize("code", ["lark_login_disabled", "network_error"])
def test_pending_signout_failure_is_visible_and_retryable(qapp, monkeypatch, code):
    from PyQt6.QtTest import QTest

    from costflow.services.business_api_client import BusinessApiAuthError, BusinessApiUnavailable
    from costflow.views import lark_login_dialog
    from costflow.workers import lark_login

    attempts = []

    def logout():
        attempts.append(True)
        if len(attempts) == 1:
            error = BusinessApiUnavailable if code == "network_error" else BusinessApiAuthError
            raise error("mock failure", code=code, diagnostics_id="mock-diagnostic")
        return {"ok": True}

    monkeypatch.setattr(
        lark_login,
        "build_business_api_client",
        lambda *args, **kwargs: SimpleNamespace(auth_logout=logout),
    )
    dialog = lark_login_dialog.LarkPermissionsPendingDialog(None, receipt(permitted=False))
    dialog.reject()
    for _ in range(50):
        qapp.processEvents()
        if not dialog._signing_out:
            break
        QTest.qWait(10)
    assert dialog._receipt is not None
    assert dialog.logout_button.isEnabled()
    assert "mock-diagnostic" in dialog.status_label.text()
    dialog.reject()
    for _ in range(50):
        qapp.processEvents()
        if dialog._receipt is None:
            break
        QTest.qWait(10)
    assert dialog._receipt is None


@pytest.mark.parametrize(
    "code,success",
    [
        ("session_revoked", True),
        ("session_unknown", True),
        ("lark_login_disabled", False),
        ("lark_session_invalid_or_expired", True),
        ("lark_unavailable", False),
    ],
)
def test_signout_distinguishes_confirmed_revocation_from_uncertain_failure(
    monkeypatch, code, success
):
    from costflow.services.business_api_client import BusinessApiAuthError
    from costflow.workers import lark_login

    def logout():
        raise BusinessApiAuthError("mock failure", code=code, diagnostics_id="mock-diagnostic")

    monkeypatch.setattr(
        lark_login,
        "build_business_api_client",
        lambda *args, **kwargs: SimpleNamespace(auth_logout=logout),
    )
    assert lark_login.revoke_lark_receipt(None, receipt()) == (
        success,
        "" if success else "mock-diagnostic",
    )


def test_avatar_urls_are_public_lark_https_only():
    from costflow.views.shell.user_avatar import allowed_avatar_url
    assert allowed_avatar_url('https://s1-imfile.feishucdn.com/avatar.png')
    assert allowed_avatar_url('https://image.larksuitecdn.com/avatar.png')
    for url in ('http://image.larksuitecdn.com/a', 'https://127.0.0.1/a',
                'https://image.larksuitecdn.com.evil.test/a',
                'https://user:password@image.larksuitecdn.com/a',
                'https://image.larksuitecdn.com:8443/a'):
        assert not allowed_avatar_url(url)


def test_session_profile_resets_between_accounts():
    from costflow.services.session import SessionContext
    session = SessionContext()
    session.apply_login(user_id='employee', display_name='Employee', avatar_url='https://image.larksuitecdn.com/a')
    assert session.label == 'Employee'
    assert session.avatar_url
    session.apply_login(user_id='other', username='Other')
    assert session.label == 'Other'
    assert session.avatar_url == ''
    session.reset_local()
    assert session.avatar_url == ''


def test_lark_avatar_does_not_change_authority_proof():
    from dataclasses import replace

    from business_api.lark_provider import LarkEmployee, LarkIdentity
    from tests.test_lark_login import Harness
    harness = Harness()
    employee = LarkEmployee(LarkIdentity('company-tenant', 'app-test', 'employee-open-id'), ())
    updated = replace(employee, display_name='New name', avatar_url='https://image.larksuitecdn.com/new')
    assert harness.service._proof_hash(employee, 'employee') == harness.service._proof_hash(updated, 'employee')
    assert harness.service._user(updated, 'employee').avatar_url.endswith('/new')


def test_profile_repaints_sidebar_and_account_without_network(qapp):
    from PyQt6.QtWidgets import QToolButton, QWidget

    from costflow.app.controllers.navigation import NavigationMixin
    from costflow.services.session import SessionContext
    from costflow.views.cloud_login_dialog import _apply_session
    from costflow.views.shell.primary_sidebar import PrimarySidebar

    class Window(QWidget, NavigationMixin):
        pass

    window = Window()
    window.session = SessionContext()
    window._v2_sidebar = PrimarySidebar(window)
    window._v2_account_btn = QToolButton(window)
    _apply_session(window, 'employee', 'opaque-id', role='editor', offline=False,
                   display_name='Company Employee', avatar_url='')
    assert window._v2_sidebar.lbl_user.text() == 'Company Employee'
    assert window._v2_account_btn.text() == 'Company Employee'
    assert not window._v2_account_btn.icon().isNull()
    _apply_session(window, 'other', 'Other', role='guest', offline=False)
    assert window._v2_sidebar.lbl_user.text() == 'Other'
    assert window.session.avatar_url == ''
    window.deleteLater()


def test_avatar_decodes_bounded_image_and_ignores_old_account(qapp):
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    from PyQt6.QtNetwork import QNetworkReply
    from PyQt6.QtWidgets import QWidget

    from costflow.views.shell.user_avatar import UserAvatar

    parent = QWidget()
    published = []
    loader = UserAvatar(parent, published.append)
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(QColor('red'))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, 'PNG')
    deleted = []
    reply = SimpleNamespace(error=lambda: QNetworkReply.NetworkError.NoError,
                            attribute=lambda _: 200, readAll=lambda: buffer.data(),
                            deleteLater=lambda: deleted.append(True))
    key = ('employee', 'https://image.larksuitecdn.com/a')
    loader._key, loader._reply = key, reply
    loader._finish(reply, key)
    assert len(published) == 1
    assert published[0].toImage().pixelColor(17, 17).red() == 255
    loader._key = ('another', '')
    loader._reply = reply
    loader._finish(reply, key)
    assert len(published) == 1
    assert len(deleted) == 2
    parent.deleteLater()


def test_lark_handoff_keeps_oauth_profile_when_directory_omits_display_fields(tmp_path, monkeypatch):
    from costflow.services import business_api_client as api

    db = open_db(str(tmp_path / 'device.db'))
    cloud = CloudClient(db)
    result = receipt()
    result['user']['avatar_url'] = 'https://image.larksuitecdn.com/oauth'
    proof = {**result['user'], 'display_name': '', 'avatar_url': ''}
    monkeypatch.setattr(api, 'build_business_api_client', lambda *args, **kwargs: SimpleNamespace(
        auth_me=lambda: proof, _base_url='https://costflow.example/business-api'))
    cloud.reserve_login_attempt('attempt')
    ready = cloud.accept_lark_login(result, attempt_id='attempt')
    assert ready['display_name'] == 'Employee'
    assert ready['avatar_url'].endswith('/oauth')
    assert cloud.current_username() == 'Employee'
    assert proof['display_name'] == ''  # Do not mutate the authoritative response.
    cloud.clear_live_session()
    db.close()


def test_verified_lark_login_unlocks_packaged_edition_without_another_http_request(tmp_path, monkeypatch):
    import base64
    import sqlite3

    from costflow.services import business_api_client, packaged_business_database
    from costflow.services.business_edition_crypto import FORMAT, key_id, org_key
    from tests.test_cloud_runtime import _Protector

    seed = tmp_path / "seed.sqlite"
    packet = receipt()
    account = packet["user"]["user_id"]
    org = packet["user"]["org_id"]
    key = org_key(b"k" * 32, org)
    expected = key_id(key)
    with sqlite3.connect(seed) as sqlite:
        sqlite.execute("CREATE TABLE edition_format(format,key_id)")
        sqlite.execute("INSERT INTO edition_format VALUES (?,?)", (FORMAT, expected))
    monkeypatch.setattr(packaged_business_database, "activated_database_path", lambda: seed)
    monkeypatch.setattr(packaged_business_database, "state_dir", lambda: tmp_path)
    monkeypatch.setattr("costflow.services.business_api_read_cache.DpapiPayloadProtector", _Protector)
    def proof(*, edition_key_id):
        assert edition_key_id == expected
        return {**packet["user"], "business_edition": {"org_id": org, "user_id": account,
                                                      "key": base64.b64encode(key).decode()}}
    client = SimpleNamespace(auth_me=proof, _base_url="https://costflow.example/business-api")
    monkeypatch.setattr(business_api_client, "build_business_api_client", lambda *args, **kwargs: client)
    monkeypatch.setattr(business_api_client, "build_business_api_client_from_cloud",
                        lambda *args: pytest.fail("login proof already carried the organization key"))
    db = open_db(str(tmp_path / "device.db"))
    try:
        cloud = CloudClient(db)
        cloud.reserve_login_attempt("edition")
        ready = cloud.accept_lark_login(packet, attempt_id="edition")
        assert ready["active"] and "business_edition" not in ready and "key" not in ready
        cache = packaged_business_database.EditionKeyCache(None, _Protector(), tmp_path)
        assert cache.get(org, account, expected, cached_only=True) == key
        assert cache.get(org, "somebody-else", expected, cached_only=True) is None
    finally:
        db.close()
