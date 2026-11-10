"""The real login surface exposes version and updates before authentication."""

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QLabel


def _login_client():
    return SimpleNamespace(db=None, is_configured=True, remembered_user=lambda: None,
                           remembered_password=lambda: None)


@pytest.fixture(autouse=True)
def local_update_feed(monkeypatch):
    from costflow.services import update_checker
    from costflow.views.login_update_panel import installed_application_version

    monkeypatch.setattr(update_checker, "fetch_manifest",
                        lambda *_args, **_kwargs: {"latest_version": installed_application_version()})


def test_login_shows_installed_version_before_authentication(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    import costflow
    from costflow.services import velopack_bridge
    from costflow.views.shell.login_window import LoginWindow

    monkeypatch.setattr(costflow, "__version__", "0.0.1")
    monkeypatch.setattr(velopack_bridge, "velopack_current_version", lambda: "9.7.1")
    dialog = LoginWindow(_login_client())
    try:
        dialog.show()
        qapp.processEvents()
        assert any("9.7.1" in label.text() and label.isVisible() for label in dialog.findChildren(QLabel))
    finally:
        dialog.close()


def test_failed_check_is_visible_and_never_guesses_an_old_installer(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.services import update_checker
    from costflow.views.shell.login_window import LoginWindow

    monkeypatch.setattr(update_checker.UpdateCheckService, "check_async", lambda self: self.checkFailed.emit("offline"))
    dialog = LoginWindow(_login_client())
    dialog.show()
    qapp.processEvents()
    try:
        panel = dialog.form.update_panel
        assert panel.status.isVisible() and panel.btn_retry.isEnabled()
        assert panel.btn_installer.isVisible() and not panel.btn_installer.isEnabled()
        assert panel.installer_url() == ""
        assert dialog.form.btn_login.isEnabled()  # The server still checks its floor.
        panel.require_update()
        assert not dialog.form.btn_login.isEnabled()  # Failed retry cannot erase a 426.
    finally:
        dialog.close()


def test_server_version_rejection_reaches_pre_auth_update_without_admitting_session(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.services import update_checker
    from costflow.services.business_api_client import BusinessApiClientVersionError
    from costflow.services.updater import check_for_update
    from costflow.views.shell.login_window import LoginWindow
    from tests.test_cloud_login_session_ready import _wait

    checks = []

    def checked(checker):
        checks.append(checker)
        checker.checkFinished.emit(check_for_update({"latest_version": checker._current}, checker._current))

    monkeypatch.setattr(update_checker.UpdateCheckService, "check_async", checked)
    client = _login_client()

    def rejected(*_args, **_kwargs):
        raise BusinessApiClientVersionError("version unsupported")

    client.login_and_establish_session = rejected
    dialog = LoginWindow(client)
    dialog.show()
    qapp.processEvents()
    form = dialog.form
    submitted = []
    form.submitted.connect(lambda: submitted.append(True))
    try:
        form.edt_username.setText("example")
        form.edt_password.setText("example")
        form.btn_login.click()
        assert _wait(qapp, lambda: form._login_worker is None)
        assert len(checks) == 2 and not submitted
        assert form.update_panel._server_requires_update
        assert not form.btn_login.isEnabled()
        assert form.lbl_error.isVisible()
    finally:
        dialog.close()


def test_update_button_runs_existing_download_worker_and_apply_helper_before_login(qapp, monkeypatch, tmp_path, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    import sys

    from costflow.services import update_checker, velopack_bridge
    from costflow.services.updater import check_for_update
    from costflow.views import login_update_panel
    from costflow.views.shell.login_window import LoginWindow
    from tests.test_cloud_login_session_ready import _wait

    package = str(tmp_path / "CostFlow-9.9.9-full.nupkg")
    calls, timers = [], []
    monkeypatch.setattr(update_checker.UpdateCheckService, "check_async", lambda self: None)
    dialog = LoginWindow(_login_client())
    dialog.show()
    qapp.processEvents()
    panel = dialog.form.update_panel
    panel._checked_update(check_for_update({"latest_version": "9.9.9", "url": "https://example.invalid/velopack",
                                           "sha256": "a" * 64}, "2.3.0"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(velopack_bridge, "is_velopack_installed", lambda: True)
    monkeypatch.setattr(velopack_bridge, "vp_download", lambda url: (calls.append(("download", url)) or package))
    monkeypatch.setattr(velopack_bridge, "vp_spawn_apply", lambda path, **kwargs: calls.append(("apply", path, kwargs)))
    original_timer = login_update_panel.QTimer.singleShot
    monkeypatch.setattr(login_update_panel.QTimer, "singleShot",
                        lambda delay, callback: timers.append(delay) if delay == 1500 else original_timer(delay, callback))
    panel.prepare_update = lambda: (calls.append(("prepared",)) or True)
    try:
        panel.btn_update.click()
        assert _wait(qapp, lambda: bool(timers))
        assert [call[0] for call in calls] == ["download", "prepared", "apply"]
        assert calls[-1][1] == package and calls[-1][2]["silent"] is False
        assert not dialog.form.btn_login.isEnabled()
        assert panel.installer_url().endswith("/velopack/CostFlow-Full-Setup-9.9.9.exe")
    finally:
        dialog.close()


def test_cancelled_update_surface_cannot_apply_late_download(qapp, monkeypatch):
    from costflow.services import velopack_bridge
    from costflow.views.login_update_panel import LoginUpdatePanel

    panel = LoginUpdatePanel()
    panel._worker = SimpleNamespace(is_velopack=True)
    monkeypatch.setattr(velopack_bridge, "vp_spawn_apply", lambda *_args, **_kwargs: pytest.fail("closed surface applied update"))
    panel.cancel()
    panel._downloaded("late-package")
    panel.close()


def test_login_update_failure_keeps_diagnostic_and_retry_visible(qapp):
    from costflow.views.login_update_panel import LoginUpdatePanel

    panel = LoginUpdatePanel()
    try:
        panel._download_failed({"reason_code": "integrity_failed", "diagnostics_id": "diag-update-1"})
        assert "diag-update-1" in panel.status.text()
        assert panel.btn_retry.isEnabled() and panel.btn_update.isEnabled()
        panel._download_failed({"diagnostics_id": "https://example.invalid/?secret=password"})
        assert "password" not in panel.status.text()
    finally:
        panel.close()


def test_login_starts_update_check_and_exposes_update_before_authentication(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.services import update_checker
    from costflow.services.updater import check_for_update
    from costflow.views.shell.login_window import LoginWindow

    checks = []

    class Checker(QObject):
        checkFinished = pyqtSignal(object)
        checkFailed = pyqtSignal(str)

        def __init__(self, current_version, manifest_url, parent=None, **kwargs):
            super().__init__(parent)
            self.current_version = current_version

        def check_async(self):
            checks.append(self)

    monkeypatch.setattr(update_checker, "UpdateCheckService", Checker)
    dialog = LoginWindow(_login_client())
    try:
        dialog.show()
        qapp.processEvents()
        assert len(checks) == 1
        assert not dialog.form.btn_login.isEnabled()
        checks[0].checkFinished.emit(check_for_update({"latest_version": "9.9.9", "url": "https://example.invalid/update.zip",
                                                     "sha256": "a" * 64}, "2.3.0"))
        qapp.processEvents()
        assert not dialog.form.btn_login.isEnabled()
        assert dialog.form.update_panel.btn_update.isVisible()
        assert dialog.form.update_panel.btn_update.isEnabled()
    finally:
        dialog.close()


def test_lark_primary_and_password_only_inside_about(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views.shell.login_window import LoginWindow

    client = _login_client()
    client._setting = lambda _key: None
    dialog = LoginWindow(client)
    try:
        dialog.show()
        qapp.processEvents()
        form = dialog.form
        assert form.btn_lark.isVisible()
        assert not form.edt_username.isVisible()
        assert not form.edt_password.isVisible()
        form.btn_about.click()
        assert not form.edt_password.isVisible()
        form.btn_native_login.click()
        assert form.edt_username.isVisible() and form.edt_password.isVisible()
        form._set_login_busy(True)
        form.btn_back_lark.click()
        assert form.stack.currentWidget() is form.about_page
        form._set_login_busy(False)
        form.btn_back_lark.click()
        assert form.btn_lark.isVisible() and not form.edt_password.isVisible()
        form.btn_about.click()
        assert not form.edt_password.isVisible()
    finally:
        dialog.close()


def test_lark_session_password_menu_hidden_but_native_retained(qapp):
    from types import SimpleNamespace

    from PyQt6.QtGui import QAction

    from costflow.app.main_window import MainWindow

    action = QAction(None)
    window = SimpleNamespace(_costflow_cloud=SimpleNamespace(is_lark_session=True),
                             _v2_change_password_action=action,
                             _v2_is_admin_user=lambda: False)
    MainWindow._v2_refresh_account_menu(window)
    assert not action.isVisible()
    window._costflow_cloud.is_lark_session = False
    MainWindow._v2_refresh_account_menu(window)
    assert action.isVisible()
