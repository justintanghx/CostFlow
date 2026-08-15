"""条23 修改记录与恢复对话框 (主数据工具条「查看修改记录…」)。

只读展示 增/删/改/恢复 时间线(来自 ``db.ChangeLogDAO``)。删除且尚未恢复的行带「恢复」
按钮 → 经 ``on_restore(audit_id)`` 回调让控制器恢复(主数据翻 is_deleted / 拆分行回插)。
本对话框不直接碰 DB, 保持可测。
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import current_language, label_for_language, t
from costflow.services.i18n import label as _lbl

#: 审计重做(owner 2026-06-16): 加「视角」列(用户在哪个视角改的) + 单元格统一并账后, 列尽量可读
#: (字段显列中文名而非内部 key, 类型含「单元格」等)。「操作」保持末列(恢复按钮)。
_COLUMN_KEYS = (
    "dlg.change_log.col.time",
    "dlg.change_log.col.user",
    "dlg.change_log.col.view",
    "dlg.change_log.col.type",
    "dlg.change_log.col.object",
    "dlg.change_log.col.project",
    "dlg.change_log.col.field",
    "dlg.change_log.col.old",
    "dlg.change_log.col.new",
    "dlg.change_log.col.status",
    "dlg.change_log.col.action",
)
_ACTION_KEYS = {
    "insert": "dlg.change_log.action.insert",
    "modify": "dlg.change_log.action.modify",
    "delete": "dlg.change_log.action.delete",
    "restore": "dlg.change_log.action.restore",
    # 管理日志(权限/角色/账号)动作。
    "set": "dlg.change_log.action.set",
    "set_roles": "dlg.change_log.action.set_roles",
    "upsert": "dlg.change_log.action.set",
    "approve": "dlg.change_log.action.approve",
    "submit": "dlg.change_log.action.submit",
    "clear": "dlg.change_log.action.clear",
}
_ENTITY_KEYS = {
    "project": "dlg.change_log.entity.project",
    "project_master": "dlg.change_log.entity.project",
    "vendor": "dlg.change_log.entity.vendor",
    "vendor_master": "dlg.change_log.entity.vendor",
    "cost_code": "dlg.change_log.entity.cost_code",
    "cost_code_dict": "dlg.change_log.entity.cost_code",
    "contract": "dlg.change_log.entity.contract",
    "contract_ledger": "dlg.change_log.entity.contract",
    "contract_line": "dlg.change_log.entity.contract_line",
    "contract_ledger_line": "dlg.change_log.entity.contract_line",
    "worker": "dlg.change_log.entity.worker",
    "worker_master": "dlg.change_log.entity.worker",
    "split_row": "dlg.change_log.entity.split_row",
    "cell": "dlg.change_log.entity.cell",
    "project_profile": "dlg.change_log.entity.project_profile",
    "project_area": "dlg.change_log.entity.project_area",
    "custom_cell": "dlg.change_log.entity.custom_cell",
    "vendor_scope": "dlg.change_log.entity.vendor_scope",
    "budget": "dlg.change_log.entity.budget",
    "project_cost_override": "dlg.change_log.entity.project_cost_override",
    "project_mapping": "dlg.change_log.entity.project_mapping",
    "off_process_cost": "dlg.change_log.entity.off_process_cost",
    # 管理日志(另开一页, 仅管理员)的实体类型。
    "user_role": "dlg.change_log.entity.user_role",
    "permission_rule": "dlg.change_log.entity.permission_rule",
    "user_project_permission": "dlg.change_log.entity.user_project_permission",
    "account_request": "dlg.change_log.entity.account_request",
}
_SOURCE_WINDOW_KEYS = {
    "project_info": "view.project_info",
    "cost_summary": "view.cost_summary",
    "flow": "view.flow",
    "supplier": "view.supplier",
    "off_process_cost": "view.off_process_cost",
    "permissions": "dlg.change_log.view.permissions",
    "budget_import": "view.project_budget",
    "project_budget_import": "view.project_budget",
    "project_budget_history": "view.project_budget",
    "project_budget_sheet": "view.project_budget",
    "project_budget_tab_menu": "view.project_budget",
    "project_budget_restore": "view.project_budget",
    "项目预算工作簿": "view.project_budget",
}


def _fmt_ts(value) -> str:
    try:
        from datetime import datetime

        return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return str(value or "")


def _field_label(field_key: str) -> str:
    """字段内部 key → 列中文名(单元格改动尤其需要), 取不到时回退原 key。"""
    key = str(field_key or "")
    if not key:
        return ""
    try:
        from costflow.views.grid_columns import COLUMN_BY_KEY

        col = COLUMN_BY_KEY.get(key)
        if col is not None and getattr(col, "label", ""):
            return label_for_language(str(col.label), current_language())
    except Exception:
        pass
    return key


def _source_window_label(value: Any) -> str:
    """Translate known system view identities without translating business data."""

    clean = str(value or "")
    key = _SOURCE_WINDOW_KEYS.get(clean)
    return t(key) if key else _lbl(clean)


class ChangeLogDialog(QDialog):
    """每项目/全局「修改记录」只读表 + 删除行「恢复」按钮。

    ★Bug2 项目作用域切换(owner 2026-06-24): 接 ``on_reload(project_id) → records`` 回调后, 顶上加
    「项目↔全部」切换按钮; 入口默认作用域由 ``initial_project_id`` 给定(空=以全局开)。
    """

    def __init__(
        self,
        records: Sequence[dict],
        *,
        title: str = "",
        on_restore: Optional[Callable[[Any], None]] = None,
        on_reload: Optional[Callable[[str], Sequence[dict]]] = None,
        initial_project_id: str = "",
        initial_project_name: str = "",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setObjectName("change_log_dialog")
        self.setWindowTitle(_lbl(title) if title else t("dlg.change_log.title"))
        self.resize(960, 520)
        self._on_restore = on_restore
        self._on_reload = on_reload
        self._initial_pid = str(initial_project_id or "")
        self._initial_pname = str(initial_project_name or "")
        # 当前作用域: "" = 全局; 非空 = 项目 id。决定切换按钮文案与下次载入数据源。
        self._current_pid = self._initial_pid

        layout = QVBoxLayout(self)
        self._heading = QLabel(self._heading_text())
        layout.addWidget(self._heading)
        # ★Bug3(owner 2026-06-26): 顶部「作用域」工具栏 = 两个显式标签(原为单切换按钮)。
        #   ①查看全部修改记录(所有用户·所有项目) / ②查看本项目修改记录(只本项目)。
        #   仅 on_reload 给到时才显(否则保持旧静态行为, 兼容行右键等不带 reload 的入口)。
        self._tab_all: Optional[QPushButton] = None
        self._tab_proj: Optional[QPushButton] = None
        if self._on_reload is not None:
            bar = QHBoxLayout()
            self._tab_all = QPushButton(t("dlg.change_log.scope_all"), self)
            self._tab_all.setCheckable(True)
            self._tab_all.setToolTip(t("dlg.change_log.scope_all_tip"))
            self._tab_all.clicked.connect(lambda: self._switch_scope(""))
            bar.addWidget(self._tab_all)
            proj_label = (
                t("dlg.change_log.scope_project_named").format(project=self._initial_pname)
                if self._initial_pname
                else t("dlg.change_log.scope_project")
            )
            self._tab_proj = QPushButton(proj_label, self)
            self._tab_proj.setCheckable(True)
            self._tab_proj.clicked.connect(lambda: self._switch_scope(self._initial_pid))
            if not self._initial_pid:
                # 入口未单选某项目 → 无法按项目查看, 置灰并提示。
                self._tab_proj.setEnabled(False)
                self._tab_proj.setToolTip(t("dlg.change_log.scope_project_disabled_tip"))
            else:
                self._tab_proj.setToolTip(t("dlg.change_log.scope_project_tip"))
            bar.addWidget(self._tab_proj)
            bar.addStretch()
            layout.addLayout(bar)
            self._sync_tab_checks()
        table = QTableWidget(0, len(_COLUMN_KEYS), self)
        table.setObjectName("change_log_table")
        table.setHorizontalHeaderLabels([t(key) for key in _COLUMN_KEYS])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table = table
        self._fill(records)
        layout.addWidget(table, 1)
        self._empty_label = QLabel(t("dlg.change_log.empty")) if not records else None
        if self._empty_label is not None:
            layout.addWidget(self._empty_label)

    # ---- scope toggle helpers (Bug2) ----
    def _heading_text(self) -> str:
        if self._current_pid:
            if self._initial_pname:
                return t("dlg.change_log.heading.named").format(project=self._initial_pname)
            return t("dlg.change_log.heading.project")
        return t("dlg.change_log.heading.global")

    def _sync_tab_checks(self) -> None:
        """按当前作用域勾选对应标签(全局→「全部」, 否则→「本项目」)。"""
        if self._tab_all is not None:
            self._tab_all.setChecked(not self._current_pid)
        if self._tab_proj is not None:
            self._tab_proj.setChecked(bool(self._current_pid))

    def _switch_scope(self, next_pid: str) -> None:
        """切到指定作用域(""=全部, 非空=该项目)并重载。两标签共用。"""
        if self._on_reload is None:
            self._sync_tab_checks()
            return
        next_pid = str(next_pid or "")
        try:
            records = self._on_reload(next_pid) or []
        except Exception as e:  # noqa: BLE001
            print(f"change log reload warning: {e}")
            self._sync_tab_checks()  # 失败也把勾选还原回当前实际作用域
            return
        self._current_pid = next_pid
        # 重渲染: 表先清空再 _fill; 标题/标签勾选/空提示同步。
        self.table.setRowCount(0)
        self._fill(records)
        if self._empty_label is not None:
            self._empty_label.setVisible(not records)
        elif not records:
            # 入口时有数据现在没数据 → 后置补一个空标签。
            self._empty_label = QLabel(t("dlg.change_log.empty"), self)
            self.layout().addWidget(self._empty_label)
        self._heading.setText(self._heading_text())
        self._sync_tab_checks()

    @staticmethod
    def _object_label(rec: dict) -> str:
        payload = rec.get("payload") or {}
        return str(payload.get("label") or rec.get("entity_key") or "")

    def _fill(self, records: Sequence[dict]) -> None:
        for rec in records:
            i = self.table.rowCount()
            self.table.insertRow(i)
            action = str(rec.get("action") or "")
            restorable = action == "delete" and not rec.get("restored_at")
            status = (
                t("dlg.change_log.status.recoverable")
                if restorable
                else (t("dlg.change_log.status.restored") if rec.get("restored_at") else "")
            )
            project = str(
                rec.get("project_name")
                or (
                    rec.get("project_id")
                    if rec.get("project_id")
                    else t("dlg.change_log.global_master")
                )
            )
            entity = str(rec.get("entity_type") or "")
            action_label = t(_ACTION_KEYS[action]) if action in _ACTION_KEYS else action
            entity_label = t(_ENTITY_KEYS[entity]) if entity in _ENTITY_KEYS else entity
            type_cell = f"{action_label}·{entity_label}"
            values = (
                _fmt_ts(rec.get("created_at")),
                str(rec.get("created_by") or t("dlg.change_log.unknown_user")),
                _source_window_label(rec.get("source_window")),
                type_cell,
                self._object_label(rec),
                project,
                _field_label(rec.get("field_key")),
                str(rec.get("old_value") or ""),
                str(rec.get("new_value") or ""),
                _lbl(status),
            )
            for col, val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, col, item)
            if restorable and self._on_restore is not None:
                btn = QPushButton(t("dlg.change_log.restore"), self)
                aid = rec.get("id")
                btn.clicked.connect(lambda _checked=False, a=aid: self._handle_restore(a))
                self.table.setCellWidget(i, len(_COLUMN_KEYS) - 1, btn)

    def _handle_restore(self, audit_id: Any) -> None:
        if self._on_restore is not None:
            self._on_restore(audit_id)
        self.accept()  # 关闭, 由控制器刷新; 需要再看可重新打开(已恢复行不再带按钮)
