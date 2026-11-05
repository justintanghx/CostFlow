"""The identity-only landing page shown before department permissions are configured."""

from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

from costflow.services.i18n import register_strings, t
from costflow.workers.lark_login import revoke_lark_receipt

register_strings(
    {
        "login.lark.submit": {"zh": "使用 Lark 账号登录", "en": "Sign in with Lark"},
        "login.lark.pending": {
            "zh": "已登录，权限待配置",
            "en": "Signed in; permissions await configuration",
        },
        "login.lark.pending_detail": {
            "zh": "公司员工身份已验证。管理员配置所属部门权限后，请重新登录。",
            "en": "Your company identity is verified. Sign in again after an administrator configures your department permissions.",
        },
        "login.lark.logout": {"zh": "退出此账号", "en": "Sign out"},
        "login.lark.failed": {
            "zh": "Lark 登录未完成，请重试或联系管理员。",
            "en": "Lark sign-in could not be completed. Retry or contact your administrator.",
        },
        "login.lark.logout_failed": {
            "zh": "退出未确认，请重试。",
            "en": "Sign-out was not confirmed. Please retry.",
        },
        "login.lark.expired": {
            "zh": "会话已过期，请重新登录。",
            "en": "Your session expired. Please sign in again.",
        },
    }
)


class LarkPermissionsPendingDialog(QDialog):
    logout_result = pyqtSignal(bool, str)

    def __init__(self, db, receipt: dict, parent=None) -> None:
        super().__init__(parent)
        self._db, self._receipt = db, receipt
        self._signing_out = False
        self.logout_result.connect(self._logout_finished)
        self.setWindowTitle(t("login.lark.pending"))
        layout = QVBoxLayout(self)
        user = receipt.get("user", {})
        name = QLabel(str(user.get("display_name") or user.get("user_id") or ""), self)
        name.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(name)
        self.status_label = QLabel(t("login.lark.pending"), self)
        layout.addWidget(self.status_label)
        detail = QLabel(t("login.lark.pending_detail"), self)
        detail.setWordWrap(True)
        layout.addWidget(detail)
        self.logout_button = QPushButton(t("login.lark.logout"), self)
        self.logout_button.clicked.connect(self.reject)
        layout.addWidget(self.logout_button)
        self.setMinimumWidth(360)
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expired)
        self._expiry.start(min(3600, max(1, int(receipt.get("expires_in", 1)))) * 1000)

    def reject(self) -> None:
        if self._receipt is None:
            super().reject()
        elif not self._signing_out:
            self._signing_out = True
            self.logout_button.setEnabled(False)
            threading.Thread(target=self._request_logout, daemon=True).start()

    def _request_logout(self) -> None:
        success, diagnostic = revoke_lark_receipt(self._db, self._receipt)
        try:
            self.logout_result.emit(success, diagnostic)
        except RuntimeError:
            pass  # Application shutdown can destroy Qt after the bounded request starts.

    def _logout_finished(self, success: bool, diagnostic: str) -> None:
        self._signing_out = False
        self.logout_button.setEnabled(True)
        if success:
            self._receipt = None
            self._expiry.stop()
            super().reject()
        else:
            self.status_label.setTextFormat(Qt.TextFormat.PlainText)
            self.status_label.setText(
                t("login.lark.logout_failed") + (" (" + diagnostic + ")" if diagnostic else "")
            )

    def _expired(self) -> None:
        self._receipt = None
        self.status_label.setText(t("login.lark.expired"))
        self.logout_button.setEnabled(True)
