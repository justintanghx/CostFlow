"""Cloud sync login dialog (Phase 19 — stub).

A simple Supabase login form that defers all real work to
``costflow.services.cloud.CloudClient``. If the cloud client isn't configured
yet (no Supabase URL / Anon Key), the dialog exposes a small "高级设置…"
section where the user can paste those credentials. Both fields are optional
in the UI — the dialog falls back to a clear "云端同步功能开发中" message if
the Supabase library isn't installed.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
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
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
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

    def _account_creation_disabled_notice(self) -> None:
        QMessageBox.information(
            self,
            "注册",
            "注册功能将在后续版本接入。当前请联系管理员开通 Supabase 账号。",
        )

    def _on_login(self) -> None:
        if self._client is None:
            QMessageBox.information(
                self,
                "云端同步",
                "云端同步功能开发中，敬请期待。\n（需要先安装 supabase Python 包并配置项目地址）",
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
            QMessageBox.information(self, "请填写", "请同时填写邮箱与密码后再登录。")
            return

        try:
            ok = self._client.login_with_username(email, pwd)
        except Exception as e:
            QMessageBox.warning(self, "登录失败", str(e))
            return

        if ok:
            QMessageBox.information(self, "登录成功", "云端账号已登录。")
            self.accept()
        else:
            QMessageBox.warning(self, "登录失败", "邮箱或密码不正确。")


# 浅色「高级感」登录表单（大改造 Part1 Phase2）：白底漂浮卡片(#Gate 圆角+细边)，圆润浅灰
# 输入框、绿色主按钮 + 绿色点缀。左白右深 → 与右侧深色看板形成对比(owner 要的「对比感」)。
_GATE_QSS = """
#Gate { background: #FFFFFF; border-radius: 24px; border: 1px solid #ECEFF3; }
#Brand { font-size: 16px; font-weight: 700; color: #1C2430; }
#ModeLink { border: none; background: transparent; color: #8A93A3; font-size: 13px; padding: 4px 6px; }
#ModeLink:hover { color: #1C2430; }
#Heading { font-size: 28px; font-weight: 700; color: #1C2430; }
#Subtitle { font-size: 13px; color: #8A93A3; }
#Pill { background: #F2F4F7; border-radius: 14px; border: 1.5px solid #E6EAF0; }
#PillIcon { font-size: 15px; color: #9AA4B2; }
#PillEdit { background: transparent; border: none; font-size: 14px; color: #1C2430; }
#Forgot { border: none; background: transparent; color: #107C41; font-size: 12px; }
#Forgot:hover { color: #0C5F32; }
#Primary { background: #16A34A; color: #FFFFFF; border: none; border-radius: 14px; font-size: 15px; font-weight: 700; }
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
    登录成功 / 选「离线进入」时发 :attr:`submitted`，由宿主接住 ``accept()``。
    """

    submitted = pyqtSignal()

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self.offline_login = False  # set True when the user picks "离线进入"
        self.setObjectName("Gate")
        self.setStyleSheet(_GATE_QSS)
        self.setMinimumWidth(360)
        self.setMaximumWidth(460)
        self._build_ui()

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
        brand = QLabel("CostFlow_X", self)
        brand.setObjectName("Brand")
        header.addWidget(brand)
        header.addStretch(1)
        outer.addLayout(header)

        self.lbl_heading = QLabel("登录", self)
        self.lbl_heading.setObjectName("Heading")
        outer.addWidget(self.lbl_heading)
        self.lbl_sub = QLabel("欢迎回来，请登录你的账号。", self)
        self.lbl_sub.setObjectName("Subtitle")
        self.lbl_sub.setWordWrap(True)
        outer.addWidget(self.lbl_sub)

        outer.addSpacing(4)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_signin_page())
        outer.addWidget(self.stack)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setObjectName("Error")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        self._prefill_remembered()

    def _prefill_remembered(self) -> None:
        """Pre-fill the username (and offer an explicit offline entry) when a prior
        login was remembered. The dialog is still always shown — the user must click
        to enter; nothing auto-admits."""
        try:
            rem = self._client.remembered_user()
        except Exception:
            rem = None
        name = (rem or {}).get("username") or ""
        if not name:
            return
        self.edt_username.setText(name)
        self.edt_password.setFocus()
        self.btn_offline.setText(f"离线进入（上次账号：{name}）")
        requires_password_change = bool((rem or {}).get("force_password_change"))
        self.btn_offline.setVisible(not requires_password_change)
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
        """Enter offline as the remembered identity (explicit click, no password)."""
        try:
            if self._client.remembered_user_requires_password_change():
                from costflow.services.i18n import t

                self._error(t("login.force_password_change.required"))
                return
        except Exception:
            pass
        self.offline_login = True
        self.submitted.emit()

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
        self.chk_remember = QCheckBox("记住用户名", page)
        self.chk_remember.setChecked(True)
        row.addWidget(self.chk_remember)
        self.chk_remember_pw = QCheckBox("记住密码", page)
        # 记住密码隐含记住用户名(没用户名没法自动填密码)。
        self.chk_remember_pw.toggled.connect(
            lambda on: self.chk_remember.setChecked(True) if on else None
        )
        row.addWidget(self.chk_remember_pw)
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

        # Offline entry as the last identity — shown only when one was remembered,
        # so a launch with no network is still possible by an explicit click (never
        # silently; the user always presses something to enter).
        self.btn_offline = QPushButton("", page)
        self.btn_offline.setObjectName("Forgot")
        self.btn_offline.setFlat(True)
        self.btn_offline.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_offline.clicked.connect(self._on_offline)
        self.btn_offline.setVisible(False)
        v.addWidget(self.btn_offline, alignment=Qt.AlignmentFlag.AlignHCenter)
        return page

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
        remember_pw = self.chk_remember_pw.isChecked()
        try:
            ok = self._client.login_with_username(
                username,
                pwd,
                remember=self.chk_remember.isChecked() or remember_pw,
                remember_password=remember_pw,
            )
        except Exception as e:
            self.btn_login.setEnabled(True)
            self._error(f"登录失败：{e}")
            return
        self.btn_login.setEnabled(True)
        if ok:
            try:
                from costflow.services import cloud_diagnostics
                from costflow.services.business_api_client import (
                    build_business_api_client_from_cloud,
                )

                diagnostics_client = build_business_api_client_from_cloud(
                    getattr(self._client, "db", None),
                    self._client,
                )
                cloud_diagnostics.set_active_client(diagnostics_client)
                cloud_diagnostics.upload_event_async(
                    diagnostics_client,
                    severity="info",
                    component="desktop.login",
                    message="desktop login succeeded",
                    context={
                        "event_type": "login",
                        "outcome": "succeeded",
                        "username": username,
                    },
                )
            except Exception:
                pass
            self.submitted.emit()
        else:
            self._error("用户名或密码不正确。")


class LoginGateDialog(QDialog):
    """登录小弹窗 —— 现在只包一层 :class:`LoginForm`（逻辑全在 form 里）。

    保留此类及其公开属性（``edt_username`` / ``edt_password`` / ``chk_remember_pw`` /
    ``btn_offline`` / ``offline_login`` / ``_on_offline``）是为了向后兼容既有调用方与
    测试。整屏分栏登录见 :class:`costflow.views.shell.login_window.LoginWindow`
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


def _apply_session(window, user_id: str, username: str, *, offline: bool) -> None:
    """Fill the window's SessionContext after a successful (online/offline) login.

    也把 JWT 里的角色「桥接」进本地库(Phase 5 角色传播): 在线登录写一行 active 的 cloud_profiles
    + 把该用户角色写进 cloud_user_roles —— 因为 ``PermissionService.check()`` 读的是**本地**这两张表。
    没有这步, 登录后的非 ``local`` 用户在本机会被判成「没角色」→ 处处被拒。离线登录沿用上次在线
    登录已存进本地的角色。"""
    sess = getattr(window, "session", None)
    if sess is not None:
        try:
            sess.apply_login(
                user_id=user_id or "local",
                username=username or "",
                is_offline=offline,
            )
        except Exception as e:
            print(f"apply session warning: {e}")
    _seed_local_identity(window, user_id, username, offline=offline)


def _seed_local_identity(window, user_id: str, username: str, *, offline: bool) -> None:
    """把登录用户在本机标记为 active + 写入其角色, 让本地权限判定生效(见 ``_apply_session``)。"""
    db = getattr(window, "_costflow_db", None)
    uid = (user_id or "").strip()
    if db is None or not uid or uid == "local":
        return  # local 兜底用户无需(user_context 直接给 super_admin)
    try:
        import time as _t

        from costflow.services.permissions import STATUS_ACTIVE, PermissionService

        now = str(_t.time())
        # 1) 本地标记该用户「在用(active)」—— user_context 要看 cloud_profiles.status。
        db.execute(
            "INSERT INTO cloud_profiles(user_id, org_id, display_name, status, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
            "status=excluded.status, display_name=excluded.display_name, updated_at=excluded.updated_at",
            (uid, "local", username or uid, STATUS_ACTIVE, now, now),
        )
        # 2) 在线登录 → 用 JWT 里的角色刷新本地(管理员经 GoTrue 设的才是权威)。离线 → 不动, 沿用上次。
        if not offline:
            cloud = getattr(window, "_costflow_cloud", None)
            role = cloud.current_role() if cloud is not None else ""
            if role:
                PermissionService(db).set_roles(uid, {role}, updated_by=uid)
    except Exception as e:
        print(f"seed local identity warning: {e}")


def _apply_session_readonly_reason(window, reason: str) -> None:
    """Attach or clear the Phase 9S offline-relogin read-only reason on the window."""
    try:
        window._costflow_session_readonly_reason = reason or None
    except Exception as e:
        print(f"session readonly reason warning: {e}")


def run_login_gate(window, *, login_parent="use_window") -> bool:
    """Startup login gate (Phase 1 登录). Return ``True`` to proceed, ``False`` to exit.

    The login window is **always shown** when a server is configured — even for a
    remembered user (the username is merely pre-filled). Nothing auto-admits: the
    user must press 登录 (online) or, when a prior login was remembered, the
    explicit 离线进入 button. A successful entry fills ``window.session`` and returns
    ``True``; 取消/退出 returns ``False`` so ``main()`` exits without showing the
    main window. Bypassed (returns ``True``) only for pytest, no cloud client, or an
    unconfigured server (offline single-machine — the historical no-login build).
    """
    import os

    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    cloud = getattr(window, "_costflow_cloud", None)
    if cloud is None or not cloud.is_configured:
        return True  # offline single-machine — keep current behaviour

    # Phase 2 登录窗: 整屏左右分栏(左=LoginForm 表单, 右=仿真看板)。复用同一套认证逻辑。
    from costflow.views.shell.login_window import LoginWindow

    # At startup the MainWindow is deliberately still hidden.  Parenting the
    # login window to it makes Qt create an owned tool window with no taskbar
    # entry, so the user cannot discover or activate it.
    parent = window if login_parent == "use_window" else login_parent
    dlg = LoginWindow(cloud, parent=parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return False
    if getattr(dlg, "offline_login", False):
        rem = {}
        try:
            rem = cloud.remembered_user() or {}
        except Exception:
            rem = {}
        if rem.get("force_password_change"):
            return False
        _apply_session(window, rem.get("user_id", ""), rem.get("username", ""), offline=True)
        try:
            _apply_session_readonly_reason(window, cloud.offline_relogin_readonly_reason())
        except Exception:
            _apply_session_readonly_reason(window, "")
    else:
        _apply_session_readonly_reason(window, "")
        if cloud.current_user_requires_password_change():
            from costflow.views.account_dialogs import ChangePasswordDialog

            if ChangePasswordDialog(cloud, parent=window).exec() != QDialog.DialogCode.Accepted:
                clear_live_session = getattr(cloud, "clear_live_session", None)
                if callable(clear_live_session):
                    clear_live_session()
                return False
        try:
            needs_admin_mfa = bool(
                getattr(cloud, "current_user_needs_admin_mfa_enrollment", lambda: False)()
            )
        except Exception as e:
            from costflow.services.i18n import t

            QMessageBox.warning(
                window,
                t("dlg.account.admin_mfa.title"),
                t("dlg.account.admin_mfa.err_check").format(error=e),
            )
            clear_live_session = getattr(cloud, "clear_live_session", None)
            if callable(clear_live_session):
                clear_live_session()
            return False
        if needs_admin_mfa:
            from costflow.views.account_dialogs import AdminMfaEnrollmentDialog

            if AdminMfaEnrollmentDialog(cloud, parent=window).exec() != QDialog.DialogCode.Accepted:
                clear_live_session = getattr(cloud, "clear_live_session", None)
                if callable(clear_live_session):
                    clear_live_session()
                return False
        _apply_session(window, cloud.current_user_id(), cloud.current_username(), offline=False)
    return True
