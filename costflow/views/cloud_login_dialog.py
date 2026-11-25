"""Online cloud login gates that publish only active server sessions."""

from __future__ import annotations

import math
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import (
    log_exception,
)
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t

_DETACHED_LOGIN_WORKERS: set[object] = set()


def pending_login_workers() -> tuple[object, ...]:
    """Let the application's final close keep cancelled login threads alive."""
    return tuple(_DETACHED_LOGIN_WORKERS)

_LOGIN_FAILURE_KEYS = {
    "credentials_required": "login.credentials_required.message",
    "authentication_failed": "login.authentication_failed.message",
    "login_rejected": "login.authentication_failed.message",
    "login_temporarily_locked": "login.temporarily_locked.message",
    "invalid_token": "login.authentication_failed.message",
    "session_backend_unavailable": "login.service_unavailable.message",
    "session_registration_failed": "login.service_unavailable.message",
    "session_not_active": "login.active_session_missing.message",
    "identity_incomplete": "login.identity_incomplete.message",
    "credential_protection_failed": "login.credential_protection_failed.message",
    "identity_persistence_failed": "login.identity_persistence_failed.message",
}


def _login_failure_message(reason_code: str, diagnostics_id: str = "") -> str:
    message_key = _LOGIN_FAILURE_KEYS.get(
        str(reason_code or "").strip(),
        "login.generic_failed.message",
    )
    message = _ui_t(message_key)
    clean_diagnostics_id = str(diagnostics_id or "").strip()
    if not clean_diagnostics_id:
        return message
    return _ui_t("login.failed_with_diagnostics.message").format(
        message=message,
        diagnostics_id=clean_diagnostics_id,
    )


def _password_visibility_button(edit, parent):
    button = QPushButton(_ui_t("login.show_password"), parent)
    button.setCheckable(True)
    button.setFlat(True)
    button.setAutoDefault(False)
    button.setObjectName("password_visibility")

    def toggle(shown):
        edit.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        button.setText(_ui_t("login.hide_password" if shown else "login.show_password"))

    button.toggled.connect(toggle)
    return button


def _disconnect_login_worker(worker) -> None:
    for signal_name in ("ready", "failed", "finished"):
        try:
            getattr(worker, signal_name).disconnect()
        except (AttributeError, TypeError, RuntimeError):
            pass


def _release_detached_login_worker(worker) -> None:
    _DETACHED_LOGIN_WORKERS.discard(worker)
    try:
        worker.deleteLater()
    except RuntimeError:
        pass


def _cancel_login_worker(owner) -> None:
    """Detach a closing login surface from its exact originating worker."""
    for flag_name in ("_accept_after_worker_finished", "_submit_after_worker_finished"):
        if hasattr(owner, flag_name):
            setattr(owner, flag_name, False)
    worker = getattr(owner, "_login_worker", None)
    if worker is None:
        return
    owner._login_worker = None
    _disconnect_login_worker(worker)
    try:
        worker.setParent(None)
        _DETACHED_LOGIN_WORKERS.add(worker)
        worker.finished.connect(
            lambda worker=worker: _release_detached_login_worker(worker)
        )
        cancel_attempt = getattr(worker, "cancel_attempt", None)
        if callable(cancel_attempt):
            cancel_attempt()
        else:
            worker.requestInterruption()
        worker.quit()
        stopped = not worker.isRunning()
    except RuntimeError:
        _DETACHED_LOGIN_WORKERS.discard(worker)
        return
    if stopped:
        _release_detached_login_worker(worker)


class CloudLoginDialog(QDialog):
    def __init__(self, client=None, parent=None):
        super().__init__(parent)

        self.setWindowTitle(_ui_t("ui.chrome.cloud_sync_login"))
        self.setMinimumWidth(420)
        self._client = client  # may be None
        self._login_worker = None
        self._accept_after_worker_finished = False
        self.session_result: dict[str, object] | None = None
        self._build_ui()
        self._restore_config()

    def _build_ui(self) -> None:

        outer = QVBoxLayout(self)

        intro = QLabel(
            _ui_t("ui.chrome.after_login_establishes_an_active_session_business_data_is_read_from_and_submitted_only_to_the_authoritative_cloud_service_stale_business_data_is_not_shown_while_offline_or_before_the_session_is_ready")
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        outer.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 8, 0, 0)

        self.edt_email = QLineEdit(self)
        self.edt_email.setPlaceholderText("you@example.com")
        form.addRow(_ui_t("ui.chrome.email"), self.edt_email)

        self.edt_password = QLineEdit(self)
        self.edt_password.setEchoMode(QLineEdit.EchoMode.Password)
        password_row = QHBoxLayout()
        password_row.addWidget(self.edt_password)
        password_row.addWidget(_password_visibility_button(self.edt_password, self))
        form.addRow(_ui_t("ui.chrome.password"), password_row)

        remember_row = QHBoxLayout()
        self.chk_remember = QCheckBox(_ui_t("ui.chrome.auto_login_next_time"), self)
        self.chk_remember.setChecked(True)
        remember_row.addWidget(self.chk_remember)
        remember_row.addStretch(1)
        remember_wrap = QWidget(self)
        remember_wrap.setLayout(remember_row)
        form.addRow("", remember_wrap)

        outer.addLayout(form)

        # Compatibility attributes for old tests/callers. Production endpoint
        # configuration is embedded and these controls are never shown.
        self.edt_url = QLineEdit(self)
        self.edt_url.setVisible(False)
        self.edt_anon = QLineEdit(self)
        self.edt_anon.setVisible(False)

        self.btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.btns.button(QDialogButtonBox.StandardButton.Ok).setText(_ui_t("ui.chrome.log_in"))
        self.btns.accepted.connect(self._on_login)
        self.btns.rejected.connect(self.reject)
        outer.addWidget(self.btns)

    def _restore_config(self) -> None:
        if self._client is None:
            return
        try:
            url = self._client._setting("cloud.supabase_url")  # type: ignore[attr-defined]
            key = self._client._setting("cloud.supabase_anon_key")  # type: ignore[attr-defined]
            if url:
                self.edt_url.setText(url)
            if key:
                self.edt_anon.setText(key)
        except Exception:
            pass

    def _account_creation_disabled_notice(self) -> None:
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.sign_up"),
            _ui_t("ui.chrome.account_registration_will_be_available_in_a_future_version_please_contact_your_administrator_to_set_up_a_supabase_account"),
        )

    def _on_login(self) -> None:
        if self._login_worker is not None:
            return
        if self._client is None:
            QMessageBox.warning(
                self,
                _ui_t("login.failed.title"),
                _ui_t("login.service_unavailable.message"),
            )
            return

        email = self.edt_email.text().strip()
        pwd = self.edt_password.text()
        if not email or not pwd:
            QMessageBox.information(self, _ui_t("login.fields_required.title"), _ui_t("ui.chrome.please_fill_in_both_email_and_password_before_logging_in"))
            return

        from costflow.workers.cloud_session import CloudSessionLoginWorker

        self._accept_after_worker_finished = False
        self.btns.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        worker = CloudSessionLoginWorker(
            self._client,
            email,
            pwd,
            remember=self.chk_remember.isChecked(),
            remember_password=False,
            parent=self,
        )
        self._login_worker = worker
        worker.ready.connect(
            lambda result, worker=worker: self._legacy_login_ready(worker, result)
        )
        worker.failed.connect(
            lambda message, diagnostics_id, worker=worker: self._legacy_login_failed(
                worker,
                message,
                diagnostics_id,
            )
        )
        worker.finished.connect(lambda worker=worker: self._login_worker_finished(worker))
        worker.start()

    def _legacy_login_ready(self, worker, result: object) -> None:
        if worker is not self._login_worker:
            return
        if not isinstance(result, dict) or result.get("active") is not True:
            self._legacy_login_failed(worker, "session_not_active", "")
            return
        self.session_result = dict(result)
        self.btns.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        self._accept_after_worker_finished = True

    def _legacy_login_failed(self, worker, reason_code: str, diagnostics_id: str) -> None:
        if worker is not self._login_worker:
            return
        self.btns.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        QMessageBox.warning(
            self,
            _ui_t("login.failed.title"),
            _login_failure_message(reason_code, diagnostics_id),
        )

    def _login_worker_finished(self, worker) -> None:
        if worker is not self._login_worker:
            return
        should_accept = self._accept_after_worker_finished
        self._accept_after_worker_finished = False
        if should_accept:
            complete_attempt = getattr(worker, "complete_attempt", None)
            if callable(complete_attempt):
                should_accept = bool(complete_attempt())
        self._login_worker = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass
        if should_accept:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.login_successful"),
                _ui_t("ui.chrome.cloud_account_logged_in"),
            )
            self.accept()

    def reject(self) -> None:
        _cancel_login_worker(self)
        super().reject()

    def closeEvent(self, event) -> None:
        _cancel_login_worker(self)
        super().closeEvent(event)


# 浅色「高级感」登录表单（大改造 Part1 Phase2）：白底漂浮卡片(#Gate 圆角+细边)，圆润浅灰
# 输入框、绿色主按钮 + 绿色点缀。左白右深 → 与右侧深色看板形成对比(owner 要的「对比感」)。
_GATE_QSS = """
#Gate { background: #FFFFFF; border-radius: 20px; border: 1px solid #EAECF0; }
#Brand { font-size: 17px; font-weight: 700; color: #1C2430; }
#ModeLink { border: none; background: transparent; color: #8A93A3; font-size: 13px; padding: 4px 6px; }
#ModeLink:hover { color: #1C2430; }
#Heading { font-size: 26px; font-weight: 700; color: #1C2430; }
#Subtitle { font-size: 14px; color: #667085; }
#SecondaryLink { background: transparent; border: none; color: #667085; font-size: 12px; padding: 5px 8px; }
#SecondaryLink:hover { color: #107C41; background: #F2F8F4; border-radius: 6px; }
#SecondaryLink:disabled { color: #98A2B3; }
#Pill { background: #F2F4F7; border-radius: 14px; border: 1.5px solid #E6EAF0; }
#PillIcon { font-size: 15px; color: #9AA4B2; }
#PillEdit { background: transparent; border: none; font-size: 14px; color: #1C2430; }
#Forgot { border: none; background: transparent; color: #107C41; font-size: 12px; }
#Forgot:hover { color: #0C5F32; }
#Primary { background: #16A34A; color: #FFFFFF; border: none; border-radius: 10px; font-size: 15px; font-weight: 700; }
#Primary:hover { background: #15924A; }
#Primary:pressed { background: #0E7C3A; }
#Primary:disabled { background: #CFE6D8; color: #FFFFFF; }
#Error { color: #D92D20; font-size: 13px; }
#Hint { color: #8A93A3; font-size: 12px; }
QCheckBox { color: #4A5568; font-size: 13px; spacing: 7px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid #C9D2DE; background: #FFFFFF; }
QCheckBox::indicator:checked { background: #16A34A; border-color: #16A34A; }
"""


class LoginForm(QWidget):
    """可复用的 Phase 9A 登录表单 —— 现代 pill 卡片。

    Apple / Windows-11-flavoured: rounded pill inputs, a clean primary button and
    no public sign-up/account-request entry. The server URL + anon key are
    **never** shown — they are baked into the build (see
    :meth:`CloudClient.ensure_default_config`). Login defers to
    ``CloudClient.login_with_username``.

    抽成独立 ``QWidget`` 让旧的小弹窗 :class:`LoginGateDialog` 与新的整屏分栏
    :class:`costflow.views.shell.login_window.LoginWindow` 复用同一套认证逻辑。
    登录并完成活动会话登记后发 :attr:`submitted`，由宿主接住 ``accept()``。
    """

    submitted = pyqtSignal()

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._login_worker = None
        self._login_busy = False
        self._login_retry_deadline = 0.0
        self._login_failure_base = ""
        self._login_failure_status = {}
        self._login_retry_timer = QTimer(self)
        self._login_retry_timer.setInterval(1000)
        self._login_retry_timer.timeout.connect(self._refresh_login_failure)
        self._submit_after_worker_finished = False
        self.session_result: dict[str, object] | None = None
        self.offline_login = False
        self.setObjectName("Gate")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_GATE_QSS)
        self.setMinimumWidth(360)
        self.setMaximumWidth(460)
        from costflow.services.ui_language_preferences import apply_saved_language

        try:
            apply_saved_language(getattr(client, "db", None))
        except Exception as error:
            log_exception(error, context="login.language_preferences")
        self._build_ui()
        from costflow.services.i18n import add_listener, remove_listener

        self._language_listener = self.retranslate
        add_listener(self._language_listener)
        self.destroyed.connect(lambda *_: remove_listener(self._language_listener))

    def _pill(self, icon: str, placeholder: str, *, password: bool = False):
        frame = QFrame(self)
        frame.setObjectName("Pill")
        frame.setFixedHeight(46)
        h = QHBoxLayout(frame)
        h.setContentsMargins(16, 0, 16, 0)
        h.setSpacing(10)
        lbl = QLabel(icon, frame)
        lbl.setObjectName("PillIcon")
        h.addWidget(lbl)
        edit = QLineEdit(frame)
        edit.setObjectName("PillEdit")
        edit.setPlaceholderText(placeholder)
        if password:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
        h.addWidget(edit, 1)
        if password:
            h.addWidget(_password_visibility_button(edit, frame))
        return frame, edit

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(30, 26, 30, 26)
        outer.setSpacing(16)

        # Header: logo + brand.
        header = QHBoxLayout()
        header.setSpacing(8)
        try:
            from costflow.paths import asset_path

            pix = QPixmap(asset_path("logo.png"))
            if not pix.isNull():
                logo = QLabel(self)
                logo.setPixmap(pix.scaledToHeight(24, Qt.TransformationMode.SmoothTransformation))
                header.addWidget(logo)
        except Exception:
            pass
        brand = QLabel("CostFlow X", self)
        brand.setObjectName("Brand")
        header.addWidget(brand)
        header.addStretch(1)
        self.btn_language = QPushButton("中文 / EN", self)
        self.btn_language.setAutoDefault(False)
        self.btn_language.setObjectName("SecondaryLink")
        self.btn_language.setFlat(True)
        self.btn_language.clicked.connect(self._toggle_language)
        header.addWidget(self.btn_language)
        outer.addLayout(header)

        from costflow.views.login_update_panel import (
            LoginUpdatePanel,
            installed_application_version,
        )

        self.lbl_version = QLabel(_ui_t("login.current_version").format(version=installed_application_version()), self)
        self.lbl_version.setObjectName("Hint")
        outer.addWidget(self.lbl_version)

        self.lbl_heading = QLabel(_ui_t("ui.chrome.log_in"), self)
        self.lbl_heading.setObjectName("Heading")
        outer.addWidget(self.lbl_heading)
        self.lbl_sub = QLabel(_ui_t("login.welcome.subtitle"), self)
        self.lbl_sub.setObjectName("Subtitle")
        self.lbl_sub.setWordWrap(True)
        outer.addWidget(self.lbl_sub)

        outer.addSpacing(4)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_signin_page())
        outer.addWidget(self.stack)
        self.btn_about = QPushButton(_ui_t("about.title"), self)
        self.btn_about.setAutoDefault(False)
        self.btn_about.setObjectName("SecondaryLink")
        self.btn_about.setFlat(True)
        self.btn_about.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about.clicked.connect(self._show_login_about)
        outer.addWidget(self.btn_about, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.lbl_login_progress = QLabel(_ui_t("login.progress.authenticating"), self)
        self.lbl_login_progress.setObjectName("Hint")
        self.lbl_login_progress.setVisible(False)
        outer.addWidget(self.lbl_login_progress)
        self.login_progress = QProgressBar(self)
        self.login_progress.setRange(0, 0)
        self.login_progress.setTextVisible(False)
        self.login_progress.setFixedHeight(4)
        self.login_progress.setVisible(False)
        outer.addWidget(self.login_progress)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setObjectName("Error")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        self.update_panel = LoginUpdatePanel(getattr(self._client, "db", None), self)
        self.update_panel.loginAvailabilityChanged.connect(self._update_login_availability)
        self.update_panel.btn_retry.setObjectName("SecondaryLink")
        self.update_panel.btn_retry.setFlat(True)
        outer.addSpacing(4)
        outer.addWidget(self.update_panel)
        self._update_login_availability()

        self._prefill_remembered()
        self.btn_lark.setFocus()

    def _toggle_language(self):
        from costflow.services.i18n import current_language
        from costflow.services.ui_language_preferences import save_language

        language = "zh" if current_language() == "en" else "en"
        try:
            save_language(getattr(self._client, "db", None), language)
        except Exception as error:
            self._error(_ui_error_message("common.error", error, context="login.save_language"))

    def retranslate(self):
        from costflow.views.login_update_panel import installed_application_version

        self.btn_language.setToolTip(_ui_t("common.lang_toggle_tip"))
        for widget, key in ((self.lbl_heading, "ui.chrome.log_in"), (self.lbl_sub, "login.welcome.subtitle"),
                (self.lbl_login_progress, "login.progress.authenticating"),
                (self.chk_remember, "login.remember_username"), (self.chk_remember_pw, "login.remember_password"),
                (self.btn_forgot, "login.forgot_password"), (self.btn_login, "login.submit"),
                (self.btn_lark, "login.lark.submit"),
                (self.btn_offline, "login.open_previous_database"),
                (self.btn_about, "about.title"),
                (self.btn_native_login, "login.native_entry"),
                (self.btn_back_lark, "login.back_lark")):
            widget.setText(_ui_t(key))
        self.lbl_version.setText(_ui_t("login.current_version").format(version=installed_application_version()))
        self.edt_username.setPlaceholderText(_ui_t("dlg.account_requests.col_username"))
        self.edt_password.setPlaceholderText(_ui_t("login.password.placeholder"))
        for button in self.findChildren(QPushButton, "password_visibility"):
            button.setText(_ui_t("login.hide_password" if button.isChecked() else "login.show_password"))
        self.update_panel.retranslate()
        self._refresh_login_about()
        if getattr(self, "_login_failure_reason", ""):
            if self._login_failure_reason == "client_version_unsupported":
                self._error(_ui_t("login.update.server_required"))
            else:
                self._login_failure_base = _login_failure_message(self._login_failure_reason, self._login_failure_diagnostic)
                self._refresh_login_failure()

    def _prefill_remembered(self) -> None:
        """Keep username prefill separate from the protected offline read identity."""
        from costflow.services.packaged_business_database import remembered_offline_reader

        self.btn_offline.setVisible(remembered_offline_reader(self._client) is not None)
        try:
            rem = self._client.remembered_user()
        except Exception:
            rem = None
        name = (rem or {}).get("username") or ""
        if not name:
            return
        self.edt_username.setText(name)
        self.edt_password.setFocus()
        requires_password_change = bool((rem or {}).get("force_password_change"))
        if requires_password_change:
            from costflow.services.i18n import t

            self._error(t("login.force_password_change.required"))
        # 记住密码: pre-fill the (decrypted) password so the user just clicks 登录.
        try:
            pw = self._client.remembered_password()
        except Exception:
            pw = None
        if pw:
            self.edt_password.setText(pw)
            self.chk_remember_pw.setChecked(True)
            self.btn_login.setFocus()

    def _on_offline(self) -> None:
        from costflow.services.packaged_business_database import remembered_offline_reader

        if self._login_busy or remembered_offline_reader(self._client) is None:
            self._error(_ui_t("login.online_session_required.message"))
            return
        self.offline_login = True
        self.submitted.emit()

    def _build_signin_page(self) -> QWidget:
        page = QWidget(self)
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)

        self.native_login_panel = QWidget(page)
        native_layout = QVBoxLayout(self.native_login_panel)
        native_layout.setContentsMargins(0, 0, 0, 0)
        native_layout.setSpacing(12)
        v = native_layout

        pill_u, self.edt_username = self._pill("👤", _ui_t("dlg.account_requests.col_username"))
        v.addWidget(pill_u)
        pill_p, self.edt_password = self._pill("🔒", _ui_t("login.password.placeholder"), password=True)
        v.addWidget(pill_p)
        self.edt_username.returnPressed.connect(self.edt_password.setFocus)
        self.edt_password.returnPressed.connect(self._on_login)

        row = QHBoxLayout()
        self.chk_remember = QCheckBox(_ui_t("login.remember_username"), page)
        self.chk_remember.setChecked(True)
        row.addWidget(self.chk_remember)
        self.chk_remember_pw = QCheckBox(_ui_t("login.remember_password"), page)
        # 记住密码隐含记住用户名(没用户名没法自动填密码)。
        self.chk_remember_pw.toggled.connect(
            lambda on: self.chk_remember.setChecked(True) if on else None
        )
        row.addWidget(self.chk_remember_pw)
        row.addStretch(1)
        self.btn_forgot = QPushButton(_ui_t("login.forgot_password"), page)
        self.btn_forgot.setObjectName("Forgot")
        self.btn_forgot.setFlat(True)
        self.btn_forgot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_forgot.clicked.connect(self._forgot_stub)
        row.addWidget(self.btn_forgot)
        v.addLayout(row)

        v.addSpacing(2)
        self.btn_login = QPushButton(_ui_t("login.submit"), page)
        self.btn_login.setObjectName("Primary")
        self.btn_login.setFixedHeight(46)
        self.btn_login.setDefault(False)
        self.btn_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_login.clicked.connect(self._on_login)
        v.addWidget(self.btn_login)

        from costflow.views.lark_login_dialog import LarkPermissionsPendingDialog

        self._lark_pending_dialog_type = LarkPermissionsPendingDialog

        v = page.layout()
        v.setContentsMargins(8, 4, 8, 16)
        self.btn_lark = QPushButton(_ui_t("login.lark.submit"), page)
        self.btn_lark.setObjectName("Primary")
        self.btn_lark.setFixedHeight(48)
        button_shadow = QGraphicsDropShadowEffect(self.btn_lark)
        button_shadow.setBlurRadius(20)
        button_shadow.setColor(QColor(16, 124, 65, 65))
        button_shadow.setOffset(0, 5)
        self.btn_lark.setGraphicsEffect(button_shadow)
        self.btn_lark.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lark.setDefault(True)
        try:
            lark_enabled = self._client._setting("cloud.lark_login_enabled") in (None, "1")
        except (AttributeError, TypeError):
            lark_enabled = False
        self.btn_lark.setVisible(lark_enabled)
        self.btn_lark.clicked.connect(self._on_lark_login)
        v.addWidget(self.btn_lark)

        self.btn_offline = QPushButton(_ui_t("login.open_previous_database"), page)
        self.btn_offline.setObjectName("Forgot")
        self.btn_offline.setFlat(True)
        self.btn_offline.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_offline.clicked.connect(self._on_offline)
        self.btn_offline.setVisible(False)
        v.addWidget(self.btn_offline, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.about_page = QWidget(self)
        about_layout = QVBoxLayout(self.about_page)
        self.lbl_about = QLabel(self.about_page)
        self.lbl_about.setWordWrap(True)
        about_layout.addWidget(self.lbl_about)
        self.btn_native_login = QPushButton(_ui_t("login.native_entry"), self.about_page)
        self.btn_native_login.setAutoDefault(False)
        self.btn_native_login.clicked.connect(self._show_native_login)
        about_layout.addWidget(self.btn_native_login)
        about_layout.addWidget(self.native_login_panel)
        self.native_login_panel.hide()
        self.btn_back_lark = QPushButton(_ui_t("login.back_lark"), self.about_page)
        self.btn_back_lark.setAutoDefault(False)
        self.btn_back_lark.clicked.connect(self._show_lark_page)
        about_layout.addWidget(self.btn_back_lark)
        self._refresh_login_about()
        return page

    def _refresh_login_about(self) -> None:
        from costflow.about_content import APP_NAME, CREATOR
        from costflow.views.login_update_panel import installed_application_version

        self.lbl_about.setText(f"{APP_NAME}\n{installed_application_version()}\n{CREATOR}")

    def _show_login_about(self) -> None:
        if self._login_busy:
            return
        if self.stack.indexOf(self.about_page) < 0:
            self.stack.addWidget(self.about_page)
        self.stack.setCurrentWidget(self.about_page)
        self.btn_lark.setDefault(False)
        self.btn_login.setDefault(self.native_login_panel.isVisible())

    def _show_native_login(self) -> None:
        self.native_login_panel.show()
        self.btn_login.setDefault(True)
        self.edt_username.setFocus()
        self.adjustSize()

    def _show_lark_page(self) -> None:
        if self._login_busy:
            return
        self.native_login_panel.hide()
        self.stack.setCurrentIndex(0)
        self.btn_login.setDefault(False)
        self.btn_lark.setDefault(True)
        self.btn_lark.setFocus()
        self.adjustSize()

    def _forgot_stub(self) -> None:
        QMessageBox.information(self, _ui_t("ui.chrome.forgot_password"), _ui_t("ui.chrome.please_contact_your_administrator_to_reset_your_password"))

    def _error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(True)
        self.adjustSize()

    def _set_login_busy(self, busy: bool) -> None:
        """Expose the in-flight authentication state without inventing progress."""
        active = bool(busy)
        self._login_busy = active
        self._update_login_availability()
        self.update_panel.setEnabled(not active)
        self.lbl_login_progress.setVisible(active)
        self.login_progress.setVisible(active)
        if active:
            self._login_failure_reason = ""
            self.lbl_error.setVisible(False)
        self.adjustSize()

    def _update_login_availability(self, *_args) -> None:
        self.btn_login.setEnabled(not self._login_busy and self.update_panel.login_allowed
                                  and time.monotonic() >= self._login_retry_deadline)
        self.btn_lark.setEnabled(self.btn_login.isEnabled())

    def _on_lark_login(self) -> None:
        if self._login_worker is not None or not self.btn_lark.isEnabled() or not self.btn_lark.isVisible():
            return
        from costflow.workers.lark_login import LarkLoginWorker

        self._submit_after_worker_finished = False
        self._lark_pending_receipt = None
        self._set_login_busy(True)
        worker = LarkLoginWorker(self._client, parent=self)
        self._login_worker = worker
        worker.browser_requested.connect(lambda url, worker=worker: self._open_lark_browser(worker, url))
        worker.ready.connect(lambda result, worker=worker: self._lark_login_ready(worker, result))
        worker.failed.connect(lambda code, diagnostic, worker=worker: self._login_failed(worker, code, diagnostic))
        worker.finished.connect(lambda worker=worker: self._login_worker_finished(worker))
        worker.start()

    def _open_lark_browser(self, worker, url: str) -> None:
        if worker is not self._login_worker:
            return
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        if not QDesktopServices.openUrl(QUrl(url)):
            worker.cancel_attempt()
            self._login_failed(worker, "lark_login_failed", "")

    def _lark_login_ready(self, worker, result: dict) -> None:
        if worker is not self._login_worker:
            return
        worker._receipt = None
        if result.get("permissions_pending") is True:
            self._lark_pending_receipt = result["receipt"]
        else:
            self._login_ready(worker, result, "")

    def _refresh_login_failure(self):
        message = self._login_failure_base
        status = self._login_failure_status
        if all(type(status.get(key)) is int for key in ("failure_count", "remaining_attempts")):
            message += "\n" + _ui_t("login.attempt_counts").format(**status)
        remaining = max(0, math.ceil(self._login_retry_deadline - time.monotonic()))
        if remaining:
            message += "\n" + _ui_t("login.retry_countdown").format(seconds=remaining)
        else:
            self._login_retry_timer.stop()
        self._error(message)
        self._update_login_availability()

    def _on_login(self) -> None:
        if self._login_worker is not None:
            return
        if time.monotonic() < self._login_retry_deadline:
            return
        if not self.update_panel.login_allowed:
            return
        if not self._client.is_configured:
            self._error(_ui_t("login.server_not_connected.message"))
            return
        username = self.edt_username.text().strip()
        pwd = self.edt_password.text()
        if not username or not pwd:
            self._error(_ui_t("login.credentials_required.message"))
            return
        self._submit_after_worker_finished = False
        self._set_login_busy(True)
        remember_pw = self.chk_remember_pw.isChecked()
        from costflow.workers.cloud_session import CloudSessionLoginWorker

        worker = CloudSessionLoginWorker(
            self._client,
            username,
            pwd,
            remember=self.chk_remember.isChecked() or remember_pw,
            remember_password=remember_pw,
            parent=self,
        )
        self._login_worker = worker
        worker.ready.connect(
            lambda result, worker=worker, name=username: self._login_ready(
                worker,
                result,
                name,
            )
        )
        worker.failed.connect(
            lambda message, diagnostics_id, worker=worker: self._login_failed(
                worker,
                message,
                diagnostics_id,
            )
        )
        worker.finished.connect(lambda worker=worker: self._login_worker_finished(worker))
        worker.start()

    def _login_ready(self, worker, result: object, username: str) -> None:
        if worker is not self._login_worker:
            return
        if not isinstance(result, dict) or result.get("active") is not True:
            self._login_failed(worker, "session_not_active", "")
            return
        self.session_result = dict(result)
        try:
            from costflow.services import cloud_diagnostics
            from costflow.services.business_api_client import build_business_api_client_from_cloud

            diagnostics_client = build_business_api_client_from_cloud(
                getattr(self._client, "db", None),
                self._client,
            )
            cloud_diagnostics.set_active_client(diagnostics_client)
            cloud_diagnostics.upload_event_async(
                diagnostics_client,
                severity="info",
                component="desktop.login",
                message="desktop login and active-session registration succeeded",
                context={
                    "event_type": "login",
                    "outcome": "session_ready",
                    "username": username,
                    "session_id": str(result.get("session_id") or ""),
                },
            )
        except Exception:
            pass
        self._submit_after_worker_finished = True

    def _login_failed(self, worker, reason_code: str, diagnostics_id: str) -> None:
        if worker is not self._login_worker:
            return
        self._submit_after_worker_finished = False
        self._set_login_busy(False)
        self._login_failure_reason, self._login_failure_diagnostic = reason_code, diagnostics_id
        if reason_code == "client_version_unsupported":
            self.update_panel.require_update()
            self._error(_ui_t("login.update.server_required"))
            return
        self._login_failure_base = _login_failure_message(reason_code, diagnostics_id)
        self._login_failure_status = dict(getattr(worker, "login_status", {}) or {})
        seconds = self._login_failure_status.get("retry_after_seconds", 0)
        self._login_retry_deadline = time.monotonic() + (seconds if type(seconds) is int and seconds > 0 else 0)
        self._refresh_login_failure()
        if self._login_retry_deadline > time.monotonic():
            self._login_retry_timer.start()

    def _login_worker_finished(self, worker) -> None:
        if worker is not self._login_worker:
            return
        should_submit = self._submit_after_worker_finished
        self._submit_after_worker_finished = False
        if should_submit:
            complete_attempt = getattr(worker, "complete_attempt", None)
            if callable(complete_attempt):
                should_submit = bool(complete_attempt())
        self._login_worker = None
        try:
            worker.deleteLater()
        except RuntimeError:
            pass
        self._set_login_busy(False)
        pending = getattr(self, "_lark_pending_receipt", None)
        if pending is not None:
            self._lark_pending_receipt = None
            worker.complete_attempt()
            self._lark_pending_dialog_type(getattr(self._client, "db", None), pending, self).exec()
        if should_submit:
            self.submitted.emit()

    def cancel_login(self) -> None:
        self._login_retry_timer.stop()
        pending = getattr(self, "_lark_pending_receipt", None)
        if pending is not None:
            self._lark_pending_receipt = None
            import threading

            from costflow.workers.lark_login import revoke_lark_receipt

            threading.Thread(target=revoke_lark_receipt, args=(getattr(self._client, "db", None), pending), daemon=True).start()
        _cancel_login_worker(self)
        self.update_panel.cancel()
        self._set_login_busy(False)

    def closeEvent(self, event) -> None:
        self.cancel_login()
        super().closeEvent(event)


class LoginGateDialog(QDialog):
    """登录小弹窗 —— 现在只包一层 :class:`LoginForm`（逻辑全在 form 里）。

    保留此类及其公开属性（``edt_username`` / ``edt_password`` / ``chk_remember_pw`` /
    ``btn_offline`` / ``offline_login`` / ``_on_offline``）是为了向后兼容既有调用方与
    测试；离线入口始终隐藏并失败关闭。整屏分栏登录见
    :class:`costflow.views.shell.login_window.LoginWindow`
    （同样复用 :class:`LoginForm`）。
    """

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.setObjectName("Gate")
        self.setWindowTitle("CostFlow")
        self.setFixedWidth(400)
        self.setStyleSheet(_GATE_QSS)
        self.form = LoginForm(client, self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.form)
        self.form.submitted.connect(self.accept)

    # ---- 向后兼容转发（既有调用方 / 测试读这些）----------------------------
    @property
    def offline_login(self) -> bool:
        return self.form.offline_login

    @property
    def session_result(self) -> dict[str, object] | None:
        return self.form.session_result

    @property
    def edt_username(self):
        return self.form.edt_username

    @property
    def edt_password(self):
        return self.form.edt_password

    @property
    def chk_remember_pw(self):
        return self.form.chk_remember_pw

    @property
    def btn_offline(self):
        return self.form.btn_offline

    def _on_offline(self) -> None:
        self.form._on_offline()

    def reject(self) -> None:
        self.form.cancel_login()
        super().reject()

    def closeEvent(self, event) -> None:
        self.form.cancel_login()
        super().closeEvent(event)


def _apply_session(
    window,
    user_id: str,
    username: str,
    *,
    role: str,
    offline: bool,
    display_name: str = "",
    avatar_url: str = "",
) -> None:
    """Apply the online cloud identity without creating local authority rows."""
    clean_user_id = str(user_id or "").strip()
    clean_role = str(role or "").strip()
    if offline or not clean_user_id or clean_user_id == "local" or not clean_role:
        raise RuntimeError("authoritative cloud identity is incomplete")
    sess = getattr(window, "session", None)
    if sess is None:
        raise RuntimeError("session context is unavailable")
    sess.apply_login(
        user_id=clean_user_id,
        username=username or "",
        display_name=display_name,
        avatar_url=avatar_url,
        roles=(clean_role,),
        is_offline=False,
    )
    if (
        str(getattr(sess, "user_id", "") or "") != clean_user_id
        or clean_role not in tuple(getattr(sess, "roles", ()) or ())
        or bool(getattr(sess, "is_offline", False))
    ):
        raise RuntimeError("session context did not retain authoritative identity")
    refresh_user = getattr(window, "_nav_refresh_user", None)
    if callable(refresh_user):
        refresh_user()


def _apply_session_readonly_reason(window, reason: str) -> None:
    """Attach or clear a stable offline/read-only reason code on the window."""
    try:
        window._costflow_session_readonly_reason = reason or None
    except Exception as exc:
        log_exception(exc, context="cloud_login_dialog.apply_session_readonly_reason")


def _configure_cloud_authority(window, cloud, login_result: dict[str, object]) -> None:
    """Bind the deep runtime to the server-issued account and tenant scope."""
    account_id = str(login_result.get("user_id") or "").strip()
    org_id = str(login_result.get("org_id") or "").strip()
    raw_project_ids = login_result.get("project_ids")
    if not account_id or account_id == "local" or not org_id:
        raise RuntimeError("authoritative cloud account and organization are required")
    if not isinstance(raw_project_ids, list):
        raise RuntimeError("authoritative project scope is required")
    project_ids = tuple(
        dict.fromkeys(
            str(project_id or "").strip()
            for project_id in raw_project_ids
            if str(project_id or "").strip()
        )
    )
    configure = getattr(window, "_v2_configure_cloud_runtime", None)
    if not callable(configure):
        raise RuntimeError("cloud authority controller is unavailable")
    from costflow.services.cloud_runtime import build_cloud_runtime

    runtime = build_cloud_runtime(getattr(window, "_costflow_db", None), cloud)
    ready = runtime.ensure_session_ready()
    if not ready.active or ready.user_id != account_id:
        raise RuntimeError("cloud runtime identity does not match the active login")
    configure(
        runtime,
        account_id=account_id,
        org_id=org_id,
        project_id="__org__",
        # Legacy token project ids are edit-scope hints only.  The first
        # verified organization snapshot supplies the readable project catalog.
        authorized_project_ids=project_ids,
    )
    request_source_status = getattr(window, "_v2_request_source_status", None)
    if callable(request_source_status):
        request_source_status(force=True)


def run_login_gate(window, *, login_parent="use_window") -> bool:
    """Startup login gate (Phase 1 登录). Return ``True`` to proceed, ``False`` to exit.

    The login window is **always shown** when a server is configured — even for a
    remembered user (the username is merely pre-filled). Online access requires
    a confirmed active session. A previously authenticated Windows profile may
    open local business data in a read-only session. A successful entry fills
    ``window.session`` and returns ``True``; 取消/退出 returns ``False`` so ``main()``
    exits without showing the main window.
    """
    cloud = getattr(window, "_costflow_cloud", None)
    if cloud is None or not cloud.is_configured:
        _apply_session_readonly_reason(
            window,
            "online_session_required",
        )
        QMessageBox.warning(
            window,
            _ui_t('login.cloud_unavailable.title'),
            _ui_t('login.cloud_required.message'),
        )
        return False

    # Phase 2 登录窗: 整屏左右分栏(左=LoginForm 表单, 右=仿真看板)。复用同一套认证逻辑。
    from costflow.views.shell.login_window import LoginWindow

    # At startup the MainWindow is deliberately still hidden.  Parenting the
    # login window to it makes Qt create an owned tool window with no taskbar
    # entry, so the user cannot discover or activate it.
    parent = window if login_parent == "use_window" else login_parent
    dlg = LoginWindow(cloud, parent=parent)
    form = getattr(dlg, "form", None)
    panel = getattr(form, "update_panel", None)
    if panel is not None:
        panel.prepare_update = window._v2_prepare_login_update
    if dlg.exec() != QDialog.DialogCode.Accepted:
        _apply_session_readonly_reason(
            window,
            "online_session_required",
        )
        return False
    if getattr(dlg, "offline_login", False):
        from costflow.services.cloud_runtime import build_cloud_runtime
        from costflow.services.packaged_business_database import remembered_offline_reader

        clear_live_session = getattr(cloud, "clear_live_session", None)
        if callable(clear_live_session):
            clear_live_session(revoke_remote=False)
        identity = remembered_offline_reader(cloud)
        if identity is None:
            _apply_session_readonly_reason(window, "online_session_required")
            return False
        account, org = identity
        runtime = build_cloud_runtime(window._costflow_db, cloud, offline_read_identity=identity)
        window.session.apply_login(user_id=account, roles=("guest",), is_offline=True)
        _apply_session_readonly_reason(window, "offline_readonly")
        window._v2_configure_cloud_runtime(runtime, account_id=account, org_id=org,
                                           project_id="__org__", authorized_project_ids=())
        return True
    login_result = getattr(dlg, "session_result", None)
    if not isinstance(login_result, dict) or login_result.get("active") is not True:
        clear_live_session = getattr(cloud, "clear_live_session", None)
        if callable(clear_live_session):
            clear_live_session(revoke_remote=False)
        _apply_session_readonly_reason(
            window,
            "online_session_required",
        )
        return False
    user_id = str(login_result.get("user_id") or "").strip()
    role = str(login_result.get("role") or "").strip()
    org_id = str(login_result.get("org_id") or "").strip()
    project_ids = login_result.get("project_ids")
    if (
        not user_id
        or user_id == "local"
        or not role
        or not org_id
        or not isinstance(project_ids, list)
        or "needs_admin_mfa_enrollment" not in login_result
    ):
        clear_live_session = getattr(cloud, "clear_live_session", None)
        if callable(clear_live_session):
            clear_live_session(revoke_remote=False)
        _apply_session_readonly_reason(
            window,
            "authoritative_identity_missing",
        )
        return False
    if cloud.current_user_requires_password_change():
        from costflow.views.account_dialogs import ChangePasswordDialog

        if ChangePasswordDialog(cloud, parent=window).exec() != QDialog.DialogCode.Accepted:
            clear_live_session = getattr(cloud, "clear_live_session", None)
            if callable(clear_live_session):
                clear_live_session(revoke_remote=False)
            _apply_session_readonly_reason(
                window,
                "online_session_required",
            )
            return False
    if bool(login_result["needs_admin_mfa_enrollment"]):
        from costflow.views.account_dialogs import AdminMfaEnrollmentDialog

        if AdminMfaEnrollmentDialog(cloud, parent=window).exec() != QDialog.DialogCode.Accepted:
            clear_live_session = getattr(cloud, "clear_live_session", None)
            if callable(clear_live_session):
                clear_live_session(revoke_remote=False)
            _apply_session_readonly_reason(
                window,
                "online_session_required",
            )
            return False
    try:
        _apply_session(
            window,
            user_id,
            cloud.current_username(),
            display_name=str(login_result.get("display_name") or ""),
            avatar_url=str(login_result.get("avatar_url") or ""),
            role=role,
            offline=False,
        )
    except Exception as exc:
        clear_live_session = getattr(cloud, "clear_live_session", None)
        if callable(clear_live_session):
            clear_live_session(revoke_remote=False)
        _apply_session_readonly_reason(
            window,
            "desktop_identity_apply_failed",
        )
        QMessageBox.warning(
            window,
            _ui_t('login.cloud_failed.title'),
            _ui_error_message(
                "login.cloud_identity_apply_failed",
                exc,
                context="cloud_login_dialog.run_login_gate.apply_session",
            ),
        )
        return False
    try:
        _configure_cloud_authority(window, cloud, login_result)
    except Exception as exc:
        clear_live_session = getattr(cloud, "clear_live_session", None)
        if callable(clear_live_session):
            clear_live_session(revoke_remote=False)
        reset_local = getattr(getattr(window, "session", None), "reset_local", None)
        if callable(reset_local):
            reset_local()
        _apply_session_readonly_reason(
            window,
            "desktop_authority_attach_failed",
        )
        QMessageBox.warning(
            window,
            _ui_t('login.cloud_failed.title'),
            _ui_error_message(
                "login.cloud_authority_attach_failed",
                exc,
                context="cloud_login_dialog.run_login_gate.configure_authority",
            ),
        )
        return False
    _apply_session_readonly_reason(window, "")
    from costflow.services.packaged_business_database import remember_offline_reader

    if callable(getattr(cloud, "_save_setting", None)):
        try:
            remember_offline_reader(cloud, user_id, login_result["org_id"])
        except Exception as exc:
            log_exception(exc, context="cloud_login_dialog.remember_offline_reader")
    return True
