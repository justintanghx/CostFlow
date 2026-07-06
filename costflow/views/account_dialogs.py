"""Account self-service dialogs (Phase 2 用户管理).

Currently: change-your-own-password. Admin-facing user management (create/reset/
roles/approval) lives in ``user_management_dialog`` and goes through the
server-side admin helper, since those operations need the master key.
"""

from __future__ import annotations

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

from costflow.services.i18n import label, t


class ChangePasswordDialog(QDialog):
    """Let the logged-in user change their own password (re-auth with current)."""

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self.setWindowTitle(t("dlg.account.change_password.title"))
        self.setMinimumWidth(360)
        self._build_ui()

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
        self.edt_new.setPlaceholderText(label("至少 6 位"))
        form.addRow(t("dlg.account.change_password.new"), self.edt_new)
        self.edt_confirm = QLineEdit(self)
        self.edt_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t("dlg.account.change_password.confirm"), self.edt_confirm)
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
        if len(new) < 6:
            self._error(label("新密码至少 6 位。"))
            return
        if new != conf:
            self._error(t("dlg.account.change_password.err_mismatch"))
            return
        self.btn_ok.setEnabled(False)
        try:
            ok = self._client.change_password(cur, new)
        except Exception as e:
            self.btn_ok.setEnabled(True)
            self._error(t("dlg.account.change_password.err_failed").format(error=e))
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
