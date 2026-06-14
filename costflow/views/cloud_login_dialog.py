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
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout,
    QWidget,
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


_GATE_QSS = """
#Gate { background: #ffffff; }
#Brand { font-size: 15px; font-weight: 600; color: #1c1c1e; }
#ModeLink { border: none; background: transparent; color: #6e6e73; font-size: 13px; padding: 4px 6px; }
#ModeLink:hover { color: #1c1c1e; }
#Heading { font-size: 27px; font-weight: 600; color: #1c1c1e; }
#Subtitle { font-size: 13px; color: #8a8a8e; }
#Pill { background: #f3f3f6; border-radius: 23px; border: 1.5px solid #f3f3f6; }
#PillIcon { font-size: 15px; color: #8a8a8e; }
#PillEdit { background: transparent; border: none; font-size: 14px; color: #1c1c1e; }
#Forgot { border: none; background: transparent; color: #0067c0; font-size: 12px; }
#Forgot:hover { color: #0a4fa0; }
#Primary { background: #1c1c1e; color: #ffffff; border: none; border-radius: 23px; font-size: 15px; font-weight: 600; }
#Primary:hover { background: #34343a; }
#Primary:pressed { background: #000000; }
#Primary:disabled { background: #c7c7cc; color: #ffffff; }
#Error { color: #d92d20; font-size: 13px; }
#Hint { color: #8a8a8e; font-size: 12px; }
QCheckBox { color: #5b5b60; font-size: 13px; spacing: 7px; }
"""


class LoginGateDialog(QDialog):
    """Startup login gate (Phase 1 登录) — modern 登录 ⇄ 注册 card.

    Apple / Windows-11-flavoured: rounded pill inputs, a clean primary button and
    a 登录/注册 toggle. The server URL + anon key are **never** shown — they are
    baked into the build (see :meth:`CloudClient.ensure_default_config`). 登录
    defers to ``CloudClient.login_with_username``; 注册 files an account request
    (``PermissionService.submit_account_request``) for admin approval. Closing the
    window / Esc rejects, and the caller (:func:`run_login_gate`) treats a
    non-accepted result as "quit the program".
    """

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._signup = False
        self.setObjectName("Gate")
        self.setWindowTitle("CostFlow")
        self.setFixedWidth(400)
        self.setStyleSheet(_GATE_QSS)
        self._build_ui()
        self._set_mode(False)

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
        return frame, edit

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(30, 26, 30, 26)
        outer.setSpacing(14)

        # Header: logo + brand (left), mode-switch link (right).
        header = QHBoxLayout()
        header.setSpacing(8)
        try:
            from costflow.paths import asset_path

            pix = QPixmap(asset_path("logo.png"))
            if not pix.isNull():
                logo = QLabel(self)
                logo.setPixmap(
                    pix.scaledToHeight(24, Qt.TransformationMode.SmoothTransformation)
                )
                header.addWidget(logo)
        except Exception:
            pass
        brand = QLabel("CostFlow", self)
        brand.setObjectName("Brand")
        header.addWidget(brand)
        header.addStretch(1)
        self.btn_mode = QPushButton("注册", self)
        self.btn_mode.setObjectName("ModeLink")
        self.btn_mode.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode.clicked.connect(lambda: self._set_mode(not self._signup))
        header.addWidget(self.btn_mode)
        outer.addLayout(header)

        self.lbl_heading = QLabel("登录", self)
        self.lbl_heading.setObjectName("Heading")
        outer.addWidget(self.lbl_heading)
        self.lbl_sub = QLabel("", self)
        self.lbl_sub.setObjectName("Subtitle")
        self.lbl_sub.setWordWrap(True)
        outer.addWidget(self.lbl_sub)

        outer.addSpacing(4)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_signin_page())
        self.stack.addWidget(self._build_signup_page())
        outer.addWidget(self.stack)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setObjectName("Error")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

    def _build_signin_page(self) -> QWidget:
        page = QWidget(self)
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)

        pill_u, self.edt_username = self._pill("👤", "用户名")
        v.addWidget(pill_u)
        pill_p, self.edt_password = self._pill("🔒", "密码", password=True)
        v.addWidget(pill_p)
        self.edt_username.returnPressed.connect(self.edt_password.setFocus)
        self.edt_password.returnPressed.connect(self._on_login)

        row = QHBoxLayout()
        self.chk_remember = QCheckBox("记住我，下次自动登录", page)
        self.chk_remember.setChecked(True)
        row.addWidget(self.chk_remember)
        row.addStretch(1)
        self.btn_forgot = QPushButton("忘记密码？", page)
        self.btn_forgot.setObjectName("Forgot")
        self.btn_forgot.setFlat(True)
        self.btn_forgot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_forgot.clicked.connect(self._forgot_stub)
        row.addWidget(self.btn_forgot)
        v.addLayout(row)

        v.addSpacing(2)
        self.btn_login = QPushButton("登 录", page)
        self.btn_login.setObjectName("Primary")
        self.btn_login.setFixedHeight(46)
        self.btn_login.setDefault(True)
        self.btn_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_login.clicked.connect(self._on_login)
        v.addWidget(self.btn_login)
        return page

    def _build_signup_page(self) -> QWidget:
        page = QWidget(self)
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)

        pill_n, self.edt_su_name = self._pill("🪪", "姓名")
        v.addWidget(pill_n)
        pill_u, self.edt_su_user = self._pill("👤", "用户名（登录用，英文 / 数字）")
        v.addWidget(pill_u)
        pill_d, self.edt_su_dept = self._pill("🏢", "部门（选填）")
        v.addWidget(pill_d)

        v.addSpacing(2)
        self.btn_signup = QPushButton("提交注册申请", page)
        self.btn_signup.setObjectName("Primary")
        self.btn_signup.setFixedHeight(46)
        self.btn_signup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_signup.clicked.connect(self._on_signup)
        v.addWidget(self.btn_signup)

        hint = QLabel(
            "提交后需管理员审核开通，开通后用「用户名 + 初始密码」登录。", page
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        v.addWidget(hint)
        return page

    def _set_mode(self, signup: bool) -> None:
        self._signup = signup
        self.stack.setCurrentIndex(1 if signup else 0)
        self.lbl_heading.setText("注册" if signup else "登录")
        self.lbl_sub.setText(
            "填写信息提交注册申请。" if signup else "欢迎回来，请登录你的账号。"
        )
        self.btn_mode.setText("返回登录" if signup else "注册")
        self.lbl_error.setVisible(False)
        self.adjustSize()

    def _forgot_stub(self) -> None:
        QMessageBox.information(self, "忘记密码", "请联系管理员重置你的密码。")

    def _error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(True)
        self.adjustSize()

    def _on_login(self) -> None:
        if not self._client.is_configured:
            self._error("尚未连接服务器，暂时无法登录，请联系管理员。")
            return
        username = self.edt_username.text().strip()
        pwd = self.edt_password.text()
        if not username or not pwd:
            self._error("请输入用户名和密码。")
            return
        self.btn_login.setEnabled(False)
        try:
            ok = self._client.login_with_username(
                username, pwd, remember=self.chk_remember.isChecked()
            )
        except Exception as e:
            self.btn_login.setEnabled(True)
            self._error(f"登录失败：{e}")
            return
        self.btn_login.setEnabled(True)
        if ok:
            self.accept()
        else:
            self._error("用户名或密码不正确。")

    def _on_signup(self) -> None:
        name = self.edt_su_name.text().strip()
        username = self.edt_su_user.text().strip()
        dept = self.edt_su_dept.text().strip()
        if not name or not username:
            self._error("请至少填写姓名和用户名。")
            return
        from costflow.services.cloud import username_to_email

        email = username_to_email(username)
        display = f"{dept}·{name}" if dept else name
        self.btn_signup.setEnabled(False)
        try:
            from costflow.services.permissions import PermissionService

            PermissionService(self._client.db).submit_account_request(
                email=email, display_name=display
            )
        except Exception as e:
            self.btn_signup.setEnabled(True)
            self._error(f"提交失败：{e}")
            return
        self.btn_signup.setEnabled(True)
        QMessageBox.information(
            self,
            "注册申请已提交",
            "你的账号申请已提交，请等待管理员审核开通。\n开通后用「用户名 + 初始密码」登录。",
        )
        self._set_mode(False)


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
