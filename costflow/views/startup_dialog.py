"""Startup data-refresh dialog (item 7).

Shown once when the app launches. Lets the user choose which Lark/Ramp/
Project databases to refresh before the main window populates. A trailing
checkbox offers to also pull the latest cloud-synced cells.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


REFRESH_KEYS = [
    ("speed_lark",   "Speed Lark (Construction Cost Request)"),
    ("ramp",         "Ramp"),
    ("payment_lark", "Payment Lark (Payment Request 2026)"),
    # 条 14: 「Project」数据源选项已按 owner 要求从更新弹窗移除(项目改由「项目信息」视角维护)。
]

# 支持"本地 Excel/CSV 导入"作为在线下载失败时的替代入口的源(owner 2026-06-07)。
IMPORTABLE_SOURCES = {"speed_lark", "ramp", "payment_lark"}


class StartupDialog(QDialog):
    def __init__(
        self,
        parent=None,
        *,
        cloud_enabled: bool = False,
        source_meta: Optional[Dict] = None,
        on_import: Optional[Callable[[str], bool]] = None,
    ):
        super().__init__(parent)
        from costflow.services.i18n import label as _lbl  # 条28

        self.setWindowTitle(_lbl("启动检查 — 数据库更新"))
        self.setMinimumWidth(440)
        self._on_import = on_import

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(_lbl("是否需要更新以下数据库？(可多选)")))

        self.checks = {}
        self._status_labels: Dict[str, QLabel] = {}
        for key, label in REFRESH_KEYS:
            cb = QCheckBox(label, self)
            self.checks[key] = cb
            # owner 2026-06-07: 下载失败时的替代入口 —— 每个源后面加「导入 Excel/CSV」按钮。
            if on_import is not None and key in IMPORTABLE_SOURCES:
                row = QHBoxLayout()
                row.addWidget(cb)
                row.addStretch(1)
                btn = QPushButton(_lbl("导入 Excel/CSV…"), self)
                btn.setObjectName(f"source_import_{key}")
                btn.setProperty("costflow_action_id", f"source_import.{key}")
                btn.setToolTip(
                    _lbl(
                        "在线下载失败时的替代方案：选择本地 Excel/CSV 文件，走与下载相同的处理流程直接导入该数据源"
                    )
                )
                btn.clicked.connect(lambda _checked=False, k=key: self._handle_import(k))
                row.addWidget(btn)
                layout.addLayout(row)
            else:
                layout.addWidget(cb)
            meta = (source_meta or {}).get(key) or {}
            updated_at = meta.get("updated_at")
            if updated_at:
                ts = datetime.fromtimestamp(float(updated_at)).strftime("%Y-%m-%d %H:%M")
                text = f"  {_lbl('上次更新：')}{ts} ({meta.get('status') or 'unknown'})"
            else:
                text = ""
            lbl = QLabel(text, self)
            lbl.setStyleSheet("color: #5f6368; font-size: 12px;")
            self._status_labels[key] = lbl
            layout.addWidget(lbl)

        layout.addSpacing(6)

        self.chk_cloud = QCheckBox(_lbl("从其他用户同步修改 (云端)"), self)
        self.chk_cloud.setEnabled(cloud_enabled)
        if not cloud_enabled:
            self.chk_cloud.setToolTip(_lbl("未配置云端账号 — 在 设置 中绑定后启用。"))
        layout.addWidget(self.chk_cloud)

        layout.addStretch(1)

        buttons = QDialogButtonBox(parent=self)
        btn_ok = buttons.addButton(_lbl("确认更新"), QDialogButtonBox.ButtonRole.AcceptRole)
        btn_skip = buttons.addButton(_lbl("跳过"), QDialogButtonBox.ButtonRole.RejectRole)
        btn_ok.clicked.connect(self.accept)
        btn_skip.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def _handle_import(self, key: str) -> None:
        """点击某源的「导入 Excel/CSV」按钮 → 交给控制器选文件并导入; 成功则更新该源状态行。"""
        if self._on_import is None:
            return
        try:
            ok = bool(self._on_import(key))
        except Exception:
            ok = False
        if ok:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M")
            lbl = self._status_labels.get(key)
            if lbl is not None:
                from costflow.services.i18n import label as _lbl

                lbl.setText(f"  {_lbl('上次更新：')}{ts} ({_lbl('导入成功')})")
            # 已手动导入该源 → 取消其下载勾选, 避免「确认更新」又去下载覆盖。
            cb = self.checks.get(key)
            if cb is not None:
                cb.setChecked(False)

    def selected(self) -> List[str]:
        return [k for k, cb in self.checks.items() if cb.isChecked()]

    def pull_cloud(self) -> bool:
        return self.chk_cloud.isChecked()
