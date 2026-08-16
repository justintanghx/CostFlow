"""Account self-service dialogs (Phase 2 用户管理).

Currently: change-your-own-password. Admin-facing user management (create/reset/
roles/approval) lives in ``user_management_dialog`` and goes through the
server-side admin helper, since those operations need the master key.
"""

from __future__ import annotations

from urllib.parse import unquote_to_bytes

from PyQt6.QtCore import QByteArray, Qt
from PyQt6.QtSvgWidgets import QSvgWidget
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.cloud import CloudPasswordChangeError, validate_password_policy
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t


class ChangePasswordDialog(QDialog):
    """Let the logged-in user change their own password (re-auth with current)."""

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._mfa_required = False
        self.setWindowTitle(t("dlg.account.change_password.title"))
        self.setMinimumWidth(360)
        self._build_ui()
        self._load_mfa_requirement()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        intro = QLabel(t("dlg.account.change_password.intro"), self)
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_current = QLineEdit(self)
        self.edt_current.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t("dlg.account.change_password.current"), self.edt_current)
        self.edt_new = QLineEdit(self)
        self.edt_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_new.setPlaceholderText(t("dlg.account.change_password.placeholder_strong"))
        form.addRow(t("dlg.account.change_password.new"), self.edt_new)
        self.edt_confirm = QLineEdit(self)
        self.edt_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t("dlg.account.change_password.confirm"), self.edt_confirm)
        self.lbl_mfa = QLabel(t("dlg.account.change_password.mfa"), self)
        self.edt_mfa = QLineEdit(self)
        self.edt_mfa.setPlaceholderText(t("dlg.account.change_password.mfa_placeholder"))
        self.edt_mfa.setMaxLength(8)
        form.addRow(self.lbl_mfa, self.edt_mfa)
        self.lbl_mfa.setVisible(False)
        self.edt_mfa.setVisible(False)
        outer.addLayout(form)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton(t("common.cancel"), self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        self.btn_ok = QPushButton(t("dlg.account.change_password.submit"), self)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_submit)
        row.addWidget(self.btn_ok)
        outer.addLayout(row)

    def _load_mfa_requirement(self) -> None:
        try:
            self._mfa_required = bool(self._client.mfa_verified_totp_factor_id())
        except Exception:
            self._mfa_required = False
        self.lbl_mfa.setVisible(self._mfa_required)
        self.edt_mfa.setVisible(self._mfa_required)

    def _error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(True)

    def _on_submit(self) -> None:
        cur = self.edt_current.text()
        new = self.edt_new.text()
        conf = self.edt_confirm.text()
        if not cur or not new:
            self._error(t("dlg.account.change_password.err_missing"))
            return
        username = ""
        try:
            username = getattr(self._client, "current_username", lambda: "")() or ""
        except Exception:
            username = ""
        policy_error = validate_password_policy(username, new)
        if policy_error:
            self._error(t(policy_error))
            return
        if new != conf:
            self._error(t("dlg.account.change_password.err_mismatch"))
            return
        self.btn_ok.setEnabled(False)
        try:
            ok = self._client.change_password(
                cur,
                new,
                mfa_totp_code=self.edt_mfa.text() if self._mfa_required else "",
            )
        except CloudPasswordChangeError as exc:
            self.btn_ok.setEnabled(True)
            messages = {
                "password_fields_required": "dlg.account.change_password.err_missing",
                "current_password_invalid": "dlg.account.change_password.err_bad_current",
                "mfa_totp_required": "dlg.account.change_password.err_mfa_required",
                "mfa_totp_invalid": "dlg.account.change_password.err_mfa_invalid",
                "mfa_aal2_required": "dlg.account.change_password.err_mfa_required",
                "password_policy_strong": "password.policy.strong",
                "password_policy_username": "password.policy.username",
                "password_policy_weak": "password.policy.weak",
                "password.policy.strong": "password.policy.strong",
                "password.policy.username": "password.policy.username",
                "password.policy.weak": "password.policy.weak",
                "auth_backend_unavailable": "dlg.account.change_password.err_unavailable",
                "session_not_ready": "dlg.account.change_password.err_unavailable",
                "password_change_security_unavailable": (
                    "dlg.account.change_password.err_security_unavailable"
                ),
                "password_change_security_pending": (
                    "dlg.account.change_password.err_rejected_security_pending"
                ),
                "password_change_outcome_unknown": (
                    "dlg.account.change_password.err_outcome_unknown"
                ),
                "password_changed_security_pending": (
                    "dlg.account.change_password.err_security_pending"
                ),
            }
            key = messages.get(exc.code, "dlg.account.change_password.err_generic")
            if exc.code in {"mfa_aal2_required", "mfa_totp_required"}:
                self._mfa_required = True
                self.lbl_mfa.setVisible(True)
                self.edt_mfa.setVisible(True)
            if exc.code in {
                "auth_backend_unavailable",
                "session_not_ready",
                "password_change_security_unavailable",
                "password_change_security_pending",
                "password_change_outcome_unknown",
                "password_changed_security_pending",
            } or key == "dlg.account.change_password.err_generic":
                self._error(
                    _ui_error_message(
                        key,
                        exc,
                        context="account_dialogs.change_password",
                        correlation_id=exc.diagnostics_id,
                    )
                )
            else:
                self._error(t(key))
            return
        except Exception as exc:
            self.btn_ok.setEnabled(True)
            self._error(
                _ui_error_message(
                    "dlg.account.change_password.err_generic",
                    exc,
                    context="account_dialogs.change_password",
                )
            )
            return
        self.btn_ok.setEnabled(True)
        if ok:
            QMessageBox.information(
                self,
                t("dlg.account.change_password.success_title"),
                t("dlg.account.change_password.success"),
            )
            self.accept()
        else:
            self._error(t("dlg.account.change_password.err_bad_current"))


def _svg_text_from_data_uri(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    marker = "data:image/svg+xml;utf-8,"
    if text.startswith(marker):
        try:
            return unquote_to_bytes(text[len(marker) :]).decode("utf-8")
        except Exception:
            return text[len(marker) :]
    return text


class AdminMfaEnrollmentDialog(QDialog):
    """Force an admin to bind a verified TOTP factor before entering the app."""

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._factor_id = ""
        self.setWindowTitle(t("dlg.account.admin_mfa.title"))
        self.setMinimumWidth(480)
        self._build_ui()
        self._prepare_enrollment()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        intro = QLabel(t("dlg.account.admin_mfa.intro"), self)
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        self.lbl_device = QLabel("", self)
        self.lbl_device.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        outer.addWidget(self.lbl_device)

        self.svg_qr = QSvgWidget(self)
        self.svg_qr.setFixedSize(220, 220)
        outer.addWidget(self.svg_qr, alignment=Qt.AlignmentFlag.AlignHCenter)

        form = QFormLayout()
        self.lbl_secret = QLabel("", self)
        self.lbl_secret.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.lbl_secret.setWordWrap(True)
        form.addRow(t("dlg.account.admin_mfa.secret"), self.lbl_secret)

        self.lbl_uri = QLabel("", self)
        self.lbl_uri.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_uri.setWordWrap(True)
        form.addRow(t("dlg.account.admin_mfa.uri"), self.lbl_uri)

        self.edt_code = QLineEdit(self)
        self.edt_code.setPlaceholderText(t("dlg.account.admin_mfa.code_placeholder"))
        self.edt_code.setMaxLength(8)
        form.addRow(t("dlg.account.admin_mfa.code"), self.edt_code)
        outer.addLayout(form)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton(t("common.cancel"), self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        self.btn_ok = QPushButton(t("dlg.account.admin_mfa.submit"), self)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_submit)
        row.addWidget(self.btn_ok)
        outer.addLayout(row)

    def _error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(True)

    def _prepare_enrollment(self) -> None:
        self.btn_ok.setEnabled(False)
        try:
            payload = self._client.mfa_prepare_totp_enrollment()
        except Exception as e:
            self._error(_ui_error_message('dlg.account.admin_mfa.err_prepare', e, context='account_dialogs._prepare_enrollment'))
            return
        self._factor_id = str(payload.get("factor_id") or "")
        self.lbl_device.setText(
            t("dlg.account.admin_mfa.device").format(
                name=payload.get("friendly_name") or self._client.device_name()
            )
        )
        self.lbl_secret.setText(payload.get("secret") or "-")
        self.lbl_uri.setText(payload.get("uri") or "-")
        svg_text = _svg_text_from_data_uri(payload.get("qr_code") or "")
        if svg_text:
            self.svg_qr.load(QByteArray(svg_text.encode("utf-8")))
            self.svg_qr.setVisible(True)
        else:
            self.svg_qr.setVisible(False)
        self.btn_ok.setEnabled(bool(self._factor_id))
        self.edt_code.setFocus()

    def _on_submit(self) -> None:
        code = self.edt_code.text().strip()
        if not code:
            self._error(t("dlg.account.admin_mfa.err_code_required"))
            return
        self.btn_ok.setEnabled(False)
        try:
            self._client.mfa_verify_totp_code(self._factor_id, code)
        except Exception as e:
            self.btn_ok.setEnabled(True)
            self._error(_ui_error_message('dlg.account.admin_mfa.err_verify', e, context='account_dialogs._on_submit'))
            return
        QMessageBox.information(
            self,
            t("dlg.account.admin_mfa.success_title"),
            t("dlg.account.admin_mfa.success"),
        )
        self.accept()
