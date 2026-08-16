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

from costflow.services.error_guard import safe_error_message as _ui_error_message
from costflow.services.i18n import t


class AiQuotaDialog(QDialog):
    """给单个用户设 AI 日/月 调用上限。``client`` = GatewayClient。"""

    def __init__(self, client, user_id: str, display_name: str = "", *, parent=None):
        super().__init__(parent)
        self._client = client
        self._user_id = str(user_id or "")
        self.setObjectName("ai_quota_dialog")
        self.setWindowTitle(
            t("dlg.ai_quota.title").format(user=display_name or self._user_id)
        )
        self.resize(440, 300)
        self._build()
        self._load()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t("dlg.ai_quota.intro")))
        self._usage_label = QLabel(t("dlg.ai_quota.loading"), self)
        layout.addWidget(self._usage_label)

        form = QFormLayout()
        self._daily_default = QCheckBox(t("dlg.ai_quota.use_default"), self)
        self._daily_spin = QSpinBox(self)
        self._daily_spin.setRange(0, 1000000)
        self._daily_spin.setSuffix(t("dlg.ai_quota.day_suffix"))
        self._daily_default.toggled.connect(lambda c: self._daily_spin.setEnabled(not c))
        form.addRow(t("dlg.ai_quota.daily_limit"), self._row(self._daily_default, self._daily_spin))

        self._monthly_default = QCheckBox(t("dlg.ai_quota.use_default"), self)
        self._monthly_spin = QSpinBox(self)
        self._monthly_spin.setRange(0, 100000000)
        self._monthly_spin.setSuffix(t("dlg.ai_quota.month_suffix"))
        self._monthly_default.toggled.connect(lambda c: self._monthly_spin.setEnabled(not c))
        form.addRow(
            t("dlg.ai_quota.monthly_limit"),
            self._row(self._monthly_default, self._monthly_spin),
        )
        layout.addLayout(form)

        self._hint = QLabel("", self)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("color:#5f6368;")
        layout.addWidget(self._hint)

        row = QHBoxLayout()
        row.addStretch()
        save = QPushButton(t("common.save"), self)
        save.setObjectName("save_quota")
        save.clicked.connect(self._on_save)
        close = QPushButton(t("common.close"), self)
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
            self._usage_label.setText(t("dlg.ai_quota.no_client"))
            return
        try:
            q = self._client.admin_get_quota(self._user_id) or {}
        except Exception as e:  # noqa: BLE001
            self._usage_label.setText(
                self._friendly_err(
                    e,
                    message_key="dlg.ai_quota.load_failed",
                    context="ai_quota_dialog._load",
                )
            )
            return
        self._usage_label.setText(
            t("dlg.ai_quota.usage").format(
                daily=q.get("daily_used", 0),
                monthly=q.get("monthly_used", 0),
            )
        )
        dd = q.get("default_daily")
        md = q.get("default_monthly")
        self._hint.setText(
            t("dlg.ai_quota.default_hint").format(daily=dd, monthly=md)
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
            QMessageBox.warning(self, t("dlg.ai_quota.title_plain"), self._friendly_err(e))
            return
        QMessageBox.information(self, t("dlg.ai_quota.title_plain"), t("dlg.ai_quota.saved"))
        self.accept()

    @staticmethod
    def _friendly_err(
        e,
        *,
        message_key: str = "dlg.ai_quota.save_failed",
        context: str = "ai_quota_dialog._friendly_err",
    ) -> str:
        from costflow.services.cloud_ai import (
            GatewayAuthError,
            GatewayForbidden,
            GatewayUnavailable,
        )

        if isinstance(e, GatewayForbidden):
            return t("dlg.ai_quota.err_forbidden")
        if isinstance(e, GatewayAuthError):
            return t("dlg.ai_quota.err_auth")
        if isinstance(e, GatewayUnavailable):
            return t("dlg.ai_quota.err_unavailable")
        return _ui_error_message(
            message_key,
            e,
            context=context,
        )
