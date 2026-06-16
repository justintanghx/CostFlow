"""每用户「AI 额度」对话框 (AI额度批 M3b) —— 超管给某人设 云端 AI 的 日/月 调用上限 + 看用量。

owner 2026-06-16: 限制每人用云端 AI(视觉+对话)的次数, 防 token 花费失控; 单元格翻译走本地不计。
经网关 super-admin 端点(``GatewayClient.admin_get_quota / admin_set_quota``); 上限语义:
勾「用全员默认」= 跟随全员默认(NULL); 否则填数(0 = 不限 / >0 = 每周期上限)。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


class AiQuotaDialog(QDialog):
    """给单个用户设 AI 日/月 调用上限。``client`` = GatewayClient。"""

    def __init__(self, client, user_id: str, display_name: str = "", *, parent=None):
        super().__init__(parent)
        self._client = client
        self._user_id = str(user_id or "")
        self.setObjectName("ai_quota_dialog")
        self.setWindowTitle(f"AI 额度 — {display_name or self._user_id}")
        self.resize(440, 300)
        self._build()
        self._load()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "限制这个用户用云端 AI（视觉识别 + AI 对话）的次数，防止 token 花费失控。\n"
                "单元格翻译走本地模型，不计。"
            )
        )
        self._usage_label = QLabel("（加载中…）", self)
        layout.addWidget(self._usage_label)

        form = QFormLayout()
        self._daily_default = QCheckBox("用全员默认", self)
        self._daily_spin = QSpinBox(self)
        self._daily_spin.setRange(0, 1000000)
        self._daily_spin.setSuffix(" 次/天")
        self._daily_default.toggled.connect(lambda c: self._daily_spin.setEnabled(not c))
        form.addRow("每天上限：", self._row(self._daily_default, self._daily_spin))

        self._monthly_default = QCheckBox("用全员默认", self)
        self._monthly_spin = QSpinBox(self)
        self._monthly_spin.setRange(0, 100000000)
        self._monthly_spin.setSuffix(" 次/月")
        self._monthly_default.toggled.connect(lambda c: self._monthly_spin.setEnabled(not c))
        form.addRow("每月上限：", self._row(self._monthly_default, self._monthly_spin))
        layout.addLayout(form)

        self._hint = QLabel("", self)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("color:#5f6368;")
        layout.addWidget(self._hint)

        row = QHBoxLayout()
        row.addStretch()
        save = QPushButton("保存", self)
        save.setObjectName("save_quota")
        save.clicked.connect(self._on_save)
        close = QPushButton("关闭", self)
        close.clicked.connect(self.reject)
        row.addWidget(save)
        row.addWidget(close)
        layout.addLayout(row)

    def _row(self, chk: QCheckBox, spin: QSpinBox) -> QWidget:
        w = QWidget(self)
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(chk)
        h.addWidget(spin)
        h.addStretch()
        return w

    def _load(self) -> None:
        if self._client is None:
            self._usage_label.setText("未连接 AI 网关。")
            return
        try:
            q = self._client.admin_get_quota(self._user_id) or {}
        except Exception as e:  # noqa: BLE001
            self._usage_label.setText(self._friendly_err(e))
            return
        self._usage_label.setText(
            f"今日已用 {q.get('daily_used', 0)} 次 / 本月已用 {q.get('monthly_used', 0)} 次"
        )
        dd = q.get("default_daily")
        md = q.get("default_monthly")
        self._hint.setText(
            f"全员默认：每天 {dd} 次 / 每月 {md} 次。0 = 不限。勾「用全员默认」即跟随默认。"
        )
        self._apply_limit(self._daily_default, self._daily_spin, q.get("daily_limit"))
        self._apply_limit(self._monthly_default, self._monthly_spin, q.get("monthly_limit"))

    @staticmethod
    def _apply_limit(chk: QCheckBox, spin: QSpinBox, val) -> None:
        if val is None:
            chk.setChecked(True)
            spin.setEnabled(False)
            spin.setValue(0)
        else:
            chk.setChecked(False)
            spin.setEnabled(True)
            spin.setValue(int(val))

    def _on_save(self) -> None:
        if self._client is None:
            return
        daily = None if self._daily_default.isChecked() else int(self._daily_spin.value())
        monthly = None if self._monthly_default.isChecked() else int(self._monthly_spin.value())
        try:
            self._client.admin_set_quota(self._user_id, daily, monthly)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "AI 额度", self._friendly_err(e))
            return
        QMessageBox.information(self, "AI 额度", "已保存。")
        self.accept()

    @staticmethod
    def _friendly_err(e) -> str:
        from costflow.services.cloud_ai import (
            GatewayAuthError,
            GatewayForbidden,
            GatewayUnavailable,
        )

        if isinstance(e, GatewayForbidden):
            return "需要超级管理员权限。"
        if isinstance(e, GatewayAuthError):
            return "登录已失效，请重新登录。"
        if isinstance(e, GatewayUnavailable):
            return "连不上 AI 网关（请检查网关地址/网络）。"
        return f"操作失败：{e}"
