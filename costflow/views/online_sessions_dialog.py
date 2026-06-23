"""Admin 在线用户 / 设备 window (Phase 3 在线用户).

Lists recent app sessions (who is logged in, on which machine, app version, when),
with an online flag and an optional 强制下线. Data comes from the server-side admin
helper (``CloudClient.admin_list_sessions`` / ``admin_force_offline``).
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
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


def _fmt_time(ts: str) -> str:
    # bug D3(owner 2026-06-23): 服务器会话时间是 UTC, 旧实现只截串不换算 → 显示成「美国时间」。
    # 统一按北京时间(UTC+8)显示(全软件同一口径, 见 services.time_format)。
    from costflow.services.time_format import beijing_str

    return beijing_str(ts)


class OnlineSessionsDialog(QDialog):
    """Admin view of who is online and on which device."""

    COLS = ["状态", "用户名", "设备", "版本", "登录时间", "最近活跃"]

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self._client = client
        self._rows: list[dict] = []
        self.setWindowTitle("在线用户")
        self.setMinimumSize(720, 400)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.btn_kick = QPushButton("强制下线", self)
        self.btn_kick.clicked.connect(self._on_force_offline)
        bar.addWidget(self.btn_kick)
        bar.addStretch(1)
        btn_refresh = QPushButton("刷新", self)
        btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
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
            self._rows = self._client.admin_list_sessions()
        except Exception as e:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "在线用户", f"无法加载会话列表：\n{e}")
            return
        QGuiApplication.restoreOverrideCursor()
        # Online first, then most-recently-seen.
        self._rows.sort(
            key=lambda r: (0 if r.get("online") else 1, r.get("last_seen_at") or ""),
        )
        self.table.setRowCount(len(self._rows))
        online_count = 0
        for i, s in enumerate(self._rows):
            online = bool(s.get("online"))
            online_count += 1 if online else 0
            cells = [
                "🟢 在线" if online else "⚪ 离线",
                s.get("username") or "",
                s.get("device_name") or "",
                s.get("app_version") or "",
                _fmt_time(s.get("login_at") or ""),
                _fmt_time(s.get("last_seen_at") or ""),
            ]
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if j == 0 and online:
                    item.setForeground(Qt.GlobalColor.darkGreen)
                self.table.setItem(i, j, item)
        self.lbl_status.setText(
            f"在线 {online_count} / 最近 {len(self._rows)} 个会话。"
        )

    def _selected(self) -> Optional[dict]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "在线用户", "请先选中一个会话。")
            return None
        return self._rows[rows[0].row()]

    def _on_force_offline(self) -> None:
        s = self._selected()
        if not s:
            return
        who = f"{s.get('username') or ''}@{s.get('device_name') or ''}"
        if QMessageBox.question(
            self, "强制下线",
            f"确定让「{who}」下线吗？\n（对方软件仍开着，下次心跳会重新上线；"
            f"这只是从列表移除当前记录。）",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self._client.admin_force_offline(s["session_id"])
        except Exception as e:
            QMessageBox.warning(self, "强制下线", f"操作失败：\n{e}")
            return
        self.refresh()
