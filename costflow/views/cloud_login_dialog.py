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


class LoginGateDialog(QDialog):
    """Startup login gate (Phase 1 登录) — username + password.

    Defers auth to ``CloudClient.login_with_username`` (username → internal email).
    A collapsible 服务器设置 section lets a first-run admin paste the server URL +
    anon key. ``取消/退出`` rejects the dialog; the caller (:func:`run_login_gate`)
    treats a non-accepted result as "quit the program".
    """

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self.setWindowTitle("登录 CostFlow")
        self.setMinimumWidth(400)
        self._build_ui()
        self._restore_config()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        title = QLabel("登录 CostFlow", self)
        title.setStyleSheet("font-size:16px; font-weight:bold;")
        outer.addWidget(title)
        intro = QLabel("请输入用户名和密码登录。首次登录需联网。", self)
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 8, 0, 0)
        self.edt_username = QLineEdit(self)
        self.edt_username.setPlaceholderText("用户名")
        form.addRow("用户名:", self.edt_username)
        self.edt_password = QLineEdit(self)
        self.edt_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_password.setPlaceholderText("密码")
        form.addRow("密码:", self.edt_password)
        outer.addLayout(form)

        self.chk_remember = QCheckBox("记住我，下次自动登录", self)
        self.chk_remember.setChecked(True)
        outer.addWidget(self.chk_remember)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        # Collapsible server settings (first-run config: URL + anon key).
        self.btn_toggle_adv = QPushButton("服务器设置 ▾", self)
        self.btn_toggle_adv.setFlat(True)
        self.btn_toggle_adv.setStyleSheet("text-align:left; color:#1a73e8;")
        self.btn_toggle_adv.clicked.connect(self._toggle_adv)
        outer.addWidget(self.btn_toggle_adv)

        self.adv_widget = QWidget(self)
        adv = QFormLayout(self.adv_widget)
        adv.setContentsMargins(0, 0, 0, 0)
        self.edt_url = QLineEdit(self.adv_widget)
        self.edt_url.setPlaceholderText("http://<服务器IP>:8000")
        adv.addRow("服务器地址:", self.edt_url)
        self.edt_anon = QLineEdit(self.adv_widget)
        self.edt_anon.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_anon.setPlaceholderText("anon key")
        adv.addRow("Anon Key:", self.edt_anon)
        self.adv_widget.setVisible(False)
        outer.addWidget(self.adv_widget)

        row = QHBoxLayout()
        self.btn_apply_account = QPushButton("申请账号…", self)
        self.btn_apply_account.setFlat(True)
        self.btn_apply_account.clicked.connect(self._apply_account_stub)
        row.addWidget(self.btn_apply_account)
        row.addStretch(1)
        self.btn_quit = QPushButton("退出", self)
        self.btn_quit.clicked.connect(self.reject)
        row.addWidget(self.btn_quit)
        self.btn_login = QPushButton("登录", self)
        self.btn_login.setDefault(True)
        self.btn_login.clicked.connect(self._on_login)
        row.addWidget(self.btn_login)
        outer.addLayout(row)

    def _toggle_adv(self) -> None:
        vis = not self.adv_widget.isVisible()
        self.adv_widget.setVisible(vis)
        self.btn_toggle_adv.setText("服务器设置 ▴" if vis else "服务器设置 ▾")

    def _restore_config(self) -> None:
        try:
            url = self._client._setting("cloud.supabase_url")  # type: ignore[attr-defined]
            key = self._client._setting("cloud.supabase_anon_key")  # type: ignore[attr-defined]
            if url:
                self.edt_url.setText(url)
            if key:
                self.edt_anon.setText(key)
            # First run (no server configured yet): expand the section so the
            # admin can fill it in.
            if not (url and key):
                self._toggle_adv()
        except Exception:
            pass

    def _apply_account_stub(self) -> None:
        QMessageBox.information(
            self,
            "申请账号",
            "请联系管理员为你开通账号(用户名 + 初始密码)。\n账号自助申请将在后续版本开放。",
        )

    def _show_error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(True)

    def _on_login(self) -> None:
        url = self.edt_url.text().strip()
        key = self.edt_anon.text().strip()
        if url and key:
            try:
                self._client.configure(url, key)
            except Exception as e:
                self._show_error(f"无法保存服务器设置：{e}")
                return
        if not self._client.is_configured:
            self._show_error("尚未配置服务器地址 / Anon Key，请展开“服务器设置”填写。")
            return
        username = self.edt_username.text().strip()
        pwd = self.edt_password.text()
        if not username or not pwd:
            self._show_error("请输入用户名和密码。")
            return
        self.btn_login.setEnabled(False)
        try:
            ok = self._client.login_with_username(
                username, pwd, remember=self.chk_remember.isChecked()
            )
        except Exception as e:
            self.btn_login.setEnabled(True)
            self._show_error(f"登录失败：{e}")
            return
        self.btn_login.setEnabled(True)
        if ok:
            self.accept()
        else:
            self._show_error("用户名或密码不正确。")


def _apply_session(window, user_id: str, username: str, *, offline: bool) -> None:
    """Fill the window's SessionContext after a successful (online/offline) login."""
    sess = getattr(window, "session", None)
    if sess is None:
        return
    try:
        sess.apply_login(
            user_id=user_id or "local",
            username=username or "",
            is_offline=offline,
        )
    except Exception as e:
        print(f"apply session warning: {e}")


def run_login_gate(window) -> bool:
    """Startup login gate (Phase 1 登录). Return ``True`` to proceed, ``False`` to exit.

    Bypassed (returns ``True``) for: pytest, no cloud client, or a server that is
    not configured (offline single-machine — preserves the historical no-login
    behaviour). A *remembered* user is auto-admitted offline. Otherwise the modal
    :class:`LoginGateDialog` is shown; a successful login fills ``window.session``
    and returns ``True``, while 取消/退出 returns ``False`` so ``main()`` exits
    without ever showing the main window.
    """
    import os

    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    cloud = getattr(window, "_costflow_cloud", None)
    if cloud is None or not cloud.is_configured:
        return True  # offline single-machine — keep current behaviour

    try:
        remembered = cloud.remembered_user()
    except Exception:
        remembered = None
    if remembered:
        _apply_session(
            window,
            remembered.get("user_id", ""),
            remembered.get("username", ""),
            offline=True,
        )
        return True

    dlg = LoginGateDialog(cloud, parent=window)
    if dlg.exec() == QDialog.DialogCode.Accepted:
        _apply_session(
            window,
            cloud.current_user_id(),
            cloud.current_username(),
            offline=False,
        )
        return True
    return False
