"""Startup data-refresh dialog (item 7).

Shown once when the app launches. Lets the user choose which Lark/Ramp/
Project databases to refresh before the main window populates. A trailing
checkbox offers to also pull the latest cloud-synced cells.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Dict, List, Optional

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.i18n import t as _ui_t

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

        self.setWindowTitle(_ui_t("ui.chrome.startup_check_database_update"))
        self.setMinimumWidth(440)
        self._on_import = on_import

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(_ui_t("ui.chrome.update_these_databases_multi_select")))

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
                btn = QPushButton(_ui_t("ui.chrome.import_excel_csv"), self)
                btn.setObjectName(f"source_import_{key}")
                btn.setProperty("costflow_action_id", f"source_import.{key}")
                btn.setToolTip(
                    _ui_t("ui.chrome.fallback_when_online_acquisition_fails_choose_an_excel_csv_file_the_desktop_uploads_it_to_the_cloud_business_api_for_parsing_and_import")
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
                text = f"  {_ui_t("ui.chrome.last_updated")}{ts} ({meta.get('status') or 'unknown'})"
            else:
                text = ""
            lbl = QLabel(text, self)
            lbl.setStyleSheet("color: #5f6368; font-size: 12px;")
            self._status_labels[key] = lbl
            layout.addWidget(lbl)

        layout.addSpacing(6)

        self.chk_cloud = QCheckBox(_ui_t("ui.chrome.pull_changes_from_others_cloud"), self)
        self.chk_cloud.setEnabled(cloud_enabled)
        if not cloud_enabled:
            self.chk_cloud.setToolTip(_ui_t("ui.chrome.no_cloud_account_configured_bind_one_in_settings_to_enable_this"))
        layout.addWidget(self.chk_cloud)

        layout.addStretch(1)

        buttons = QDialogButtonBox(parent=self)
        btn_ok = buttons.addButton(_ui_t("ui.chrome.confirm_update"), QDialogButtonBox.ButtonRole.AcceptRole)
        btn_skip = buttons.addButton(_ui_t("ui.chrome.skip"), QDialogButtonBox.ButtonRole.RejectRole)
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

                lbl.setText(f"  {_ui_t("ui.chrome.last_updated")}{ts} ({_ui_t("ui.chrome.import_successful")})")
            # 已手动导入该源 → 取消其下载勾选, 避免「确认更新」又去下载覆盖。
            cb = self.checks.get(key)
            if cb is not None:
                cb.setChecked(False)

    def selected(self) -> List[str]:
        return [k for k, cb in self.checks.items() if cb.isChecked()]

    def pull_cloud(self) -> bool:
        return self.chk_cloud.isChecked()
