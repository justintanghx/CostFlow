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
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

# role code → friendly Chinese label (matches services/permissions.py roles)。
# owner 锁定 3 角色(2026-06-16): 超级管理员 / 编辑者(=editor, 默认可编辑全部, 可按项目/类型范围收窄) /
# 访客(全只读)。admin/special_editor 为历史角色 — 引擎仍认(special_editor 与 editor 等同对待),
# 保留标签以便正确显示既有用户, 但不再供新分配(见 ASSIGNABLE_ROLES)。
ROLE_LABELS = {
    "super_admin": "超级管理员",
    "admin": "管理员(旧)",
    "special_editor": "编辑者(编制人·旧)",
    "editor": "编辑者",
    "guest": "访客",
}
# Roles an admin can assign in the create / change-role pickers (order = pick order)。
# owner 决策: 只给这 3 个 —— 编辑者(默认/最常用, 可编辑全部, 再按范围收) / 访客 / 超级管理员。
# 范围(可编辑项目/类型)与导入分项控权走「权限配置」面板(PermissionCustomizeDialog), 不在这里。
ASSIGNABLE_ROLES = ["editor", "guest", "super_admin"]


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


# 权限重做(owner 2026-06-16): 可逐项控权的「导入」操作(action code, 友好中文)。勾 = 允许导入,
# 取消勾 = 写一条 import_* 的 deny 规则把该项对该用户关掉。顺序 = 展示顺序。见 services/permissions
# 的 IMPORT_ACTIONS。这些导入对应客户端各 _v2_import_* 入口(Step4 接线时逐处按对应 action 检查)。
IMPORT_ACTION_LABELS = [
    ("import_source_data", "源数据（Lark / Payment / Ramp）"),
    ("import_cost_code_dict", "科目释义"),
    ("import_project_master", "标准项目名称"),
    ("import_vendor_master", "标准供应商库"),
    ("import_project_area", "项目信息（面积表）"),
    ("import_contract_scope", "承包范围表"),
    ("import_contract_ledger", "合同台账"),
    ("import_worker_roster", "工人名单"),
    ("import_budget", "项目预算"),
]


class PermissionCustomizeDialog(QDialog):
    """权限配置(权限重做): 给「编辑者」圈定可编辑范围 + 逐项开关导入权限(写 cloud_permission_rules)。

    - **可编辑范围**: 勾选「可编辑项目」/「可编辑项目类型」。都不勾 = 可编辑全部(默认); 勾了则
      只有勾中的项目 / 类型可编辑, 其余只读。查看不受限(任何人都能看全部)。
    - **导入权限**: 每项导入一个勾(默认全勾 = 允许); 取消勾 = 该用户禁止该项导入。
    规则写本地并入队同步, 别机据此判权。角色本身在「编辑资料…」里改(走服务器), 这里只叠加细粒度配置。
    """

    def __init__(self, user_id: str, username: str, db, parent=None):
        super().__init__(parent)
        from costflow.services.permissions import (
            PermissionService,
            distinct_project_types,
            distinct_projects,
        )

        self.user_id = user_id
        self.svc = PermissionService(db)
        self._projects = distinct_projects(db)
        self._types = distinct_project_types(db)
        self._project_items: list[tuple[str, QListWidgetItem]] = []
        self._type_items: list[tuple[str, QListWidgetItem]] = []
        self._import_checks: dict[str, QCheckBox] = {}
        self.setWindowTitle(f"权限配置 — {username}")
        self.setMinimumSize(520, 560)
        self._build_ui()
        self._load()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        roles = self.svc.user_context(self.user_id).roles
        role_txt = "、".join(ROLE_LABELS.get(r, r) for r in sorted(roles)) or "（未分配，按访客处理）"
        lbl_role = QLabel(f"当前角色：{role_txt}　（角色在「编辑资料…」里改）", self)
        lbl_role.setStyleSheet("color:#5f6368;")
        outer.addWidget(lbl_role)

        scope_box = QGroupBox("可编辑范围（只对「编辑者」生效）", self)
        sb = QVBoxLayout(scope_box)
        note = QLabel(
            "都不勾 = 可编辑全部项目；勾选后，只有勾中的项目 / 类型可编辑，其余只读。\n"
            "查看不受限——任何人都能看全部。",
            self,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#5f6368;")
        sb.addWidget(note)
        lists = QHBoxLayout()
        pcol = QVBoxLayout()
        pcol.addWidget(QLabel("可编辑项目：", self))
        self.lst_projects = QListWidget(self)
        for pid, name in self._projects:
            it = QListWidgetItem(name, self.lst_projects)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, pid)
            self._project_items.append((pid, it))
        pcol.addWidget(self.lst_projects)
        lists.addLayout(pcol)
        tcol = QVBoxLayout()
        tcol.addWidget(QLabel("可编辑项目类型：", self))
        self.lst_types = QListWidget(self)
        for t in self._types:
            it = QListWidgetItem(t, self.lst_types)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, t)
            self._type_items.append((t, it))
        tcol.addWidget(self.lst_types)
        lists.addLayout(tcol)
        sb.addLayout(lists)
        outer.addWidget(scope_box)

        imp_box = QGroupBox("导入权限（勾 = 允许该用户导入；不勾 = 禁止）", self)
        ib = QVBoxLayout(imp_box)
        for action, label in IMPORT_ACTION_LABELS:
            chk = QCheckBox(label, self)
            chk.setChecked(True)
            self._import_checks[action] = chk
            ib.addWidget(chk)
        outer.addWidget(imp_box)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

    def _load(self) -> None:
        scope = self.svc.list_edit_scope(self.user_id)
        pset = set(scope["projects"])
        tset = set(scope["types"])
        for pid, it in self._project_items:
            it.setCheckState(Qt.CheckState.Checked if pid in pset else Qt.CheckState.Unchecked)
        for t, it in self._type_items:
            it.setCheckState(Qt.CheckState.Checked if t in tset else Qt.CheckState.Unchecked)
        rules = {
            r["action"]: r["effect"]
            for r in self.svc.list_permission_rules(self.user_id)
            if r["scope_type"] == "global"
        }
        for action, chk in self._import_checks.items():
            chk.setChecked(rules.get(action) != "deny")

    def _save(self) -> None:
        try:
            projects = [
                pid for pid, it in self._project_items if it.checkState() == Qt.CheckState.Checked
            ]
            types = [t for t, it in self._type_items if it.checkState() == Qt.CheckState.Checked]
            self.svc.set_edit_scope(self.user_id, project_ids=projects, project_types=types)
            for action, chk in self._import_checks.items():
                if chk.isChecked():
                    self.svc.clear_permission_rule(subject_id=self.user_id, action=action)
                else:
                    self.svc.set_permission_rule(
                        subject_id=self.user_id, action=action, effect="deny"
                    )
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "权限配置", f"保存失败：\n{e}")
            return
        self.accept()


class UserManagementDialog(QDialog):
    """Admin window: list / create / reset-password / role / enable-disable."""

    COLS = ["用户名", "姓名", "部门", "角色", "状态", "最近登录"]

    def __init__(self, client, parent=None, *, gateway_client=None):
        super().__init__(parent)
        self._client = client
        self._gateway = gateway_client  # GatewayClient(可空): 设每用户 AI 额度用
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
        self.btn_perms = QPushButton("权限个性化…", self)
        self.btn_perms.clicked.connect(self._on_customize_permissions)
        bar.addWidget(self.btn_perms)
        self.btn_ai_quota = QPushButton("AI 额度…", self)
        self.btn_ai_quota.clicked.connect(self._on_ai_quota)
        bar.addWidget(self.btn_ai_quota)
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

    def _on_customize_permissions(self) -> None:
        u = self._selected()
        if not u:
            return
        db = getattr(self._client, "db", None)
        if db is None:
            QMessageBox.information(self, "权限个性化", "本地数据库不可用，无法配置个性化权限。")
            return
        dlg = PermissionCustomizeDialog(
            u["user_id"], u.get("username") or u["user_id"], db, self
        )
        dlg.exec()

    def _on_ai_quota(self) -> None:
        u = self._selected()
        if not u:
            return
        if self._gateway is None:
            QMessageBox.information(self, "AI 额度", "未配置 AI 网关，无法设置 AI 额度。")
            return
        from costflow.views.ai_quota_dialog import AiQuotaDialog

        AiQuotaDialog(
            self._gateway,
            u["user_id"],
            u.get("display_name") or u.get("username") or u["user_id"],
            parent=self,
        ).exec()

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
