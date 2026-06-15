"""数据对账窗口 (硬化 C) —— 本机 vs 云端逐表行数体检, 对不上标红。

纯只读: 查本机行数 + 云端行数比对, 不改任何数据。建议先点同步、再对账(避免还没拉全的假红灯)。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QGuiApplication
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

from ..services.reconcile import reconcile, summarize

#: 表名 → 给用户看的中文名(对账窗显得懂)。
_TABLE_LABELS = {
    "cloud_project_profile": "项目信息",
    "cloud_project_cost_overrides": "项目成本覆盖",
    "cloud_project_mapping": "项目映射",
    "cloud_project_master": "项目主数据",
    "cloud_vendor_master": "供应商主数据",
    "cloud_vendor_mapping": "供应商映射",
    "cloud_cost_code_dict": "科目释义",
    "cloud_custom_cell_values": "自定义列",
    "cloud_contract_ledger": "合同台账",
    "cloud_contract_ledger_lines": "合同明细",
    "cloud_worker_master": "工人名单",
    "cloud_permission_rules": "权限规则",
    "cell_state": "单元格修改",
}


class ReconcileDialog(QDialog):
    """本机与云端逐表行数对账(对不上标红)。"""

    COLS = ["数据表", "本机", "云端", "差异", "状态"]

    def __init__(self, cloud, db, parent=None):
        super().__init__(parent)
        self._cloud = cloud
        self._db = db
        self.setWindowTitle("数据对账")
        self.setMinimumSize(560, 460)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        hint = QLabel(
            "比对你本机和云端每张表的行数。全绿=数据一致；有红=对不上。\n"
            "（建议先点一次「同步」再对账，避免还没拉全造成的假红灯。）",
            self,
        )
        hint.setStyleSheet("color:#5f6368;")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        bar = QHBoxLayout()
        bar.addStretch(1)
        btn = QPushButton("重新对账", self)
        btn.clicked.connect(self.refresh)
        bar.addWidget(btn)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        outer.addWidget(self.lbl_status)

    def refresh(self) -> None:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            results = reconcile(self._cloud, self._db)
        except Exception as e:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "数据对账", f"无法对账：\n{e}")
            return
        QGuiApplication.restoreOverrideCursor()

        self.table.setRowCount(len(results))
        for i, r in enumerate(results):
            label = _TABLE_LABELS.get(r.table, r.table)
            if r.error:
                status, cells = "⚠ " + r.error, [label, str(r.local), "—", "—", "⚠ " + r.error]
            elif r.match:
                cells = [label, str(r.local), str(r.remote), "0", "✅ 一致"]
            else:
                cells = [
                    label,
                    str(r.local),
                    str(r.remote),
                    f"{r.diff:+d}",
                    "❌ 对不上",
                ]
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if not r.match:
                    item.setForeground(QColor("#c5221f"))
                self.table.setItem(i, j, item)
        ok, bad = summarize(results)
        if bad == 0:
            self.lbl_status.setText(f"✅ 全部一致（{ok} 张表）。")
            self.lbl_status.setStyleSheet("color:#188038;")
        else:
            self.lbl_status.setText(
                f"❌ {bad} 张表对不上（{ok} 张一致）。先点「同步」再对账；仍红请告知管理员。"
            )
            self.lbl_status.setStyleSheet("color:#c5221f;")


__all__ = ["ReconcileDialog"]
