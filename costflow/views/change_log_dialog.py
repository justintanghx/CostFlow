"""条23 修改记录与恢复对话框 (主数据工具条「查看修改记录…」)。

只读展示 增/删/改/恢复 时间线(来自 ``db.ChangeLogDAO``)。删除且尚未恢复的行带「恢复」
按钮 → 经 ``on_restore(audit_id)`` 回调让控制器恢复(主数据翻 is_deleted / 拆分行回插)。
本对话框不直接碰 DB, 保持可测。
"""

from __future__ import annotations

from typing import Callable, Optional, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import label as _lbl  # 条28: 渲染期按当前语言翻译硬编码中文

#: 审计重做(owner 2026-06-16): 加「视角」列(用户在哪个视角改的) + 单元格统一并账后, 列尽量可读
#: (字段显列中文名而非内部 key, 类型含「单元格」等)。「操作」保持末列(恢复按钮)。
_COLUMNS = ("时间", "用户", "视角", "类型", "对象", "项目", "字段", "原值", "新值", "状态", "操作")
_ACTION_ZH = {
    "insert": "新增",
    "modify": "修改",
    "delete": "删除",
    "restore": "恢复",
    # 管理日志(权限/角色/账号)动作。
    "set": "设置",
    "set_roles": "设角色",
    "upsert": "设置",
    "approve": "批准",
    "submit": "提交",
    "clear": "清除",
}
_ENTITY_ZH = {
    "project": "项目",
    "vendor": "供应商",
    "cost_code": "科目释义",
    "contract": "合同",
    "contract_line": "合同明细",
    "worker": "工人",
    "split_row": "流程拆分行",
    "cell": "单元格",
    "project_profile": "项目信息",
    "project_area": "项目面积",
    "custom_cell": "自定义单元格",
    "vendor_scope": "供应商范围",
    "budget": "预算",
    # 管理日志(另开一页, 仅管理员)的实体类型。
    "user_role": "用户角色",
    "permission_rule": "权限规则",
    "user_project_permission": "项目权限",
    "account_request": "账号申请",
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
            return str(col.label)
    except Exception:
        pass
    return key


class ChangeLogDialog(QDialog):
    """每项目/全局「修改记录」只读表 + 删除行「恢复」按钮。"""

    def __init__(
        self,
        records: Sequence[dict],
        *,
        title: str = "修改记录",
        on_restore: Optional[Callable[[int], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setObjectName("change_log_dialog")
        self.setWindowTitle(_lbl(title))
        self.resize(960, 520)
        self._on_restore = on_restore

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(_lbl(title + "（删除的行可点「恢复」找回）")))
        table = QTableWidget(0, len(_COLUMNS), self)
        table.setObjectName("change_log_table")
        table.setHorizontalHeaderLabels([_lbl(c) for c in _COLUMNS])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table = table
        self._fill(records)
        layout.addWidget(table, 1)
        if not records:
            layout.addWidget(QLabel(_lbl("（暂无修改记录）")))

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
            status = "可恢复" if restorable else ("已恢复" if rec.get("restored_at") else "")
            project = str(
                rec.get("project_name")
                or (rec.get("project_id") if rec.get("project_id") else "全局主数据")
            )
            entity = str(rec.get("entity_type") or "")
            type_cell = (
                f"{_lbl(_ACTION_ZH.get(action, action))}·{_lbl(_ENTITY_ZH.get(entity, entity))}"
            )
            values = (
                _fmt_ts(rec.get("created_at")),
                _lbl(str(rec.get("created_by") or "未知用户")),
                _lbl(str(rec.get("source_window") or "")),
                type_cell,
                self._object_label(rec),
                _lbl(project),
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
                btn = QPushButton(_lbl("恢复"), self)
                aid = int(rec.get("id") or 0)
                btn.clicked.connect(lambda _checked=False, a=aid: self._handle_restore(a))
                self.table.setCellWidget(i, len(_COLUMNS) - 1, btn)

    def _handle_restore(self, audit_id: int) -> None:
        if self._on_restore is not None:
            self._on_restore(audit_id)
        self.accept()  # 关闭, 由控制器刷新; 需要再看可重新打开(已恢复行不再带按钮)
