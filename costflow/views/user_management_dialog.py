"""Admin user-management dialogs and windows."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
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

from ..services.cloud import validate_password_policy
from ..services.i18n import t

ROLE_LABEL_KEYS = {
    "super_admin": "dlg.user_mgmt.role.super_admin",
    "admin": "dlg.user_mgmt.role.admin",
    "special_editor": "dlg.user_mgmt.role.special_editor",
    "editor": "dlg.user_mgmt.role.editor",
    "guest": "dlg.user_mgmt.role.guest",
}

ASSIGNABLE_ROLES = ["editor", "guest", "super_admin"]

IMPORT_ACTION_LABEL_KEYS = [
    ("import_source_data", "dlg.permission_customize.import_source_data"),
    ("import_cost_code_dict", "dlg.permission_customize.import_cost_code_dict"),
    ("import_project_master", "dlg.permission_customize.import_project_master"),
    ("import_vendor_master", "dlg.permission_customize.import_vendor_master"),
    ("import_project_area", "dlg.permission_customize.import_project_area"),
    ("import_contract_scope", "dlg.permission_customize.import_contract_scope"),
    ("import_contract_ledger", "dlg.permission_customize.import_contract_ledger"),
    ("import_worker_roster", "dlg.permission_customize.import_worker_roster"),
    ("import_budget", "dlg.permission_customize.import_budget"),
]


def role_label(code: str) -> str:
    key = ROLE_LABEL_KEYS.get(code or "")
    if key:
        return t(key)
    return code or t("dlg.user_mgmt.role.default")


class _CreateUserDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("dlg.user_mgmt.create.title"))
        self.setMinimumWidth(360)

        outer = QVBoxLayout(self)
        intro = QLabel(t("dlg.user_mgmt.create.intro"), self)
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_username = QLineEdit(self)
        self.edt_username.setPlaceholderText(t("dlg.user_mgmt.placeholder.username"))
        form.addRow(t("dlg.user_mgmt.field.username"), self.edt_username)

        self.edt_display = QLineEdit(self)
        self.edt_display.setPlaceholderText(t("dlg.user_mgmt.placeholder.display_name"))
        form.addRow(t("dlg.user_mgmt.field.display_name"), self.edt_display)

        self.edt_department = QLineEdit(self)
        form.addRow(t("dlg.user_mgmt.field.department"), self.edt_department)

        self.edt_password = QLineEdit(self)
        self.edt_password.setPlaceholderText(t("dlg.user_mgmt.placeholder.initial_password"))
        form.addRow(t("dlg.user_mgmt.field.initial_password"), self.edt_password)

        self.cmb_role = QComboBox(self)
        for role in ASSIGNABLE_ROLES:
            self.cmb_role.addItem(role_label(role), role)
        form.addRow(t("dlg.user_mgmt.field.role"), self.cmb_role)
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
        btn_ok = QPushButton(t("dlg.user_mgmt.create.submit"), self)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._validate)
        row.addWidget(btn_ok)
        outer.addLayout(row)

    def _validate(self) -> None:
        username = self.edt_username.text().strip()
        if not username:
            self._error(t("dlg.user_mgmt.create.err_username"))
            return
        policy_error = validate_password_policy(username, self.edt_password.text())
        if policy_error:
            self._error(t(policy_error))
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
    def __init__(self, user: dict, parent=None):
        super().__init__(parent)
        self._user = user
        username = user.get("username") or ""
        self.setWindowTitle(t("dlg.user_mgmt.edit.title").format(username=username))
        self.setMinimumWidth(360)

        outer = QVBoxLayout(self)
        intro = QLabel(
            t("dlg.user_mgmt.edit.intro").format(username=username),
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5f6368;")
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_display = QLineEdit(self)
        self.edt_display.setText(user.get("display_name") or "")
        self.edt_display.setPlaceholderText(t("dlg.user_mgmt.placeholder.display_name"))
        form.addRow(t("dlg.user_mgmt.field.display_name"), self.edt_display)

        self.edt_department = QLineEdit(self)
        self.edt_department.setText(user.get("department") or "")
        form.addRow(t("dlg.user_mgmt.field.department"), self.edt_department)

        self.cmb_role = QComboBox(self)
        for role in ASSIGNABLE_ROLES:
            self.cmb_role.addItem(role_label(role), role)
        idx = self.cmb_role.findData(user.get("role") or "editor")
        if idx >= 0:
            self.cmb_role.setCurrentIndex(idx)
        form.addRow(t("dlg.user_mgmt.field.role"), self.cmb_role)
        outer.addLayout(form)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton(t("common.cancel"), self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        btn_ok = QPushButton(t("dlg.user_mgmt.edit.save"), self)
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
    def __init__(self, username: str, parent=None):
        super().__init__(parent)
        self._username = username
        self.setWindowTitle(t("dlg.user_mgmt.password.title"))
        self.setMinimumWidth(340)

        outer = QVBoxLayout(self)
        intro = QLabel(
            t("dlg.user_mgmt.password.intro").format(username=username),
            self,
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_new = QLineEdit(self)
        self.edt_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_new.setPlaceholderText(t("dlg.user_mgmt.placeholder.new_password_short"))
        form.addRow(t("dlg.user_mgmt.field.new_password"), self.edt_new)

        self.edt_confirm = QLineEdit(self)
        self.edt_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t("dlg.user_mgmt.field.confirm_new_password"), self.edt_confirm)
        outer.addLayout(form)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton(t("common.cancel"), self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        btn_ok = QPushButton(t("dlg.user_mgmt.password.submit"), self)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._validate)
        row.addWidget(btn_ok)
        outer.addLayout(row)

    def _validate(self) -> None:
        policy_error = validate_password_policy(self._username, self.edt_new.text())
        if policy_error:
            self.lbl_error.setText(t(policy_error))
            self.lbl_error.setVisible(True)
            return
        if self.edt_new.text() != self.edt_confirm.text():
            self.lbl_error.setText(t("dlg.user_mgmt.password.err_mismatch"))
            self.lbl_error.setVisible(True)
            return
        self.accept()

    def password(self) -> str:
        return self.edt_new.text()


class _ApproveRequestDialog(QDialog):
    def __init__(self, username: str, parent=None):
        super().__init__(parent)
        self._username = username
        self.setWindowTitle(t("dlg.account_requests.approve_dialog.title"))
        self.setMinimumWidth(360)

        outer = QVBoxLayout(self)
        intro = QLabel(
            t("dlg.account_requests.approve_dialog.intro").format(username=username),
            self,
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        form = QFormLayout()
        self.edt_password = QLineEdit(self)
        self.edt_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_password.setPlaceholderText(t("dlg.user_mgmt.placeholder.new_password_short"))
        form.addRow(t("dlg.user_mgmt.field.initial_password"), self.edt_password)

        self.cmb_role = QComboBox(self)
        for role in ASSIGNABLE_ROLES:
            self.cmb_role.addItem(role_label(role), role)
        form.addRow(t("dlg.user_mgmt.field.role"), self.cmb_role)
        outer.addLayout(form)

        self.lbl_error = QLabel("", self)
        self.lbl_error.setStyleSheet("color:#d93025;")
        self.lbl_error.setVisible(False)
        outer.addWidget(self.lbl_error)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton(t("common.cancel"), self)
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_cancel)
        btn_ok = QPushButton(t("dlg.account_requests.approve_dialog.submit"), self)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._validate)
        row.addWidget(btn_ok)
        outer.addLayout(row)

    def _validate(self) -> None:
        policy_error = validate_password_policy(self._username, self.edt_password.text())
        if policy_error:
            self.lbl_error.setText(t(policy_error))
            self.lbl_error.setVisible(True)
            return
        self.accept()

    def password(self) -> str:
        return self.edt_password.text()

    def role(self) -> str:
        return self.cmb_role.currentData()


class AccountRequestsDialog(QDialog):
    COL_KEYS = [
        "dlg.account_requests.col_username",
        "dlg.account_requests.col_name",
        "dlg.account_requests.col_department",
        "dlg.account_requests.col_note",
        "dlg.account_requests.col_created_at",
    ]

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._rows: list[dict] = []
        self.approved_any = False
        self.setWindowTitle(t("dlg.account_requests.title"))
        self.setMinimumSize(620, 360)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.btn_approve = QPushButton(t("dlg.account_requests.approve"), self)
        self.btn_approve.clicked.connect(self._on_approve)
        bar.addWidget(self.btn_approve)
        self.btn_reject = QPushButton(t("dlg.account_requests.reject"), self)
        self.btn_reject.clicked.connect(self._on_reject)
        bar.addWidget(self.btn_reject)
        bar.addStretch(1)
        self.btn_refresh = QPushButton(t("dlg.account_requests.refresh"), self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COL_KEYS), self)
        self.table.setHorizontalHeaderLabels([t(key) for key in self.COL_KEYS])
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
        except Exception as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(
                self,
                t("dlg.account_requests.title"),
                t("dlg.account_requests.load_failed").format(error=exc),
            )
            return
        QGuiApplication.restoreOverrideCursor()
        self.table.setRowCount(len(self._rows))
        for row_index, row in enumerate(self._rows):
            cells = [
                row.get("username") or "",
                row.get("display_name") or "",
                row.get("department") or "",
                row.get("note") or "",
                (row.get("created_at") or "")[:19].replace("T", " "),
            ]
            for col_index, text in enumerate(cells):
                self.table.setItem(row_index, col_index, QTableWidgetItem(text))
        if self._rows:
            self.lbl_status.setText(
                t("dlg.account_requests.status_pending").format(count=len(self._rows))
            )
        else:
            self.lbl_status.setText(t("dlg.account_requests.status_empty"))

    def _selected(self) -> dict | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(
                self,
                t("dlg.account_requests.title"),
                t("dlg.account_requests.select_request"),
            )
            return None
        return self._rows[rows[0].row()]

    def _on_approve(self) -> None:
        row = self._selected()
        if not row:
            return
        dlg = _ApproveRequestDialog(row.get("username") or "", self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._client.admin_approve_request(row["id"], dlg.password(), dlg.role())
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.account_requests.approve_dialog.title"),
                t("dlg.account_requests.approve_failed").format(error=exc),
            )
            return
        self.approved_any = True
        QMessageBox.information(
            self,
            t("dlg.account_requests.approve_success_title"),
            t("dlg.account_requests.approve_success").format(username=row.get("username")),
        )
        self.refresh()

    def _on_reject(self) -> None:
        row = self._selected()
        if not row:
            return
        if (
            QMessageBox.question(
                self,
                t("dlg.account_requests.reject_title"),
                t("dlg.account_requests.reject_confirm").format(username=row.get("username")),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._client.admin_reject_request(row["id"])
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.account_requests.reject_title"),
                t("dlg.account_requests.reject_failed").format(error=exc),
            )
            return
        self.refresh()


class PermissionCustomizeDialog(QDialog):
    def __init__(self, user_id: str, username: str, db, parent=None, *, permission_client=None):
        super().__init__(parent)
        from costflow.services.permissions import (
            PermissionService,
            distinct_project_types,
            distinct_projects,
        )

        self.user_id = user_id
        self._username = username
        self.svc = PermissionService(db)
        self._permission_client = permission_client
        self._projects = distinct_projects(db)
        self._types = distinct_project_types(db)
        self._project_items: list[tuple[str, QListWidgetItem]] = []
        self._type_items: list[tuple[str, QListWidgetItem]] = []
        self._import_checks: dict[str, QCheckBox] = {}
        self.setWindowTitle(t("dlg.permission_customize.title").format(username=username))
        self.setMinimumSize(520, 560)
        self._build_ui()
        self._load()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        roles = self.svc.user_context(self.user_id).roles
        role_text = " / ".join(role_label(role) for role in sorted(roles))
        if not role_text:
            role_text = t("dlg.user_mgmt.role.unassigned")
        lbl_role = QLabel(
            t("dlg.permission_customize.current_role").format(roles=role_text),
            self,
        )
        lbl_role.setStyleSheet("color:#5f6368;")
        outer.addWidget(lbl_role)

        scope_box = QGroupBox(t("dlg.permission_customize.scope_group"), self)
        scope_layout = QVBoxLayout(scope_box)
        note = QLabel(t("dlg.permission_customize.scope_note"), self)
        note.setWordWrap(True)
        note.setStyleSheet("color:#5f6368;")
        scope_layout.addWidget(note)

        lists = QHBoxLayout()
        project_col = QVBoxLayout()
        project_col.addWidget(QLabel(t("dlg.permission_customize.projects"), self))
        self.lst_projects = QListWidget(self)
        for pid, name in self._projects:
            item = QListWidgetItem(name, self.lst_projects)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, pid)
            self._project_items.append((pid, item))
        project_col.addWidget(self.lst_projects)
        lists.addLayout(project_col)

        type_col = QVBoxLayout()
        type_col.addWidget(QLabel(t("dlg.permission_customize.project_types"), self))
        self.lst_types = QListWidget(self)
        for project_type in self._types:
            item = QListWidgetItem(project_type, self.lst_types)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, project_type)
            self._type_items.append((project_type, item))
        type_col.addWidget(self.lst_types)
        lists.addLayout(type_col)
        scope_layout.addLayout(lists)
        outer.addWidget(scope_box)

        import_box = QGroupBox(t("dlg.permission_customize.import_group"), self)
        import_layout = QVBoxLayout(import_box)
        for action, key in IMPORT_ACTION_LABEL_KEYS:
            chk = QCheckBox(t(key), self)
            chk.setChecked(True)
            self._import_checks[action] = chk
            import_layout.addWidget(chk)
        outer.addWidget(import_box)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        btn_cancel = QPushButton(t("common.cancel"), self)
        btn_cancel.clicked.connect(self.reject)
        button_row.addWidget(btn_cancel)
        btn_save = QPushButton(t("common.save"), self)
        btn_save.clicked.connect(self._save)
        button_row.addWidget(btn_save)
        outer.addLayout(button_row)

    def _load(self) -> None:
        if self._permission_client is not None:
            rules = [
                dict(row)
                for row in self._permission_client.admin_list_permission_rules(self.user_id)
            ]
            scope = {
                "projects": sorted(
                    str(row.get("scope_value") or "")
                    for row in rules
                    if row.get("action") == "edit_scope"
                    and row.get("effect") == "allow"
                    and row.get("scope_type") == "project"
                    and row.get("scope_value")
                ),
                "types": sorted(
                    str(row.get("scope_value") or "")
                    for row in rules
                    if row.get("action") == "edit_scope"
                    and row.get("effect") == "allow"
                    and row.get("scope_type") == "project_type"
                    and row.get("scope_value")
                ),
            }
        else:
            rules = [dict(row) for row in self.svc.list_permission_rules(self.user_id)]
            scope = self.svc.list_edit_scope(self.user_id)
        project_ids = set(scope["projects"])
        project_types = set(scope["types"])
        for pid, item in self._project_items:
            item.setCheckState(
                Qt.CheckState.Checked if pid in project_ids else Qt.CheckState.Unchecked
            )
        for project_type, item in self._type_items:
            item.setCheckState(
                Qt.CheckState.Checked if project_type in project_types else Qt.CheckState.Unchecked
            )
        rules = {
            row["action"]: row["effect"]
            for row in rules
            if row.get("scope_type") == "global"
        }
        for action, chk in self._import_checks.items():
            chk.setChecked(rules.get(action) != "deny")

    def _save(self) -> None:
        try:
            projects = [
                pid
                for pid, item in self._project_items
                if item.checkState() == Qt.CheckState.Checked
            ]
            project_types = [
                project_type
                for project_type, item in self._type_items
                if item.checkState() == Qt.CheckState.Checked
            ]
            if self._permission_client is not None:
                self._permission_client.admin_replace_permission_profile(
                    self.user_id,
                    edit_scope_project_ids=projects,
                    edit_scope_project_types=project_types,
                    import_denies=[
                        action for action, chk in self._import_checks.items() if not chk.isChecked()
                    ],
                )
            else:
                self.svc.set_edit_scope(
                    self.user_id,
                    project_ids=projects,
                    project_types=project_types,
                )
                for action, chk in self._import_checks.items():
                    if chk.isChecked():
                        self.svc.clear_permission_rule(subject_id=self.user_id, action=action)
                    else:
                        self.svc.set_permission_rule(
                            subject_id=self.user_id,
                            action=action,
                            effect="deny",
                        )
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.permission_customize.title").format(username=self._username),
                t("dlg.permission_customize.save_failed").format(error=exc),
            )
            return
        self.accept()


class UserManagementDialog(QDialog):
    COL_KEYS = [
        "dlg.user_mgmt.col_username",
        "dlg.user_mgmt.col_name",
        "dlg.user_mgmt.col_department",
        "dlg.user_mgmt.col_role",
        "dlg.user_mgmt.col_status",
        "dlg.user_mgmt.col_last_sign_in",
    ]

    def __init__(self, client, parent=None, *, gateway_client=None):
        super().__init__(parent)
        self._client = client
        self._gateway = gateway_client
        self._rows: list[dict] = []
        self.setWindowTitle(t("dlg.user_mgmt.title"))
        self.setMinimumSize(680, 420)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        bar = QHBoxLayout()
        self.btn_new = QPushButton(t("dlg.user_mgmt.new_user"), self)
        self.btn_new.clicked.connect(self._on_create)
        bar.addWidget(self.btn_new)

        self.btn_reset = QPushButton(t("dlg.user_mgmt.reset_password"), self)
        self.btn_reset.clicked.connect(self._on_reset_password)
        bar.addWidget(self.btn_reset)

        self.btn_edit = QPushButton(t("dlg.user_mgmt.edit_profile"), self)
        self.btn_edit.clicked.connect(self._on_edit_user)
        bar.addWidget(self.btn_edit)

        self.btn_active = QPushButton(t("dlg.user_mgmt.toggle_active"), self)
        self.btn_active.clicked.connect(self._on_toggle_active)
        bar.addWidget(self.btn_active)

        self.btn_perms = QPushButton(t("dlg.user_mgmt.customize_permissions"), self)
        self.btn_perms.clicked.connect(self._on_customize_permissions)
        bar.addWidget(self.btn_perms)

        self.btn_ai_quota = QPushButton(t("dlg.user_mgmt.ai_quota"), self)
        self.btn_ai_quota.clicked.connect(self._on_ai_quota)
        bar.addWidget(self.btn_ai_quota)

        self.btn_requests = QPushButton(t("dlg.user_mgmt.requests"), self)
        self.btn_requests.clicked.connect(self._on_requests)
        bar.addWidget(self.btn_requests)

        bar.addStretch(1)
        self.btn_refresh = QPushButton(t("dlg.user_mgmt.refresh"), self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COL_KEYS), self)
        self.table.setHorizontalHeaderLabels([t(key) for key in self.COL_KEYS])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.doubleClicked.connect(lambda *_: self._on_edit_user())
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        outer.addWidget(self.lbl_status)

    def refresh(self) -> None:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._rows = self._client.admin_list_users()
        except Exception as exc:
            QGuiApplication.restoreOverrideCursor()
            self.lbl_status.setText(t("dlg.user_mgmt.status_load_failed"))
            QMessageBox.warning(
                self,
                t("dlg.user_mgmt.title"),
                t("dlg.user_mgmt.load_failed").format(error=exc),
            )
            return
        QGuiApplication.restoreOverrideCursor()
        self._rows.sort(key=lambda row: (row.get("username") or "").lower())
        self.table.setRowCount(len(self._rows))
        for row_index, row in enumerate(self._rows):
            cells = [
                row.get("username") or "",
                row.get("display_name") or "",
                row.get("department") or "",
                role_label(row.get("role") or "editor"),
                t("dlg.user_mgmt.status_active")
                if row.get("active", True)
                else t("dlg.user_mgmt.status_disabled"),
                (row.get("last_sign_in_at") or "")[:19].replace("T", " "),
            ]
            for col_index, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if col_index == 4 and not row.get("active", True):
                    item.setForeground(Qt.GlobalColor.red)
                self.table.setItem(row_index, col_index, item)
        self.lbl_status.setText(t("dlg.user_mgmt.status_count").format(count=len(self._rows)))

    def _selected(self) -> dict | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(
                self,
                t("dlg.user_mgmt.title"),
                t("dlg.user_mgmt.select_account"),
            )
            return None
        return self._rows[rows[0].row()]

    def _on_create(self) -> None:
        dlg = _CreateUserDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        values = dlg.values()
        try:
            self._client.admin_create_user(
                values["username"],
                values["password"],
                display_name=values["display_name"],
                department=values["department"],
                role=values["role"],
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.user_mgmt.create.title"),
                t("dlg.user_mgmt.create_failed").format(error=exc),
            )
            return
        QMessageBox.information(
            self,
            t("dlg.user_mgmt.create.title"),
            t("dlg.user_mgmt.create_success").format(username=values["username"]),
        )
        self.refresh()

    def _on_reset_password(self) -> None:
        row = self._selected()
        if not row:
            return
        dlg = _PasswordDialog(row.get("username") or "", self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._client.admin_reset_password(row["user_id"], dlg.password())
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.user_mgmt.password.title"),
                t("dlg.user_mgmt.reset_failed").format(error=exc),
            )
            return
        QMessageBox.information(
            self,
            t("dlg.user_mgmt.password.title"),
            t("dlg.user_mgmt.reset_success"),
        )

    def _on_edit_user(self) -> None:
        row = self._selected()
        if not row:
            return
        dlg = _EditUserDialog(row, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        values = dlg.values()
        try:
            self._client.admin_update_user(
                row["user_id"],
                display_name=values["display_name"],
                department=values["department"],
                role=values["role"],
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.user_mgmt.edit_profile"),
                t("dlg.user_mgmt.edit_failed").format(error=exc),
            )
            return
        self.refresh()

    def _on_customize_permissions(self) -> None:
        row = self._selected()
        if not row:
            return
        db = getattr(self._client, "db", None)
        if db is None:
            QMessageBox.information(
                self,
                t("dlg.user_mgmt.customize_permissions"),
                t("dlg.user_mgmt.no_local_db"),
            )
            return
        dlg = PermissionCustomizeDialog(
            row["user_id"],
            row.get("username") or row["user_id"],
            db,
            self,
            permission_client=self._client,
        )
        dlg.exec()

    def _on_ai_quota(self) -> None:
        row = self._selected()
        if not row:
            return
        if self._gateway is None:
            QMessageBox.information(
                self,
                t("dlg.user_mgmt.ai_quota"),
                t("dlg.user_mgmt.no_gateway"),
            )
            return
        from costflow.views.ai_quota_dialog import AiQuotaDialog

        AiQuotaDialog(
            self._gateway,
            row["user_id"],
            row.get("display_name") or row.get("username") or row["user_id"],
            parent=self,
        ).exec()

    def _on_requests(self) -> None:
        dlg = AccountRequestsDialog(self._client, self)
        dlg.exec()
        if getattr(dlg, "approved_any", False):
            self.refresh()

    def _on_toggle_active(self) -> None:
        row = self._selected()
        if not row:
            return
        active_now = row.get("active", True)
        verb = t("dlg.user_mgmt.disable") if active_now else t("dlg.user_mgmt.enable")
        suffix = t("dlg.user_mgmt.disable_suffix") if active_now else ""
        if (
            QMessageBox.question(
                self,
                verb,
                t("dlg.user_mgmt.toggle_confirm").format(
                    verb=verb.lower(),
                    username=row.get("username"),
                    suffix=suffix,
                ),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._client.admin_set_active(row["user_id"], not active_now)
        except Exception as exc:
            QMessageBox.warning(
                self,
                verb,
                t("dlg.user_mgmt.toggle_failed").format(error=exc),
            )
            return
        self.refresh()
