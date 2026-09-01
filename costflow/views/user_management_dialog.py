"""Admin user-management dialogs and windows."""

from __future__ import annotations

import time

from PyQt6.QtCore import QRegularExpression, Qt
from PyQt6.QtGui import QGuiApplication, QRegularExpressionValidator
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

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)

from ..services.cloud import validate_password_policy
from ..services.i18n import t

_DETACHED_PERMISSION_WORKERS: set[object] = set()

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
    ("import_contract_ledger", "dlg.permission_customize.import_contract_ledger"),
    ("import_worker_roster", "dlg.permission_customize.import_worker_roster"),
    ("import_budget", "dlg.permission_customize.import_budget"),
]


def role_label(code: str) -> str:
    key = ROLE_LABEL_KEYS.get(code or "")
    if key:
        return t(key)
    return code or t("dlg.user_mgmt.role.default")


def _permission_session_identity(permission_client) -> tuple[object, ...]:
    """Return the non-secret identity that owns one permission request."""

    def read(name: str, default=None):
        value = getattr(permission_client, name, default)
        return value() if callable(value) else value

    return (
        id(permission_client),
        str(read("current_user_id", "") or ""),
        str(read("session_id", "") or ""),
        bool(read("is_session_ready", False)),
    )


def _release_detached_permission_worker(worker) -> None:
    _DETACHED_PERMISSION_WORKERS.discard(worker)
    try:
        worker.deleteLater()
    except RuntimeError:
        pass


def _detach_permission_worker(worker) -> None:
    """Keep a cancelled network worker alive until its overridden run exits."""

    for signal_name in ("loaded", "completed", "failed", "invalidated", "finished"):
        try:
            getattr(worker, signal_name).disconnect()
        except (AttributeError, TypeError, RuntimeError):
            pass
    try:
        worker.cancel()
        worker.setParent(None)
        _DETACHED_PERMISSION_WORKERS.add(worker)
        worker.finished.connect(
            lambda worker=worker: _release_detached_permission_worker(worker)
        )
        stopped = not worker.isRunning()
    except RuntimeError:
        _DETACHED_PERMISSION_WORKERS.discard(worker)
        return
    if stopped:
        _release_detached_permission_worker(worker)


def drain_detached_permission_workers(*, wait_ms: int = 3000) -> bool:
    """Cancel and bounded-wait permission workers detached by closed dialogs."""

    workers = tuple(_DETACHED_PERMISSION_WORKERS)
    for worker in workers:
        try:
            worker.cancel()
        except RuntimeError:
            _release_detached_permission_worker(worker)
    deadline = time.monotonic() + max(0, int(wait_ms)) / 1000.0
    for worker in workers:
        try:
            if worker.isRunning():
                remaining_ms = max(
                    0,
                    int((deadline - time.monotonic()) * 1000),
                )
                worker.wait(remaining_ms)
            if not worker.isRunning():
                _release_detached_permission_worker(worker)
        except RuntimeError:
            _release_detached_permission_worker(worker)
    return not _DETACHED_PERMISSION_WORKERS


def _cloud_permission_reference(db, cloud_client) -> tuple[list[tuple[str, str]], list[str]]:
    """Load permission editor choices from validated online business read models."""
    from costflow.services.business_api_read_models import (
        load_master_indexes_for_desktop,
        load_project_info_view_for_desktop,
    )

    masters = load_master_indexes_for_desktop(db, cloud_client)
    project_info = load_project_info_view_for_desktop(db, cloud_client)
    if masters.source != "api_live" or project_info.source != "api_live":
        raise RuntimeError(
            "Business API permission reference is not live; local or stale project "
            "data is not used"
        )
    projects = sorted(
        (
            str(project.project_id or "").strip(),
            str(project.name or project.project_id or "").strip(),
        )
        for project in masters.projects.all
        if str(project.project_id or "").strip()
    )
    project_types = sorted(
        {
            str(row.values.get("project_type") or "").strip()
            for row in (project_info.view.rows if project_info.view is not None else ())
            if str(row.values.get("project_type") or "").strip()
        }
    )
    return projects, project_types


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

        self.edt_totp = QLineEdit(self)
        self.edt_totp.setMaxLength(6)
        self.edt_totp.setValidator(
            QRegularExpressionValidator(
                QRegularExpression(r"[0-9]{0,6}"),
                self.edt_totp,
            )
        )
        self.edt_totp.setPlaceholderText(t("dlg.user_mgmt.placeholder.mfa_code"))
        form.addRow(t("dlg.user_mgmt.field.mfa_code"), self.edt_totp)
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
        totp_code = self.totp_code()
        if len(totp_code) != 6 or not totp_code.isascii() or not totp_code.isdigit():
            self.lbl_error.setText(t("dlg.user_mgmt.password.err_mfa_required"))
            self.lbl_error.setVisible(True)
            return
        self.accept()

    def password(self) -> str:
        return self.edt_new.text()

    def totp_code(self) -> str:
        return self.edt_totp.text()

    def clear_secrets(self) -> None:
        self.edt_new.clear()
        self.edt_confirm.clear()
        self.edt_totp.clear()

    def reject(self) -> None:
        self.clear_secrets()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.clear_secrets()
        super().closeEvent(event)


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
                _ui_error_message('dlg.account_requests.load_failed', exc, context='user_management_dialog.refresh'),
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
                _ui_error_message('dlg.account_requests.approve_failed', exc, context='user_management_dialog._on_approve'),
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
                _ui_error_message('dlg.account_requests.reject_failed', exc, context='user_management_dialog._on_reject'),
            )
            return
        self.refresh()


class PermissionCustomizeDialog(QDialog):
    def __init__(
        self,
        user_id: str,
        username: str,
        db,
        parent=None,
        *,
        permission_client=None,
        role: str = "",
    ):
        super().__init__(parent)

        self.user_id = user_id
        self._username = username
        self._db = db
        self._permission_client = permission_client
        self._load_worker = None
        self._save_worker = None
        self._pending_cloud_accept = False
        self._cloud_loaded = False
        self._cloud_load_request_identity = None
        self._loaded_session_identity = None
        from costflow.workers.business_api_read_worker import ReadGenerationGuard

        self._permission_worker_guard = ReadGenerationGuard()
        self.svc = None
        if permission_client is None:
            from costflow.services.permissions import (
                PermissionService,
                distinct_project_types,
                distinct_projects,
            )

            self.svc = PermissionService(db)
            self._projects = distinct_projects(db)
            self._types = distinct_project_types(db)
            self._roles = tuple(sorted(self.svc.user_context(self.user_id).roles))
        else:
            from costflow.services.permission_contract import canonical_role

            self._projects = []
            self._types = []
            clean_role = canonical_role(role)
            self._roles = (clean_role,) if clean_role else ()
        self._project_items: list[tuple[str, QListWidgetItem]] = []
        self._type_items: list[tuple[str, QListWidgetItem]] = []
        self._import_checks: dict[str, QCheckBox] = {}
        self.setWindowTitle(t("dlg.permission_customize.title").format(username=username))
        self.setMinimumSize(520, 560)
        self._build_ui()
        if self._permission_client is None:
            self._load()
        else:
            self._start_cloud_load()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        role_text = " / ".join(role_label(role) for role in self._roles)
        if not role_text:
            role_text = t("dlg.user_mgmt.role.unassigned")
        lbl_role = QLabel(
            t("dlg.permission_customize.current_role").format(roles=role_text),
            self,
        )
        lbl_role.setStyleSheet("color:#5f6368;")
        outer.addWidget(lbl_role)

        self._scope_box = QGroupBox(t("dlg.permission_customize.scope_group"), self)
        scope_layout = QVBoxLayout(self._scope_box)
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
        outer.addWidget(self._scope_box)

        self._import_box = QGroupBox(t("dlg.permission_customize.import_group"), self)
        import_layout = QVBoxLayout(self._import_box)
        for action, key in IMPORT_ACTION_LABEL_KEYS:
            chk = QCheckBox(t(key), self)
            chk.setChecked(True)
            self._import_checks[action] = chk
            import_layout.addWidget(chk)
        outer.addWidget(self._import_box)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setObjectName("permissionCustomizeStatus")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        self.lbl_status.setVisible(self._permission_client is not None)
        outer.addWidget(self.lbl_status)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.btn_cancel = QPushButton(t("common.cancel"), self)
        self.btn_cancel.clicked.connect(self.reject)
        button_row.addWidget(self.btn_cancel)
        self.btn_save = QPushButton(t("common.save"), self)
        self.btn_save.clicked.connect(self._save)
        button_row.addWidget(self.btn_save)
        outer.addLayout(button_row)

    def _set_cloud_controls_enabled(self, enabled: bool) -> None:
        self._scope_box.setEnabled(enabled)
        self._import_box.setEnabled(enabled)
        self.btn_save.setEnabled(enabled)

    def _set_cloud_status(self, text: str, *, error: bool = False) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet("color:#b3261e;" if error else "color:#5f6368;")
        self.lbl_status.setVisible(True)

    def _replace_reference_items(
        self,
        projects: list[tuple[str, str]],
        project_types: list[str],
    ) -> None:
        self.lst_projects.clear()
        self.lst_types.clear()
        self._project_items.clear()
        self._type_items.clear()
        for project_id, project_name in projects:
            item = QListWidgetItem(project_name, self.lst_projects)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, project_id)
            self._project_items.append((project_id, item))
        for project_type in project_types:
            item = QListWidgetItem(project_type, self.lst_types)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, project_type)
            self._type_items.append((project_type, item))

    def _apply_profile_state(self, rules: list[dict], scope: dict[str, list[str]]) -> None:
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

    @staticmethod
    def _scope_from_cloud_rules(rules: list[dict]) -> dict[str, list[str]]:
        return {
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

    def _load(self) -> None:
        rules = [dict(row) for row in self.svc.list_permission_rules(self.user_id)]
        self._apply_profile_state(rules, self.svc.list_edit_scope(self.user_id))

    def _start_cloud_load(self) -> None:
        from costflow.workers.permission_profile_worker import (
            PermissionProfileLoadWorker,
        )

        self._set_cloud_controls_enabled(False)
        self._set_cloud_status(t("dlg.permission_customize.loading"))
        generation = self._permission_worker_guard.begin()
        client = self._permission_client
        db = self._db
        user_id = self.user_id
        expected_identity = _permission_session_identity(client)
        self._cloud_load_request_identity = expected_identity
        worker = PermissionProfileLoadWorker(
            generation=generation,
            guard=self._permission_worker_guard,
            expected_session_identity=expected_identity,
            current_session_identity=lambda client=client: _permission_session_identity(client),
            load_reference=lambda db=db, client=client: _cloud_permission_reference(db, client),
            load_rules=lambda client=client, user_id=user_id: list(
                client.admin_list_permission_rules(user_id)
            ),
            parent=self,
        )
        self._load_worker = worker
        worker.loaded.connect(
            lambda worker_generation, result, worker=worker: self._cloud_load_ready(
                worker,
                worker_generation,
                result,
            )
        )
        worker.failed.connect(
            lambda worker_generation, error, worker=worker: self._cloud_load_failed(
                worker,
                worker_generation,
                error,
            )
        )
        worker.invalidated.connect(
            lambda worker_generation, worker=worker: self._cloud_worker_invalidated(
                "load",
                worker,
                worker_generation,
            )
        )
        worker.finished.connect(
            lambda worker=worker: self._permission_worker_finished("load", worker)
        )
        worker.start()

    def _cloud_load_ready(self, worker, generation: int, result: object) -> None:
        if worker is not self._load_worker or not self._permission_worker_guard.is_current(
            generation
        ):
            return
        try:
            payload = dict(result)
            projects = [
                (str(project_id), str(project_name))
                for project_id, project_name in payload["projects"]
            ]
            project_types = [str(value) for value in payload["project_types"]]
            rules = [dict(row) for row in payload["rules"]]
        except (KeyError, TypeError, ValueError) as exc:
            self._cloud_load_failed(worker, generation, exc)
            return
        self._replace_reference_items(projects, project_types)
        self._apply_profile_state(rules, self._scope_from_cloud_rules(rules))
        self._loaded_session_identity = self._cloud_load_request_identity
        self._cloud_loaded = True
        self._set_cloud_controls_enabled(True)
        self._set_cloud_status(t("dlg.permission_customize.ready"))

    def _cloud_load_failed(self, worker, generation: int, error: object) -> None:
        if worker is not self._load_worker or not self._permission_worker_guard.is_current(
            generation
        ):
            return
        self._cloud_loaded = False
        self._loaded_session_identity = None
        self._set_cloud_controls_enabled(False)
        self._set_cloud_status(
            _ui_error_message(
                "dlg.permission_customize.load_failed",
                error,
                context="user_management_dialog._cloud_load_failed",
            ),
            error=True,
        )

    def _cloud_worker_invalidated(self, kind: str, worker, generation: int) -> None:
        current = self._load_worker if kind == "load" else self._save_worker
        if worker is not current or not self._permission_worker_guard.is_current(generation):
            return
        self._cloud_loaded = False
        self._loaded_session_identity = None
        self._set_cloud_controls_enabled(False)
        key = (
            "dlg.permission_customize.load_failed"
            if kind == "load"
            else "dlg.permission_customize.save_failed"
        )
        self._set_cloud_status(
            t(key).format(error=t("dlg.permission_customize.session_changed")),
            error=True,
        )

    def _save(self) -> None:
        if self._permission_client is not None:
            if not self._cloud_loaded or self._save_worker is not None:
                return
            if tuple(_permission_session_identity(self._permission_client)) != tuple(
                self._loaded_session_identity or ()
            ):
                self._cloud_loaded = False
                self._loaded_session_identity = None
                self._set_cloud_controls_enabled(False)
                self._set_cloud_status(
                    t("dlg.permission_customize.session_changed"),
                    error=True,
                )
                return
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
            import_denies = [
                action for action, chk in self._import_checks.items() if not chk.isChecked()
            ]
            self._start_cloud_save(projects, project_types, import_denies)
            return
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
                _ui_error_message('dlg.permission_customize.save_failed', exc, context='user_management_dialog._save'),
            )
            return
        self.accept()

    def _start_cloud_save(
        self,
        projects: list[str],
        project_types: list[str],
        import_denies: list[str],
    ) -> None:
        from costflow.workers.permission_profile_worker import (
            PermissionProfileSaveWorker,
        )

        self._set_cloud_controls_enabled(False)
        self._set_cloud_status(t("dlg.permission_customize.saving"))
        generation = self._permission_worker_guard.begin()
        client = self._permission_client
        user_id = self.user_id
        expected_identity = tuple(self._loaded_session_identity or ())
        worker = PermissionProfileSaveWorker(
            generation=generation,
            guard=self._permission_worker_guard,
            expected_session_identity=expected_identity,
            current_session_identity=lambda client=client: _permission_session_identity(client),
            save=lambda client=client, user_id=user_id: client.admin_replace_permission_profile(
                user_id,
                edit_scope_project_ids=list(projects),
                edit_scope_project_types=list(project_types),
                import_denies=list(import_denies),
            ),
            parent=self,
        )
        self._save_worker = worker
        worker.completed.connect(
            lambda worker_generation, result, worker=worker: self._cloud_save_completed(
                worker,
                worker_generation,
                result,
            )
        )
        worker.failed.connect(
            lambda worker_generation, error, worker=worker: self._cloud_save_failed(
                worker,
                worker_generation,
                error,
            )
        )
        worker.invalidated.connect(
            lambda worker_generation, worker=worker: self._cloud_worker_invalidated(
                "save",
                worker,
                worker_generation,
            )
        )
        worker.finished.connect(
            lambda worker=worker: self._permission_worker_finished("save", worker)
        )
        worker.start()

    def _cloud_save_completed(self, worker, generation: int, _result: object) -> None:
        if worker is not self._save_worker or not self._permission_worker_guard.is_current(
            generation
        ):
            return
        self._pending_cloud_accept = True
        self._set_cloud_status(t("dlg.permission_customize.saved"))

    def _cloud_save_failed(self, worker, generation: int, error: object) -> None:
        if worker is not self._save_worker or not self._permission_worker_guard.is_current(
            generation
        ):
            return
        message = _ui_error_message(
            "dlg.permission_customize.save_failed",
            error,
            context="user_management_dialog._cloud_save_failed",
        )
        self._set_cloud_status(message, error=True)
        self._set_cloud_controls_enabled(True)
        QMessageBox.warning(
            self,
            t("dlg.permission_customize.title").format(username=self._username),
            message,
        )

    def _permission_worker_finished(self, kind: str, worker) -> None:
        attr = "_load_worker" if kind == "load" else "_save_worker"
        if worker is not getattr(self, attr):
            return
        setattr(self, attr, None)
        worker.deleteLater()
        if kind == "save" and self._pending_cloud_accept:
            self._pending_cloud_accept = False
            self.accept()

    def _cancel_permission_workers(self) -> None:
        self._permission_worker_guard.begin()
        for attr in ("_load_worker", "_save_worker"):
            worker = getattr(self, attr, None)
            setattr(self, attr, None)
            if worker is not None:
                _detach_permission_worker(worker)

    def reject(self) -> None:
        self._cancel_permission_workers()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel_permission_workers()
        super().closeEvent(event)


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
        from costflow.workers.business_api_read_worker import ReadGenerationGuard

        self._client = client
        self._gateway = gateway_client
        self._rows: list[dict] = []
        self._reset_worker_guard = ReadGenerationGuard()
        self._reset_worker = None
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
                _ui_error_message('dlg.user_mgmt.load_failed', exc, context='user_management_dialog.refresh'),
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
                _ui_error_message('dlg.user_mgmt.create_failed', exc, context='user_management_dialog._on_create'),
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
        if not row or self._reset_worker is not None:
            return
        dlg = _PasswordDialog(row.get("username") or "", self)
        new_password = ""
        totp_code = ""
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            new_password = dlg.password()
            totp_code = dlg.totp_code()
            self._start_admin_password_reset(row, new_password, totp_code)
        finally:
            dlg.clear_secrets()
            dlg.deleteLater()
            new_password = ""
            totp_code = ""

    def _set_admin_password_reset_running(self, running: bool) -> None:
        enabled = not bool(running)
        for button in (
            self.btn_new,
            self.btn_reset,
            self.btn_edit,
            self.btn_active,
            self.btn_perms,
            self.btn_ai_quota,
            self.btn_requests,
            self.btn_refresh,
        ):
            button.setEnabled(enabled)
        self.table.setEnabled(enabled)
        if running:
            self.lbl_status.setText(t("dlg.user_mgmt.password.resetting"))

    def _start_admin_password_reset(
        self,
        row: dict,
        new_password: str,
        totp_code: str,
    ) -> None:
        from costflow.workers.permission_profile_worker import (
            AdminPasswordResetWorker,
        )

        self._set_admin_password_reset_running(True)
        generation = self._reset_worker_guard.begin()
        client = self._client
        expected_identity = _permission_session_identity(client)
        worker = AdminPasswordResetWorker(
            generation=generation,
            guard=self._reset_worker_guard,
            expected_session_identity=expected_identity,
            current_session_identity=lambda client=client: _permission_session_identity(client),
            client=client,
            user_id=str(row.get("user_id") or ""),
            new_password=new_password,
            totp_code=totp_code,
            missing_factor_message=t("dlg.user_mgmt.password.err_mfa_not_configured"),
            missing_token_message=t("dlg.user_mgmt.password.err_mfa_token_missing"),
            parent=self,
        )
        self._reset_worker = worker
        worker.completed.connect(
            lambda worker_generation, result, worker=worker: self._admin_password_reset_completed(
                worker,
                worker_generation,
                result,
            )
        )
        worker.failed.connect(
            lambda worker_generation, error, worker=worker: self._admin_password_reset_failed(
                worker,
                worker_generation,
                error,
            )
        )
        worker.invalidated.connect(
            lambda worker_generation, worker=worker: self._admin_password_reset_invalidated(
                worker,
                worker_generation,
            )
        )
        worker.finished.connect(
            lambda worker=worker: self._admin_password_reset_finished(worker)
        )
        worker.start()

    def _admin_password_reset_completed(
        self,
        worker,
        generation: int,
        _result: object,
    ) -> None:
        if worker is not self._reset_worker or not self._reset_worker_guard.is_current(
            generation
        ):
            return
        self.lbl_status.setText(t("dlg.user_mgmt.reset_success"))
        QMessageBox.information(
            self,
            t("dlg.user_mgmt.password.title"),
            t("dlg.user_mgmt.reset_success"),
        )

    def _admin_password_reset_failed(self, worker, generation: int, error: object) -> None:
        if worker is not self._reset_worker or not self._reset_worker_guard.is_current(
            generation
        ):
            return
        message = _ui_error_message(
            "dlg.user_mgmt.reset_failed",
            error,
            context="user_management_dialog._admin_password_reset_failed",
        )
        self.lbl_status.setText(message)
        QMessageBox.warning(self, t("dlg.user_mgmt.password.title"), message)

    def _admin_password_reset_invalidated(self, worker, generation: int) -> None:
        if worker is not self._reset_worker or not self._reset_worker_guard.is_current(
            generation
        ):
            return
        message = t("dlg.user_mgmt.password.err_session_changed")
        self.lbl_status.setText(message)
        QMessageBox.warning(self, t("dlg.user_mgmt.password.title"), message)

    def _admin_password_reset_finished(self, worker) -> None:
        worker.clear_secrets()
        if worker is not self._reset_worker:
            return
        self._reset_worker = None
        worker.deleteLater()
        self._set_admin_password_reset_running(False)

    def _cancel_admin_password_reset(self) -> None:
        self._reset_worker_guard.begin()
        worker = self._reset_worker
        self._reset_worker = None
        if worker is None:
            return
        worker.clear_secrets()
        _detach_permission_worker(worker)

    def reject(self) -> None:
        self._cancel_admin_password_reset()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel_admin_password_reset()
        super().closeEvent(event)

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
                _ui_error_message('dlg.user_mgmt.edit_failed', exc, context='user_management_dialog._on_edit_user'),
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
        dlg = None
        try:
            dlg = PermissionCustomizeDialog(
                row["user_id"],
                row.get("username") or row["user_id"],
                db,
                self,
                permission_client=self._client,
                role=str(row.get("role") or ""),
            )
            dlg.exec()
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.user_mgmt.customize_permissions"),
                _ui_error_message('dlg.user_mgmt.load_failed', exc, context='user_management_dialog._on_customize_permissions'),
            )
            return
        finally:
            if dlg is not None:
                dlg.deleteLater()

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
                _ui_error_message('dlg.user_mgmt.toggle_failed', exc, context='user_management_dialog._on_toggle_active'),
            )
            return
        self.refresh()
