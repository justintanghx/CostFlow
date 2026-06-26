"""数据对账窗口 (硬化 C) —— 本机 vs 云端逐表行数体检, 对不上标红。

纯只读: 查本机行数 + 云端行数比对, 不改任何数据。建议先点同步、再对账(避免还没拉全的假红灯)。
"""

from __future__ import annotations

import time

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

from ..services.reconcile import (
    content_reconcile,
    reconcile,
    summarize,
    summarize_content,
)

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
    "split_rows": "拆分行(仅手动)",
    "cell_state": "单元格修改",
}


class _ProgressThrottle:
    """★Bug5 卡顿(owner 2026-06-26): 「一键全量补齐」在 UI 线程同步跑全量重拉+去重+push, 原 _progress
    回调**每条**进度都 ``processEvents()`` → 频繁上下文切换更卡。这里把文案更新照常做, 但 processEvents
    按 ``interval`` 节流(默认 0.3s 才泵一次)。注: 不改 sync 的拉/推/去重逻辑(那部分是 Bug5 取证后单独批)。
    """

    def __init__(self, set_text, pump, *, interval: float = 0.3, clock=None):
        self._set_text = set_text
        self._pump = pump
        self._interval = interval
        self._clock = clock or time.monotonic
        self._last = 0.0

    def __call__(self, msg: str) -> None:
        self._set_text(msg)
        now = self._clock()
        if now - self._last >= self._interval:
            self._last = now
            self._pump()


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
        conv = QPushButton("一键全量补齐", self)
        conv.setToolTip(
            "把『本机有、云端没有』的数据安全补传上云, 并把『云端有、本机没有』的拉下来。\n"
            "只补缺口, 不会用本机覆盖两边都有的行。"
        )
        conv.clicked.connect(self.converge)
        bar.addWidget(conv)
        deep = QPushButton("深度核对（比内容）", self)
        deep.setToolTip(
            "不只比行数, 还逐行比『版本号』。专抓『条数没变、但有人改了内容没上云』这种悄悄分叉。\n"
            "会精确列出是哪几行: 仅本机有 / 仅云端有 / 两边都有但内容不同。"
        )
        deep.clicked.connect(self.deep_check)
        bar.addWidget(deep)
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
                f"❌ {bad} 张表对不上（{ok} 张一致）。点「一键全量补齐」补上, 或告知管理员。"
            )
            self.lbl_status.setStyleSheet("color:#c5221f;")

    def deep_check(self) -> None:
        """深度核对(比内容): 逐表比 (主键+版本号), 抓「同数不同内容」。结果弹窗精确列出分叉的行。"""
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            results = content_reconcile(self._cloud, self._db)
        except Exception as e:  # noqa: BLE001 — 友好提示, 不崩溃
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "深度核对", f"无法核对：\n{e}")
            return
        QGuiApplication.restoreOverrideCursor()
        ok, bad = summarize_content(results)
        if bad == 0:
            QMessageBox.information(
                self, "深度核对", f"✅ 逐行内容一致（核对了 {ok} 张表）。"
            )
            return

        def _sample(keys: list) -> str:
            shown = "、".join(keys[:5])
            return shown + (f" 等 {len(keys)} 项" if len(keys) > 5 else "")

        lines = []
        for r in results:
            if r.match:
                continue
            label = _TABLE_LABELS.get(r.table, r.table)
            if r.error:
                lines.append(f"• {label}：⚠ {r.error}")
                continue
            parts = []
            if r.rev_mismatch:
                parts.append(f"内容不同 {len(r.rev_mismatch)} 行（{_sample(r.rev_mismatch)}）")
            if r.local_only:
                parts.append(f"仅本机有 {len(r.local_only)} 行（{_sample(r.local_only)}）")
            if r.remote_only:
                parts.append(f"仅云端有 {len(r.remote_only)} 行（{_sample(r.remote_only)}）")
            lines.append(f"• {label}：" + "；".join(parts))
        QMessageBox.warning(
            self,
            "深度核对",
            f"❌ {bad} 张表内容对不上（{ok} 张一致）：\n\n"
            + "\n".join(lines)
            + "\n\n点「一键全量补齐」可把缺口补齐；若是『内容不同』，请确认哪台是最新后再同步。",
        )

    def converge(self) -> None:
        """一键全量补齐: 安全双向补缺口(本机独有的推上去 / 云端独有的拉下来), 不覆盖两边都有的行。

        这是「状态对齐」的第一步: 专治存量数据(同步开通前/没接上的)导致的对账红灯。"""
        confirm = QMessageBox.question(
            self,
            "一键全量补齐",
            "将把『本机有、云端没有』的数据安全补传到云端, 并把『云端有、本机没有』的拉下来。\n"
            "只补缺口, 不会用本机覆盖两边都有的行。可能需要一会儿, 期间请勿关闭软件。\n\n现在开始？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from costflow.services.sync_engine import SyncEngine

            # 文案每次更新, processEvents 按 0.3s 节流(防全量重拉时每条进度都切上下文更卡)。
            _progress = _ProgressThrottle(
                self.lbl_status.setText, QGuiApplication.processEvents
            )
            res = SyncEngine(self._cloud, self._db).reconcile_and_converge(progress=_progress)
        except Exception as e:  # noqa: BLE001 — 补齐失败友好提示, 不崩溃
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "一键全量补齐", f"补齐出错：\n{e}")
            return
        QGuiApplication.restoreOverrideCursor()
        if res.get("status") == "offline":
            QMessageBox.information(self, "一键全量补齐", "尚未登录云端账号，无法补齐。")
            return
        up = int((res.get("push") or {}).get("pushed", 0))
        down = int((res.get("pulled_first") or {}).get("applied", 0))
        QMessageBox.information(
            self,
            "一键全量补齐",
            f"已上传 {up} 条、下载 {down} 条。下面自动重新对账确认。",
        )
        self.refresh()


__all__ = ["ReconcileDialog"]
