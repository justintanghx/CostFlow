"""同步失败(死队列)面板 —— S4(owner 2026-06-26 审计 H1)。

# 大白话
有些改动反复推送失败(服务器临时拒/网络/某约束), 试满次数后被标成「卡死(dead)」。**过去它就这么
永久躺着, 再也不重试, 别的机器永远收不到, 而你自己完全不知道**(全软件没有任何地方显示它)。
这个窗口把所有卡死的改动列出来 —— 哪处、失败真因、试了几次、什么时候 —— 并提供「重试全部」
一键把它们复活重推。数据来自本地 sync_queue 表 status='dead' 行, 纯本地读写。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)

from ..db import SyncQueueDAO
from ..services.i18n import t

_TYPE_LABELS = {
    "cell_state": ("单元格覆盖", "dlg.dead_queue.entity.cell_state"),
    "split_row": ("拆分行", "dlg.dead_queue.entity.split_row"),
    "project": ("项目信息", "dlg.dead_queue.entity.project"),
    "project_profile": ("项目信息", "dlg.dead_queue.entity.project_profile"),
    "project_mapping": ("项目识别", "dlg.dead_queue.entity.project_mapping"),
    "vendor": ("供应商", "dlg.dead_queue.entity.vendor"),
    "vendor_mapping": ("供应商识别", "dlg.dead_queue.entity.vendor_mapping"),
    "cost_code_dict": ("科目释义", "dlg.dead_queue.entity.cost_code_dict"),
    "cost_code_override": ("科目覆盖", "dlg.dead_queue.entity.cost_code_override"),
    "project_cost_override": ("项目成本覆盖", "dlg.dead_queue.entity.project_cost_override"),
    "contract_ledger": ("合同台账", "dlg.dead_queue.entity.contract_ledger"),
    "contract_ledger_line": ("合同明细", "dlg.dead_queue.entity.contract_ledger_line"),
    "worker": ("工人名单", "dlg.dead_queue.entity.worker"),
    "off_process_cost": ("无流程成本", "dlg.dead_queue.entity.off_process_cost"),
    "budget_version": ("预算版本", "dlg.dead_queue.entity.budget_version"),
    "budget_row": ("预算行", "dlg.dead_queue.entity.budget_row"),
    "custom_cell_value": ("自定义列", "dlg.dead_queue.entity.custom_cell_value"),
    "custom_column": ("自定义列定义", "dlg.dead_queue.entity.custom_column"),
    "cost_snapshot": ("成本快照", "dlg.dead_queue.entity.cost_snapshot"),
    "report_version": ("成本报告", "dlg.dead_queue.entity.report_version"),
    "ai_cost_analysis": ("AI 造价分析", "dlg.dead_queue.entity.ai_cost_analysis"),
    "permission_rule": ("权限规则", "dlg.dead_queue.entity.permission_rule"),
    "user_project_permission": (
        "项目权限",
        "dlg.dead_queue.entity.user_project_permission",
    ),
}


def _fmt_time(ts) -> str:
    from costflow.services.time_format import beijing_str

    return beijing_str(ts) if ts not in (None, "") else ""


def dead_queue_count(db) -> int:
    """给账户菜单角标用的轻量计数(放这里避免 main_window 直接碰 DAO)。"""
    try:
        return SyncQueueDAO(db).dead_count()
    except Exception:
        return 0


def _type_label(key: object) -> str:
    text = str(key or "")
    mapped = _TYPE_LABELS.get(text)
    if mapped:
        default, trans_key = mapped
        return t(trans_key, default)
    return text


class DeadQueueDialog(QDialog):
    """列出卡死(同步失败)的改动, 可「重试全部」复活重推。"""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self._dao = SyncQueueDAO(db)
        self._rows: list[dict] = []
        self.setMinimumSize(860, 460)
        self._build_ui()
        self._apply_texts()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        self._hint = QLabel(self)
        self._hint.setStyleSheet("color:#d93025;")
        self._hint.setWordWrap(True)
        outer.addWidget(self._hint)

        bar = QHBoxLayout()
        self.btn_retry = QPushButton(self)
        self.btn_retry.clicked.connect(self._on_retry_all)
        bar.addWidget(self.btn_retry)
        bar.addStretch(1)
        self.btn_refresh = QPushButton(self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, 4, self)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        outer.addWidget(self.lbl_status)

    def _apply_texts(self) -> None:
        self.setWindowTitle(t("dlg.dead_queue.title"))
        self._hint.setText(t("dlg.dead_queue.intro"))
        self.btn_retry.setText(t("dlg.dead_queue.retry_all"))
        self.btn_refresh.setText(t("dlg.dead_queue.refresh"))
        self.table.setHorizontalHeaderLabels(
            [
                t("dlg.dead_queue.col.time"),
                t("dlg.dead_queue.col.location"),
                t("dlg.dead_queue.col.attempts"),
                t("dlg.dead_queue.col.error"),
            ]
        )

    def _location(self, row: dict) -> str:
        etype = str(row.get("entity_type") or "")
        label_text = _type_label(etype) or "?"
        key = str(row.get("entity_key") or "")
        return t("dlg.dead_queue.location").format(label=label_text, key=key) if key else label_text

    def refresh(self) -> None:
        self._apply_texts()
        try:
            self._rows = self._dao.dead_items()
        except Exception as e:  # noqa: BLE001
            self._rows = []
            self.lbl_status.setText(_ui_error_message('dlg.dead_queue.read_failed', e, context='dead_queue_dialog.refresh'))
        self.table.setRowCount(len(self._rows))
        for i, r in enumerate(self._rows):
            cells = [
                _fmt_time(r.get("updated_at")),
                self._location(r),
                str(r.get("attempts") or 0),
                str(r.get("last_error") or t("dlg.dead_queue.no_error")),
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        n = len(self._rows)
        self.lbl_status.setText(
            t("dlg.dead_queue.status.none")
            if not n
            else t("dlg.dead_queue.status.count").format(n=n)
        )
        self.btn_retry.setEnabled(n > 0)

    def _on_retry_all(self) -> None:
        if not self._rows:
            return
        if (
            QMessageBox.question(
                self,
                t("dlg.dead_queue.retry_all"),
                t("dlg.dead_queue.retry_confirm").format(n=len(self._rows)),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            n = self._dao.retry_dead()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(
                self,
                t("dlg.dead_queue.retry_failed_title"),
                _ui_error_message('dlg.dead_queue.retry_failed', e, context='dead_queue_dialog._on_retry_all'),
            )
            return
        QMessageBox.information(
            self,
            t("dlg.dead_queue.retry_done_title"),
            t("dlg.dead_queue.retry_done").format(n=n),
        )
        self.refresh()


__all__ = ["DeadQueueDialog", "dead_queue_count"]
