"""同步冲突收件箱 (硬化 B4 ·「提醒被覆盖者」).

# 大白话
两个人改了同一处, 后写的赢(LWW), 先写的那一份就被盖了。过去这种「被覆盖」只在同步弹窗里
一句话带过、看不到细节。这个窗口把所有「冲突」(被覆盖 / 与云端不一致)列出来, 让用户能
一条条看清「哪处、本地值是什么、云端值是什么」, 看过了就「标记已处理」清掉。

数据来自本地 ``conflict_log`` 表(车道 A cell_state + 车道 B 镜像表的冲突都汇总到这里), 纯本地
读写、不需要联网。``resolved_by`` 是当前登录用户名(谁点的已处理)。
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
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

from ..db import ConflictLogDAO


def _fmt_time(ts) -> str:
    # bug D3: 统一北京时间口径(不随本机时区), 见 services.time_format。
    from costflow.services.time_format import beijing_str

    return beijing_str(ts) if ts not in (None, "") else ""


#: entity_type → 给用户看的中文位置名(让非程序员看懂「哪处」)。
_TYPE_LABELS = {
    "cell_state": "单元格",
    "project_profile": "项目信息",
    "project_cost_override": "项目成本覆盖",
    "project_master": "项目主数据",
    "vendor_master": "供应商主数据",
    "cost_code_dict": "科目释义",
    "contract_ledger": "合同台账",
    "contract_ledger_line": "合同明细",
    "worker_master": "工人名单",
    "custom_cell_value": "自定义列",
    "flow_transaction": "流程·重导",  # R2: 重导时源改 ∩ 你改过此流程
    "source_batch": "源流水·整批",  # #62: 本地源与云端分叉、本轮拒绝整批覆盖(防慢机旧源盖新源)
}


def _conflict_note(payload: dict) -> str:
    """冲突「说明」列文案。R2 重导冲突按事实/解释列分两种语气; 其余回退 payload.note。"""
    kind = str(payload.get("reimport_kind") or "")
    if kind == "fact":
        return "需复核 · 重导后源值已变(金额/状态)，请核对你在此流程的手改是否还成立"
    if kind == "interp":
        return "仅告知 · 重导后源值已变(成本码/项目)，你的手改已保留、未被覆盖"
    return str(payload.get("note") or "")


class ConflictInboxDialog(QDialog):
    """列出未处理的同步冲突, 可逐条 / 一键标记已处理。"""

    COLS = ["时间", "位置", "本地值", "云端值", "说明"]

    def __init__(self, db, *, resolved_by: str = "local", parent=None):
        super().__init__(parent)
        self._dao = ConflictLogDAO(db)
        self._resolved_by = resolved_by or "local"
        self._rows: list[dict] = []
        self.setWindowTitle("同步冲突")
        self.setMinimumSize(820, 440)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        hint = QLabel(
            "下面是「同一处被两个人先后修改、后写的赢」留下的记录。看过后点「标记已处理」清掉。\n"
            "（这只是提醒，数据已按最后一次修改保存；如需改回旧值，请在对应视角手动重填。）",
            self,
        )
        hint.setStyleSheet("color:#5f6368;")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        bar = QHBoxLayout()
        self.btn_resolve = QPushButton("标记已处理", self)
        self.btn_resolve.clicked.connect(self._on_resolve_selected)
        bar.addWidget(self.btn_resolve)
        self.btn_resolve_all = QPushButton("全部标记已处理", self)
        self.btn_resolve_all.clicked.connect(self._on_resolve_all)
        bar.addWidget(self.btn_resolve_all)
        bar.addStretch(1)
        btn_refresh = QPushButton("刷新", self)
        btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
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
        field = str(row.get("field_key") or "")
        parts = [label]
        if key:
            parts.append(key)
        if field and field != key:
            parts.append(field)
        return " · ".join(parts)

    def refresh(self) -> None:
        self._rows = self._dao.unresolved()
        self.table.setRowCount(len(self._rows))
        for i, c in enumerate(self._rows):
            payload = c.get("payload") or {}
            note = _conflict_note(payload) if isinstance(payload, dict) else ""
            cells = [
                _fmt_time(c.get("created_at")),
                self._location(c),
                str(c.get("local_value") or ""),
                str(c.get("remote_value") or ""),
                note,
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        n = len(self._rows)
        self.lbl_status.setText("没有未处理的同步冲突。" if not n else f"共 {n} 条未处理冲突。")
        self.btn_resolve.setEnabled(n > 0)
        self.btn_resolve_all.setEnabled(n > 0)

    def _selected_ids(self) -> list[int]:
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        return [int(self._rows[r]["id"]) for r in sorted(rows) if 0 <= r < len(self._rows)]

    def _on_resolve_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(self, "同步冲突", "请先选中要标记的冲突。")
            return
        for cid in ids:
            self._dao.resolve(cid, resolution="acknowledged", resolved_by=self._resolved_by)
        self.refresh()

    def _on_resolve_all(self) -> None:
        if not self._rows:
            return
        if (
            QMessageBox.question(
                self,
                "全部标记已处理",
                f"确定把全部 {len(self._rows)} 条冲突都标记为已处理吗？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._dao.resolve_all(resolution="acknowledged", resolved_by=self._resolved_by)
        self.refresh()


def unresolved_conflict_count(db) -> int:
    """给账户菜单角标用的轻量计数(放这里避免 main_window 直接碰 DAO)。"""
    try:
        return ConflictLogDAO(db).unresolved_count()
    except Exception:
        return 0


__all__ = ["ConflictInboxDialog", "unresolved_conflict_count"]
