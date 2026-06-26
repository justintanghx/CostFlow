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

from ..db import SyncQueueDAO

#: sync_queue.entity_type → 给用户看的中文位置名。
_TYPE_LABELS = {
    "cell_state": "单元格覆盖",
    "split_row": "拆分行",
    "project": "项目信息",
    "project_profile": "项目信息",
    "project_mapping": "项目识别",
    "vendor": "供应商",
    "vendor_mapping": "供应商识别",
    "cost_code_dict": "科目释义",
    "cost_code_override": "科目覆盖",
    "project_cost_override": "项目成本覆盖",
    "contract_ledger": "合同台账",
    "contract_ledger_line": "合同明细",
    "worker": "工人名单",
    "off_process_cost": "无流程成本",
    "budget_version": "预算版本",
    "budget_row": "预算行",
    "custom_cell_value": "自定义列",
    "custom_column": "自定义列定义",
    "cost_snapshot": "成本快照",
    "report_version": "成本报告",
    "ai_cost_analysis": "AI 造价分析",
    "permission_rule": "权限规则",
    "user_project_permission": "项目权限",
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


class DeadQueueDialog(QDialog):
    """列出卡死(同步失败)的改动, 可「重试全部」复活重推。"""

    COLS = ["时间", "位置", "试了几次", "失败原因"]

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self._dao = SyncQueueDAO(db)
        self._rows: list[dict] = []
        self.setWindowTitle("同步失败")
        self.setMinimumSize(860, 460)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        hint = QLabel(
            "下面是「反复推送失败、已被标记为卡死」的改动 —— 它们目前没有同步到云端，别的电脑收不到。\n"
            "请把失败原因发给管理员排查；问题解决后点「重试全部」把它们重新推送。",
            self,
        )
        hint.setStyleSheet("color:#d93025;")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        bar = QHBoxLayout()
        self.btn_retry = QPushButton("重试全部", self)
        self.btn_retry.clicked.connect(self._on_retry_all)
        bar.addWidget(self.btn_retry)
        bar.addStretch(1)
        btn_refresh = QPushButton("刷新", self)
        btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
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

    def _location(self, row: dict) -> str:
        etype = str(row.get("entity_type") or "")
        label = _TYPE_LABELS.get(etype, etype or "?")
        key = str(row.get("entity_key") or "")
        return f"{label} · {key}" if key else label

    def refresh(self) -> None:
        try:
            self._rows = self._dao.dead_items()
        except Exception as e:  # noqa: BLE001
            self._rows = []
            self.lbl_status.setText(f"读取失败: {e}")
        self.table.setRowCount(len(self._rows))
        for i, r in enumerate(self._rows):
            cells = [
                _fmt_time(r.get("updated_at")),
                self._location(r),
                str(r.get("attempts") or 0),
                str(r.get("last_error") or "(无记录)"),
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        n = len(self._rows)
        self.lbl_status.setText("没有同步失败的改动。" if not n else f"共 {n} 条改动同步失败、待重试。")
        self.btn_retry.setEnabled(n > 0)

    def _on_retry_all(self) -> None:
        if not self._rows:
            return
        if (
            QMessageBox.question(
                self,
                "重试全部",
                f"把全部 {len(self._rows)} 条卡死的改动重新加入同步队列、下次同步重推吗？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            n = self._dao.retry_dead()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "重试失败", f"无法重试：\n{e}")
            return
        QMessageBox.information(self, "已重试", f"已把 {n} 条改动复活为待同步，下次同步周期会重新推送。")
        self.refresh()


__all__ = ["DeadQueueDialog", "dead_queue_count"]
