"""Version and update entry available before any cloud authentication."""

from __future__ import annotations

import os
import re
import sys

from PyQt6.QtCore import QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from costflow.services.i18n import t

_BACKGROUND_UPDATES: set[object] = set()


def _retain_until_result(worker, success, failure):
    """A closing login window must not delete a live daemon worker's QObject."""
    worker.setParent(None)
    _BACKGROUND_UPDATES.add(worker)

    def release(*_args):
        _BACKGROUND_UPDATES.discard(worker)
        worker.deleteLater()

    success.connect(release)
    failure.connect(release)


def installed_application_version() -> str:
    from costflow import __version__
    from costflow.services.velopack_bridge import velopack_current_version

    return velopack_current_version() or __version__


class LoginUpdatePanel(QWidget):
    loginAvailabilityChanged = pyqtSignal(bool)

    def __init__(self, db=None, parent=None):
        super().__init__(parent)
        self._db = db
        self.current_version = installed_application_version()
        self.login_allowed = False
        self._checked = False
        self._checking = False
        self._required = False
        self._server_requires_update = False
        self.prepare_update = None
        self._downloading = False
        self._info = None
        self._checker = None
        self._worker = None
        self._check_warning = False
        self._closed = False
        self._status_key, self._status_values, self._status_cached, self._status_failure = "login.update.checking", {}, False, None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.status = QLabel(t("login.update.checking"), self)
        self.status.setWordWrap(True)
        self.status.setObjectName("Hint")
        layout.addWidget(self.status)
        self.progress = QProgressBar(self)
        self.progress.setFixedHeight(4)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        self.btn_retry = QPushButton(t("ui.update.check.title"), self)
        self.btn_retry.clicked.connect(self.check)
        buttons.addWidget(self.btn_retry)
        self.btn_update = QPushButton(t("update.action.update_now"), self)
        self.btn_update.clicked.connect(self.download)
        self.btn_update.hide()
        buttons.addWidget(self.btn_update)
        self.btn_installer = QPushButton(t("login.update.download_installer"), self)
        self.btn_installer.clicked.connect(self.open_installer)
        self.btn_installer.hide()
        buttons.addWidget(self.btn_installer)
        layout.addLayout(buttons)

    def _set_status(self, key, *, cached=False, failure=None, **values):
        self._status_key, self._status_values = key, values
        self._status_cached, self._status_failure = cached, failure
        self.retranslate()

    def retranslate(self):
        self.btn_retry.setText(t("common.retry" if self._check_warning else "ui.update.check.title"))
        self.btn_update.setText(t("update.action.update_now"))
        self.btn_installer.setText(t("login.update.download_installer"))
        message = t(self._status_key).format(**self._status_values)
        if self._status_cached:
            message = t("login.update.cached").format(status=message)
        if self._status_failure is not None:
            from costflow.services.update_apply import update_failure_message

            message += "\n" + update_failure_message(self._status_failure)
        self.status.setText(message)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._checked:
            self._checked = True
            QTimer.singleShot(0, self.check)

    def _availability(self):
        self.login_allowed = not (self._checking or self._required or self._downloading)
        self.loginAvailabilityChanged.emit(self.login_allowed)

    def check(self):
        if self._closed or self._checking or self._downloading:
            return
        from costflow.services.update_checker import UpdateCheckService, resolve_manifest_url

        self._checking = True
        self._check_warning = False
        self._set_status("login.update.checking")
        self.btn_retry.setEnabled(False)
        self._availability()
        checker = UpdateCheckService(self.current_version, resolve_manifest_url(self._db), db=self._db)
        self._checker = checker
        checker.checkFinished.connect(self._checked_update)
        checker.checkFailed.connect(self._check_failed)
        warning = getattr(checker, "checkUnavailable", None)
        if warning is not None:
            warning.connect(self._check_unavailable)
        _retain_until_result(checker, checker.checkFinished, checker.checkFailed)
        checker.check_async()

    def _check_unavailable(self, _message):
        self._check_warning = True

    def _checked_update(self, info):
        if self._closed:
            return
        self._checking = False
        self._info = info
        self._required = self._server_requires_update or not bool(getattr(info, "supported", True))
        available = bool(getattr(info, "available", False))
        self.btn_retry.setEnabled(True)
        self.btn_retry.setText(t("common.retry") if self._check_warning else t("ui.update.check.title"))
        self.btn_update.setVisible(available)
        self.btn_update.setEnabled(available and bool(getattr(info, "url", "") and getattr(info, "sha256", "")))
        self.btn_installer.setVisible(self._required or available or self._check_warning)
        self.btn_installer.setEnabled(bool(self.installer_url()))
        key = "login.update.required" if self._required else "login.update.available" if available else "login.update.current"
        if self._server_requires_update and not available:
            key = "login.update.server_required"
        self._set_status(key, version=getattr(info, "latest_version", "") or self.current_version, cached=self._check_warning)
        self._availability()

    def _check_failed(self, _message):
        if self._closed:
            return
        self._checking = False
        self._check_warning = True
        self.btn_retry.setEnabled(True)
        self.btn_retry.setText(t("common.retry"))
        self.btn_installer.show()
        self.btn_installer.setEnabled(bool(self.installer_url()))
        self._set_status("login.update.check_failed" if self.installer_url() else "login.update.latest_unknown")
        # A remembered mandatory decision survives a failed retry. Otherwise
        # the authentication API still enforces its own supported-version floor.
        self._availability()

    def require_update(self):
        self._server_requires_update = True
        self._required = True
        self._set_status("login.update.server_required")
        self.btn_installer.show()
        self._availability()
        self.check()

    def installer_url(self):
        from costflow.services.update_checker import resolve_manifest_url

        version = str(getattr(self._info, "latest_version", "") or "")
        if re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version) is None:
            return ""
        if self._server_requires_update and not bool(getattr(self._info, "available", False)):
            return ""
        from costflow.services import github_channel

        source = resolve_manifest_url(self._db)
        if github_channel.is_channel(getattr(self._info, "url", "") or source):
            return github_channel.GUIDE
        if github_channel.is_channel(source):
            from costflow.services.update_checker import DEFAULT_MANIFEST_URL

            source = DEFAULT_MANIFEST_URL
        root = source.rsplit("/", 1)[0].rstrip("/")
        if not root.endswith("/velopack"):
            root += "/velopack"
        return f"{root}/CostFlow-Full-Setup-{version}.exe"

    def open_installer(self):
        url = self.installer_url()
        if not url:
            self._set_status("login.update.latest_unknown")
            return
        if not QDesktopServices.openUrl(QUrl(url)):
            self._set_status("login.update.browser_failed", url=url)

    def download(self):
        if self._downloading or self._info is None:
            return
        if not getattr(sys, "frozen", False):
            self.open_installer()
            return
        from costflow.services.update_checker import UpdateDownloadWorker

        self._downloading = True
        self._availability()
        self.btn_update.setEnabled(False)
        self.btn_retry.setEnabled(False)
        self._set_status("ui.update.download.in_progress")
        self.progress.setRange(0, 0)
        self.progress.show()
        worker = UpdateDownloadWorker(self._info, self)
        self._worker = worker
        worker.progress.connect(self._download_progress)
        worker.finished.connect(self._downloaded)
        worker.failed.connect(self._download_failed)
        _retain_until_result(worker, worker.finished, worker.failed)
        worker.start()

    def _download_progress(self, done, total):
        self.progress.setRange(0, 100 if total > 0 else 0)
        if total > 0:
            self.progress.setValue(int(done * 100 / total))

    def _downloaded(self, payload):
        if self._closed:
            return
        self._set_status("ui.update.install.in_progress")
        self.progress.setRange(0, 0)
        try:
            if callable(self.prepare_update) and not self.prepare_update():
                self._download_failed(None)
                self._set_status("login.update.wait_for_work")
                return
            if self._worker.is_velopack:
                from costflow.services.velopack_bridge import vp_spawn_apply

                vp_spawn_apply(payload, wait_pid=os.getpid(), silent=False)
            else:
                from costflow.services.update_apply import (
                    current_exe_name,
                    current_install_dir,
                    stage_and_relaunch,
                )

                stage_and_relaunch(payload, current_install_dir(), current_exe_name())
        except Exception as exc:
            from costflow.services.error_guard import record_error_diagnostic

            self._download_failed({"diagnostics_id": record_error_diagnostic(exc, context="login_update.apply")})
            return
        # Startup has no business workers; re-login also drains the owner's
        # windows and workers before the verified updater is allowed to apply.
        QTimer.singleShot(1500, lambda: os._exit(0))

    def _download_failed(self, failure):
        if self._closed:
            return
        self._downloading = False
        self.progress.hide()
        self.btn_update.setEnabled(True)
        self.btn_retry.setEnabled(True)
        self.btn_installer.show()
        self.btn_installer.setEnabled(bool(self.installer_url()))
        values = dict(failure) if isinstance(failure, dict) else {}
        diagnostic = str(values.get("diagnostics_id") or "")
        safe_failure = {"reason_code": str(values.get("reason_code") or "unexpected")}
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", diagnostic):
            safe_failure["diagnostics_id"] = diagnostic
        self._set_status("login.update.download_failed", failure=safe_failure)
        self._availability()

    def cancel(self):
        self._closed = True
