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

from PyQt6.QtCore import Qt, pyqtSignal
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
    """列出未处理的同步冲突, 可逐条 / 一键标记已处理。

    R3(重导冲突复核): 对**重导冲突**(payload 带 ``reimport_kind``)额外给两个动作 ——
    「采用源值」(清除本地手改让重导源值生效) / 「保持我的」(仅确认不写)。owner D6·最安全:
    只对重导冲突开放写回, 且只清单格覆盖、绝不碰手改拆分行。采用源值后发 ``changed_applied`` 信号让主窗刷新。
    """

    #: 「采用源值」清掉了本地覆盖、数据变了 → 主窗连此信号 recalc/刷新视图。
    changed_applied = pyqtSignal()

    COLS = ["时间", "位置", "本地值", "云端值", "说明"]

    def __init__(self, db, *, resolved_by: str = "local", parent=None):
        super().__init__(parent)
        self._db = db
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
        # R3: 重导冲突专用两键(仅对选中的重导冲突生效, 详见 _on_adopt_source / _on_keep_local)。
        self.btn_adopt = QPushButton("采用源值", self)
        self.btn_adopt.setToolTip("仅对重导冲突: 清除你在变化字段上的单格手改, 让重导的源值生效(不动手改拆分行)")
        self.btn_adopt.clicked.connect(self._on_adopt_source)
        bar.addWidget(self.btn_adopt)
        self.btn_keep = QPushButton("保持我的", self)
        self.btn_keep.setToolTip("仅对重导冲突: 保留你的手改, 仅把此冲突标记已处理(不写数据)")
        self.btn_keep.clicked.connect(self._on_keep_local)
        bar.addWidget(self.btn_keep)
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
        # R3 两键只在存在重导冲突时可点(对非重导冲突无意义)。
        has_reimport = any(self._is_reimport(c) for c in self._rows)
        self.btn_adopt.setEnabled(has_reimport)
        self.btn_keep.setEnabled(has_reimport)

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

    # ---- R3: 重导冲突复核 -------------------------------------------------
    @staticmethod
    def _is_reimport(conflict: dict) -> bool:
        payload = conflict.get("payload") or {}
        return isinstance(payload, dict) and bool(payload.get("reimport_kind"))

    def _reimport_selected(self) -> list[dict]:
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        return [
            self._rows[r]
            for r in sorted(rows)
            if 0 <= r < len(self._rows) and self._is_reimport(self._rows[r])
        ]

    def _on_adopt_source(self) -> None:
        """采用源值: 对选中的重导冲突, 清除变化字段上的本地单格手改(让源值生效), 再标记已处理。"""
        sel = self._reimport_selected()
        if not sel:
            QMessageBox.information(self, "采用源值", "请先选中要采用源值的「重导冲突」行。")
            return
        from costflow.services import reimport_conflicts

        cleared, errors = 0, 0
        for c in sel:
            payload = c.get("payload") or {}
            changed = list((payload.get("changed") or {}).keys())
            record_key = str(c.get("entity_key") or "")
            try:
                cleared += reimport_conflicts.adopt_source(self._db, record_key, changed)
                # 仅在清除成功后才标记已处理(失败则留着供重试, 不静默丢)。
                self._dao.resolve(
                    int(c["id"]), resolution="adopt_source", resolved_by=self._resolved_by
                )
            except Exception:  # noqa: BLE001 — 单条失败不连累其余, 计数上报
                errors += 1
        if cleared:
            self.changed_applied.emit()  # 数据变了 → 主窗 recalc/刷新
        self.refresh()
        msg = f"已对 {len(sel) - errors} 条重导冲突采用源值, 清除 {cleared} 处单格手改。"
        if errors:
            msg += f"\n{errors} 条处理失败, 已留在列表供重试。"
        QMessageBox.information(self, "采用源值", msg)

    def _on_keep_local(self) -> None:
        """保持我的: 对选中的重导冲突, 保留手改、仅标记已处理(不写数据)。"""
        sel = self._reimport_selected()
        if not sel:
            QMessageBox.information(self, "保持我的", "请先选中要保持本地手改的「重导冲突」行。")
            return
        for c in sel:
            self._dao.resolve(int(c["id"]), resolution="keep_local", resolved_by=self._resolved_by)
        self.refresh()


def unresolved_conflict_count(db) -> int:
    """给账户菜单角标用的轻量计数(放这里避免 main_window 直接碰 DAO)。"""
    try:
        return ConflictLogDAO(db).unresolved_count()
    except Exception:
        return 0


__all__ = ["ConflictInboxDialog", "unresolved_conflict_count"]
