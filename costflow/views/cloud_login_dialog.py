"""Cloud sync login dialog (Phase 19 — stub).

A simple Supabase login form that defers all real work to
``costflow.services.cloud.CloudClient``. If the cloud client isn't configured
yet (no Supabase URL / Anon Key), the dialog exposes a small "高级设置…"
section where the user can paste those credentials. Both fields are optional
in the UI — the dialog falls back to a clear "云端同步功能开发中" message if
the Supabase library isn't installed.
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)


class CloudLoginDialog(QDialog):
    def __init__(self, client=None, parent=None):
        super().__init__(parent)
        from costflow.services.i18n import label as _lbl  # 条28

        self.setWindowTitle(_lbl("云端同步登录"))
        self.setMinimumWidth(420)
        self._client = client  # may be None
        self._build_ui()
        self._restore_config()

    def _build_ui(self) -> None:
        from costflow.services.i18n import label as _lbl  # 条28

        outer = QVBoxLayout(self)

        intro = QLabel(
            _lbl(
                "登录后可将本地修改上传至云端，或拉取其他用户的修改。\n"
                "数据通过 Supabase 同步（仅同步 cell_state / split_rows / contracts / budgets）。"
            )
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        outer.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 8, 0, 0)

        self.edt_email = QLineEdit(self)
        self.edt_email.setPlaceholderText("you@example.com")
        form.addRow(_lbl("邮箱:"), self.edt_email)

        self.edt_password = QLineEdit(self)
        self.edt_password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(_lbl("密码:"), self.edt_password)

        remember_row = QHBoxLayout()
        self.chk_remember = QCheckBox(_lbl("下次自动登录"), self)
        self.chk_remember.setChecked(True)
        remember_row.addWidget(self.chk_remember)
        remember_row.addStretch(1)
        self.btn_signup = QPushButton(_lbl("注册账号…"), self)
        self.btn_signup.setFlat(True)
        self.btn_signup.clicked.connect(self._signup_stub)
        remember_row.addWidget(self.btn_signup)
        remember_wrap = QWidget(self)
        remember_wrap.setLayout(remember_row)
        form.addRow("", remember_wrap)

        outer.addLayout(form)

        # Advanced — supabase URL + anon key
        sep = QFrame(self)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        outer.addWidget(sep)

        adv_form = QFormLayout()
        adv_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.edt_url = QLineEdit(self)
        self.edt_url.setPlaceholderText("https://your-project.supabase.co")
        adv_form.addRow("Supabase URL:", self.edt_url)
        self.edt_anon = QLineEdit(self)
        self.edt_anon.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_anon.setPlaceholderText("anon public key")
        adv_form.addRow("Anon Key:", self.edt_anon)
        outer.addLayout(adv_form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        btns.button(QDialogButtonBox.StandardButton.Ok).setText(_lbl("登录"))
        btns.accepted.connect(self._on_login)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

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

    def _signup_stub(self) -> None:
        QMessageBox.information(
            self, "注册",
            "注册功能将在后续版本接入。当前请联系管理员开通 Supabase 账号。",
        )

    def _on_login(self) -> None:
        if self._client is None:
            QMessageBox.information(
                self, "云端同步",
                "云端同步功能开发中，敬请期待。\n"
                "（需要先安装 supabase Python 包并配置项目地址）",
            )
            self.accept()
            return

        url = self.edt_url.text().strip()
        key = self.edt_anon.text().strip()
        if url and key:
            try:
                self._client.configure(url, key)
            except Exception as e:
                QMessageBox.warning(self, "云端同步", f"无法保存配置：\n{e}")
                return

        email = self.edt_email.text().strip()
        pwd = self.edt_password.text()
        if not email or not pwd:
            QMessageBox.information(
                self, "请填写", "请同时填写邮箱与密码后再登录。"
            )
            return

        try:
            ok = self._client.login(email, pwd)
        except Exception as e:
            QMessageBox.warning(self, "登录失败", str(e))
            return

        if ok:
            QMessageBox.information(self, "登录成功", "云端账号已登录。")
            self.accept()
        else:
            QMessageBox.warning(self, "登录失败", "邮箱或密码不正确。")
