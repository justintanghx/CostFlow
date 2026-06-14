"""Admin 用户管理 window (Phase 2).

Lets an admin create team accounts, reset other people's passwords, change roles
and enable/disable logins. The privileged work happens on the server-side admin
helper (admin_service/) which holds the master key — this window only sends the
admin's own login token. See ``CloudClient.admin_*`` in ``services/cloud.py``.
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

# role code → friendly Chinese label (matches services/permissions.py roles)
ROLE_LABELS = {
    "super_admin": "超级管理员",
    "admin": "管理员",
    "special_editor": "特殊编辑",
    "editor": "编辑",
    "guest": "访客",
}
# Roles an admin can assign in the create / change-role pickers (order = pick order).
ASSIGNABLE_ROLES = ["editor", "special_editor", "guest", "admin", "super_admin"]


def role_label(code: str) -> str:
    return ROLE_LABELS.get(code, code or "编辑")


class _CreateUserDialog(QDialog):
    """Collect the fields for a new account."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建用户")
        self.setMinimumWidth(360)
        outer = QVBoxLayout(self)
        intro = QLabel("为团队成员开一个账号。用户名用来登录（无需邮箱）。", self)
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_username = QLineEdit(self)
        self.edt_username.setPlaceholderText("如 zhangsan（字母/数字）")
        form.addRow("用户名:", self.edt_username)
        self.edt_display = QLineEdit(self)
        self.edt_display.setPlaceholderText("如 张三")
        form.addRow("姓名:", self.edt_display)
        self.edt_department = QLineEdit(self)
        form.addRow("部门:", self.edt_department)
        self.edt_password = QLineEdit(self)
        self.edt_password.setPlaceholderText("初始密码，至少 6 位")
        form.addRow("初始密码:", self.edt_password)
        self.cmb_role = QComboBox(self)
        for r in ASSIGNABLE_ROLES:
            self.cmb_role.addItem(role_label(r), r)
        form.addRow("角色:", self.cmb_role)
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
        btn_ok = QPushButton("创建", self)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._validate)
        row.addWidget(btn_ok)
        outer.addLayout(row)

    def _validate(self) -> None:
        if not self.edt_username.text().strip():
            self._error("请填写用户名。")
            return
        if len(self.edt_password.text()) < 6:
            self._error("初始密码至少 6 位。")
            return
        self.accept()

    def _error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(True)

    def values(self) -> dict:
        return {
            "username": self.edt_username.text().strip(),
            "password": self.edt_password.text(),
            "display_name": self.edt_display.text().strip(),
            "department": self.edt_department.text().strip(),
            "role": self.cmb_role.currentData(),
        }


class _EditUserDialog(QDialog):
    """Edit an existing user's 姓名 / 部门 / 角色 (double-click or 编辑资料…)."""

    def __init__(self, user: dict, parent=None):
        super().__init__(parent)
        self._user = user
        self.setWindowTitle(f"编辑资料 — {user.get('username') or ''}")
        self.setMinimumWidth(360)
        outer = QVBoxLayout(self)
        intro = QLabel(
            f"用户名「{user.get('username') or ''}」不可改；可修改姓名、部门、角色。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_display = QLineEdit(self)
        self.edt_display.setText(user.get("display_name") or "")
        self.edt_display.setPlaceholderText("如 张三")
        form.addRow("姓名:", self.edt_display)
        self.edt_department = QLineEdit(self)
        self.edt_department.setText(user.get("department") or "")
        form.addRow("部门:", self.edt_department)
        self.cmb_role = QComboBox(self)
        for r in ASSIGNABLE_ROLES:
            self.cmb_role.addItem(role_label(r), r)
        idx = self.cmb_role.findData(user.get("role") or "editor")
        if idx >= 0:
            self.cmb_role.setCurrentIndex(idx)
        form.addRow("角色:", self.cmb_role)
        outer.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        btn_ok = QPushButton("保存", self)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        row.addWidget(btn_ok)
        outer.addLayout(row)

    def values(self) -> dict:
        return {
            "display_name": self.edt_display.text().strip(),
            "department": self.edt_department.text().strip(),
            "role": self.cmb_role.currentData(),
        }


class _PasswordDialog(QDialog):
    """Collect a new password (with confirmation) for resetting another user."""

    def __init__(self, username: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("重置密码")
        self.setMinimumWidth(340)
        outer = QVBoxLayout(self)
        intro = QLabel(f"为「{username}」设置一个新密码。", self)
        intro.setWordWrap(True)
        outer.addWidget(intro)
        form = QFormLayout()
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
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        btn_ok = QPushButton("确定", self)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._validate)
        row.addWidget(btn_ok)
        outer.addLayout(row)

    def _validate(self) -> None:
        if len(self.edt_new.text()) < 6:
            self.lbl_error.setText("新密码至少 6 位。")
            self.lbl_error.setVisible(True)
            return
        if self.edt_new.text() != self.edt_confirm.text():
            self.lbl_error.setText("两次输入的新密码不一致。")
            self.lbl_error.setVisible(True)
            return
        self.accept()

    def password(self) -> str:
        return self.edt_new.text()


class _ApproveRequestDialog(QDialog):
    """Set an initial password + role when approving an account request."""

    def __init__(self, username: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("通过申请")
        self.setMinimumWidth(360)
        outer = QVBoxLayout(self)
        intro = QLabel(
            f"为「{username}」开通账号。设一个初始密码，开通后请把"
            f"「用户名 + 初始密码」告诉本人。",
            self,
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)
        form = QFormLayout()
        self.edt_password = QLineEdit(self)
        self.edt_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_password.setPlaceholderText("至少 6 位")
        form.addRow("初始密码:", self.edt_password)
        self.cmb_role = QComboBox(self)
        for r in ASSIGNABLE_ROLES:
            self.cmb_role.addItem(role_label(r), r)
        form.addRow("角色:", self.cmb_role)
        outer.addLayout(form)
        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)
        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = QPushButton("取消", self)
        b_cancel.clicked.connect(self.reject)
        row.addWidget(b_cancel)
        b_ok = QPushButton("开通", self)
        b_ok.setDefault(True)
        b_ok.clicked.connect(self._validate)
        row.addWidget(b_ok)
        outer.addLayout(row)

    def _validate(self) -> None:
        if len(self.edt_password.text()) < 6:
            self.lbl_error.setText("初始密码至少 6 位。")
            self.lbl_error.setVisible(True)
            return
        self.accept()

    def password(self) -> str:
        return self.edt_password.text()

    def role(self) -> str:
        return self.cmb_role.currentData()


class AccountRequestsDialog(QDialog):
    """Admin review of pending 注册申请: 通过(开通账号) / 拒绝."""

    COLS = ["用户名", "姓名", "部门", "备注", "申请时间"]

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._rows: list[dict] = []
        self.approved_any = False
        self.setWindowTitle("账号申请")
        self.setMinimumSize(620, 360)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.btn_approve = QPushButton("通过并开通…", self)
        self.btn_approve.clicked.connect(self._on_approve)
        bar.addWidget(self.btn_approve)
        self.btn_reject = QPushButton("拒绝", self)
        self.btn_reject.clicked.connect(self._on_reject)
        bar.addWidget(self.btn_reject)
        bar.addStretch(1)
        btn_refresh = QPushButton("刷新", self)
        btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        outer.addWidget(self.lbl_status)

    def refresh(self) -> None:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._rows = self._client.admin_list_account_requests()
        except Exception as e:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "账号申请", f"无法加载申请列表：\n{e}")
            return
        QGuiApplication.restoreOverrideCursor()
        self.table.setRowCount(len(self._rows))
        for i, r in enumerate(self._rows):
            cells = [
                r.get("username") or "",
                r.get("display_name") or "",
                r.get("department") or "",
                r.get("note") or "",
                (r.get("created_at") or "")[:19].replace("T", " "),
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        if self._rows:
            self.lbl_status.setText(f"{len(self._rows)} 个待审核申请。")
        else:
            self.lbl_status.setText("没有待审核的申请。")

    def _selected(self) -> Optional[dict]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "账号申请", "请先选中一个申请。")
            return None
        return self._rows[rows[0].row()]

    def _on_approve(self) -> None:
        r = self._selected()
        if not r:
            return
        dlg = _ApproveRequestDialog(r.get("username") or "", self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._client.admin_approve_request(r["id"], dlg.password(), dlg.role())
        except Exception as e:
            QMessageBox.warning(self, "通过申请", f"开通失败：\n{e}")
            return
        self.approved_any = True
        QMessageBox.information(
            self, "已开通",
            f"账号「{r.get('username')}」已开通。请把用户名和初始密码告诉本人。",
        )
        self.refresh()

    def _on_reject(self) -> None:
        r = self._selected()
        if not r:
            return
        if QMessageBox.question(
            self, "拒绝申请", f"确定拒绝「{r.get('username')}」的申请吗？"
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self._client.admin_reject_request(r["id"])
        except Exception as e:
            QMessageBox.warning(self, "拒绝申请", f"操作失败：\n{e}")
            return
        self.refresh()


class UserManagementDialog(QDialog):
    """Admin window: list / create / reset-password / role / enable-disable."""

    COLS = ["用户名", "姓名", "部门", "角色", "状态", "最近登录"]

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._rows: list[dict] = []
        self.setWindowTitle("用户管理")
        self.setMinimumSize(680, 420)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        bar = QHBoxLayout()
        btn_new = QPushButton("＋ 新建用户", self)
        btn_new.clicked.connect(self._on_create)
        bar.addWidget(btn_new)
        self.btn_reset = QPushButton("重置密码", self)
        self.btn_reset.clicked.connect(self._on_reset_password)
        bar.addWidget(self.btn_reset)
        self.btn_edit = QPushButton("编辑资料…", self)
        self.btn_edit.clicked.connect(self._on_edit_user)
        bar.addWidget(self.btn_edit)
        self.btn_active = QPushButton("停用/启用", self)
        self.btn_active.clicked.connect(self._on_toggle_active)
        bar.addWidget(self.btn_active)
        self.btn_requests = QPushButton("账号申请…", self)
        self.btn_requests.clicked.connect(self._on_requests)
        bar.addWidget(self.btn_requests)
        bar.addStretch(1)
        btn_refresh = QPushButton("刷新", self)
        btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.doubleClicked.connect(lambda *_: self._on_edit_user())
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        outer.addWidget(self.lbl_status)

    # ---- data ----
    def refresh(self) -> None:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._rows = self._client.admin_list_users()
        except Exception as e:
            QGuiApplication.restoreOverrideCursor()
            self.lbl_status.setText("加载失败。")
            QMessageBox.warning(self, "用户管理", f"无法加载用户列表：\n{e}")
            return
        QGuiApplication.restoreOverrideCursor()
        self._rows.sort(key=lambda r: (r.get("username") or "").lower())
        self.table.setRowCount(len(self._rows))
        for i, u in enumerate(self._rows):
            cells = [
                u.get("username") or "",
                u.get("display_name") or "",
                u.get("department") or "",
                role_label(u.get("role") or "editor"),
                "正常" if u.get("active", True) else "已停用",
                (u.get("last_sign_in_at") or "")[:19].replace("T", " "),
            ]
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if j == 4 and not u.get("active", True):
                    item.setForeground(Qt.GlobalColor.red)
                self.table.setItem(i, j, item)
        self.lbl_status.setText(f"共 {len(self._rows)} 个账号。")

    def _selected(self) -> Optional[dict]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "用户管理", "请先在列表里选中一个账号。")
            return None
        return self._rows[rows[0].row()]

    # ---- actions ----
    def _on_create(self) -> None:
        dlg = _CreateUserDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.values()
        try:
            self._client.admin_create_user(
                v["username"], v["password"],
                display_name=v["display_name"], department=v["department"],
                role=v["role"],
            )
        except Exception as e:
            QMessageBox.warning(self, "新建用户", f"创建失败：\n{e}")
            return
        QMessageBox.information(
            self, "新建用户",
            f"账号「{v['username']}」已创建。\n请把用户名和初始密码告诉本人，"
            f"建议本人首次登录后自行修改密码。",
        )
        self.refresh()

    def _on_reset_password(self) -> None:
        u = self._selected()
        if not u:
            return
        dlg = _PasswordDialog(u.get("username") or "", self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._client.admin_reset_password(u["user_id"], dlg.password())
        except Exception as e:
            QMessageBox.warning(self, "重置密码", f"重置失败：\n{e}")
            return
        QMessageBox.information(self, "重置密码", "密码已重置。请把新密码告诉本人。")

    def _on_edit_user(self) -> None:
        u = self._selected()
        if not u:
            return
        dlg = _EditUserDialog(u, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.values()
        try:
            self._client.admin_update_user(
                u["user_id"],
                display_name=v["display_name"],
                department=v["department"],
                role=v["role"],
            )
        except Exception as e:
            QMessageBox.warning(self, "编辑资料", f"保存失败：\n{e}")
            return
        self.refresh()

    def _on_requests(self) -> None:
        dlg = AccountRequestsDialog(self._client, self)
        dlg.exec()
        if getattr(dlg, "approved_any", False):
            self.refresh()  # newly-approved accounts now show in the list

    def _on_toggle_active(self) -> None:
        u = self._selected()
        if not u:
            return
        active_now = u.get("active", True)
        verb = "停用" if active_now else "启用"
        if QMessageBox.question(
            self, f"{verb}账号",
            f"确定要{verb}「{u.get('username')}」吗？"
            + ("\n停用后该账号将无法登录。" if active_now else ""),
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self._client.admin_set_active(u["user_id"], not active_now)
        except Exception as e:
            QMessageBox.warning(self, f"{verb}账号", f"操作失败：\n{e}")
            return
        self.refresh()
