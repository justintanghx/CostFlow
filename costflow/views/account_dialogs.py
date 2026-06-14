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


class ChangePasswordDialog(QDialog):
    """Let the logged-in user change their own password (re-auth with current)."""

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self.setWindowTitle("修改密码")
        self.setMinimumWidth(360)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        intro = QLabel("修改你的登录密码。需要先输入当前密码验证。", self)
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_current = QLineEdit(self)
        self.edt_current.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("当前密码:", self.edt_current)
        self.edt_new = QLineEdit(self)
        self.edt_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_new.setPlaceholderText("至少 6 位")
        form.addRow("新密码:", self.edt_new)
        self.edt_confirm = QLineEdit(self)
        self.edt_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("确认新密码:", self.edt_confirm)
        outer.addLayout(form)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        self.btn_ok = QPushButton("确定修改", self)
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
            self._error("请填写当前密码和新密码。")
            return
        if len(new) < 6:
            self._error("新密码至少 6 位。")
            return
        if new != conf:
            self._error("两次输入的新密码不一致。")
            return
        self.btn_ok.setEnabled(False)
        try:
            ok = self._client.change_password(cur, new)
        except Exception as e:
            self.btn_ok.setEnabled(True)
            self._error(f"修改失败：{e}")
            return
        self.btn_ok.setEnabled(True)
        if ok:
            QMessageBox.information(self, "成功", "密码已修改。下次登录请用新密码。")
            self.accept()
        else:
            self._error("当前密码不正确，或修改失败。")
