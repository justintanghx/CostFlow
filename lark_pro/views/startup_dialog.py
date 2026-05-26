"""Startup data-refresh dialog (item 7).

Shown once when the app launches. Lets the user choose which Lark/Ramp/
Project databases to refresh before the main window populates. A trailing
checkbox offers to also pull the latest cloud-synced cells.
"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QVBoxLayout,
)


REFRESH_KEYS = [
    ("speed_lark",   "Speed Lark (Construction Cost Request3)"),
    ("ramp",         "Ramp"),
    ("payment_lark", "Payment Lark (Payment Request 2026)"),
    ("project",      "Project"),
]


class StartupDialog(QDialog):
    def __init__(self, parent=None, *, cloud_enabled: bool = False, source_meta: Optional[Dict] = None):
        super().__init__(parent)
        self.setWindowTitle("启动检查 — 数据库更新")
        self.setMinimumWidth(440)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("是否需要更新以下数据库？(可多选)"))

        self.checks = {}
        for key, label in REFRESH_KEYS:
            cb = QCheckBox(label, self)
            self.checks[key] = cb
            layout.addWidget(cb)
            meta = (source_meta or {}).get(key) or {}
            updated_at = meta.get("updated_at")
            if updated_at:
                ts = datetime.fromtimestamp(float(updated_at)).strftime("%Y-%m-%d %H:%M")
                lbl = QLabel(f"  上次更新：{ts} ({meta.get('status') or 'unknown'})", self)
                lbl.setStyleSheet("color: #5f6368; font-size: 12px;")
                layout.addWidget(lbl)

        layout.addSpacing(6)

        self.chk_cloud = QCheckBox("从其他用户同步修改 (云端)", self)
        self.chk_cloud.setEnabled(cloud_enabled)
        if not cloud_enabled:
            self.chk_cloud.setToolTip("未配置云端账号 — 在 设置 中绑定后启用。")
        layout.addWidget(self.chk_cloud)

        layout.addStretch(1)

        buttons = QDialogButtonBox(parent=self)
        btn_ok = buttons.addButton("确认更新", QDialogButtonBox.ButtonRole.AcceptRole)
        btn_skip = buttons.addButton("跳过", QDialogButtonBox.ButtonRole.RejectRole)
        btn_ok.clicked.connect(self.accept)
        btn_skip.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def selected(self) -> List[str]:
        return [k for k, cb in self.checks.items() if cb.isChecked()]

    def pull_cloud(self) -> bool:
        return self.chk_cloud.isChecked()
