"""The identity-only landing page shown before department permissions are configured."""

from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, QTimer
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
    }
)


class LarkPermissionsPendingDialog(QDialog):
    def __init__(self, db, receipt: dict, parent=None) -> None:
        super().__init__(parent)
        self._db, self._receipt = db, receipt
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
        logout = QPushButton(t("login.lark.logout"), self)
        logout.clicked.connect(self.reject)
        layout.addWidget(logout)
        self.setMinimumWidth(360)
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self.reject)
        self._expiry.start(min(3600, max(1, int(receipt.get("expires_in", 1)))) * 1000)

    def done(self, result) -> None:
        self._expiry.stop()
        receipt, self._receipt = self._receipt, None
        if receipt:
            threading.Thread(
                target=revoke_lark_receipt, args=(self._db, receipt), daemon=True
            ).start()
        super().done(result)
