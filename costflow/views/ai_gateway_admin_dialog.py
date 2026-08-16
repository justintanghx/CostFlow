"""超级管理员「AI 设置」面板 (AI额度批 M3c) —— 换供应商/模型 + 输入各家 API key(打码) + 看默认额度。

★与旧 ``ai_settings_dialog.AISettingsDialog`` 区分: 那个把 key 存**本机 keyring**(单人直连模式);
本面板走**服务器网关**(多人共用), key **只送服务器存、软件里只回打码**(owner 2026-06-16 铁律)。
经网关 super-admin 端点(``GatewayClient.admin_*``)读写; 非超管/未登录/没网关 → 友好提示, 不崩。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import safe_error_message as _ui_error_message
from costflow.services.i18n import t

# 三类任务(网关计费的云端 AI)。translate 默认走本地, 这里只配云端兜底。
_TASKS = [
    ("vision", "dlg.ai_gateway.vision", "视觉识别（读小票/发票）"),
    ("chat", "dlg.ai_gateway.chat", "AI 对话"),
    ("translate", "dlg.ai_gateway.translate", "翻译（云端兜底；单元格翻译已走本地）"),
]
# 内置常用供应商(总显示, 方便)。其它任何 OpenAI 兼容的模型可经「添加供应商」自助加(代号+接口地址+key)。
_BUILTIN_PROVIDERS = [("glm", "Zhipu GLM"), ("qwen", "Qwen"), ("deepseek", "DeepSeek")]


class AiGatewayAdminDialog(QDialog):
    """换 AI 用哪家/哪个模型 + 输入各家 key(打码)。``client`` = GatewayClient(或 None)。"""

    def __init__(self, client, *, parent: QWidget | None = None):
        super().__init__(parent)
        self._client = client
        self.setObjectName("ai_gateway_admin_dialog")
        self.setWindowTitle(t("dlg.ai_gateway.title"))
        self.resize(700, 600)
        self._provider_edits: dict[str, QLineEdit] = {}
        self._model_edits: dict[str, QLineEdit] = {}
        self._key_status: dict[str, QLabel] = {}
        self._build()
        self._load()

    # ---- 构建 ----
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t("dlg.ai_gateway.intro")))

        gb_model = QGroupBox(t("dlg.ai_gateway.model_group"), self)
        grid = QGridLayout(gb_model)
        grid.addWidget(QLabel(t("dlg.ai_gateway.task")), 0, 0)
        grid.addWidget(QLabel(t("dlg.ai_gateway.provider_order")), 0, 1)
        grid.addWidget(QLabel(t("dlg.ai_gateway.preferred_model")), 0, 2)
        for i, (task, label_key, default_label) in enumerate(_TASKS, start=1):
            grid.addWidget(QLabel(t(label_key, default_label)), i, 0)
            pe = QLineEdit(self)
            pe.setPlaceholderText(t("dlg.ai_gateway.provider_placeholder"))
            me = QLineEdit(self)
            me.setPlaceholderText(t("dlg.ai_gateway.model_placeholder"))
            self._provider_edits[task] = pe
            self._model_edits[task] = me
            grid.addWidget(pe, i, 1)
            grid.addWidget(me, i, 2)
        layout.addWidget(gb_model)

        gb_key = QGroupBox(t("dlg.ai_gateway.key_group"), self)
        kv = QVBoxLayout(gb_key)
        self._key_rows = QWidget(self)
        self._key_rows_layout = QVBoxLayout(self._key_rows)
        self._key_rows_layout.setContentsMargins(0, 0, 0, 0)
        kv.addWidget(self._key_rows)
        add_btn = QPushButton(t("dlg.ai_gateway.add_provider"), self)
        add_btn.setObjectName("add_provider")
        add_btn.clicked.connect(self._on_add_provider)
        kv.addWidget(add_btn)
        layout.addWidget(gb_key)

        self._default_label = QLabel(t("dlg.ai_quota.loading"), self)
        self._default_label.setWordWrap(True)
        layout.addWidget(self._default_label)

        row = QHBoxLayout()
        row.addStretch()
        save = QPushButton(t("dlg.ai_gateway.save_config"), self)
        save.setObjectName("save_config")
        save.clicked.connect(self._on_save_config)
        close = QPushButton(t("common.close"), self)
        close.clicked.connect(self.reject)
        row.addWidget(save)
        row.addWidget(close)
        layout.addLayout(row)

    # ---- 载入当前配置 ----
    def _load(self) -> None:
        client = self._client
        if client is None:
            self._default_label.setText(t("dlg.ai_gateway.no_client"))
            return
        try:
            cfg = client.admin_get_config() or {}
        except Exception as e:  # noqa: BLE001
            self._default_label.setText(
                self._friendly_err(
                    e,
                    message_key="dlg.ai_gateway.load_failed",
                    context="ai_gateway_admin_dialog._load.config",
                )
            )
            return
        conf = cfg.get("config") or {}
        env = cfg.get("env_defaults") or {}
        for task, _label_key, _default_label in _TASKS:
            order = conf.get(f"{task}_providers") or ",".join(env.get(f"{task}_providers") or [])
            self._provider_edits[task].setText(str(order or ""))
            first = (str(order or "").split(",")[0] or "").strip()
            model = conf.get(f"{task}_{first}_model") if first else ""
            self._model_edits[task].setText(str(model or ""))
        base_urls = {
            k[: -len("_base_url")]: v
            for k, v in conf.items()
            if k.endswith("_base_url") and str(v or "").strip()
        }
        try:
            ks = (client.admin_key_status() or {}).get("providers") or {}
            key_status_error = ""
        except Exception as e:  # noqa: BLE001
            ks = {}
            key_status_error = self._friendly_err(
                e,
                message_key="dlg.ai_gateway.key_status_unavailable",
                context="ai_gateway_admin_dialog._load.key_status",
            )
        self._refresh_key_rows(ks, base_urls, unavailable_message=key_status_error)
        try:
            d = (client.admin_list_quota() or {}).get("defaults") or {}
            tasks = "+".join(d.get("tasks") or [])
            self._default_label.setText(
                t("dlg.ai_gateway.default_quota").format(
                    daily=d.get("daily"),
                    monthly=d.get("monthly"),
                    tasks=tasks,
                )
            )
        except Exception as e:  # noqa: BLE001
            self._default_label.setText(
                self._friendly_err(
                    e,
                    message_key="dlg.ai_gateway.quota_status_unavailable",
                    context="ai_gateway_admin_dialog._load.quota",
                )
            )

    def _refresh_key_rows(
        self,
        key_status: dict,
        base_urls: dict,
        *,
        unavailable_message: str = "",
    ) -> None:
        """按「内置常用 + 已设key + 已配接口地址」动态铺供应商行(自定义供应商也显出来)。"""
        while self._key_rows_layout.count():
            item = self._key_rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._key_status = {}
        rows = list(_BUILTIN_PROVIDERS)
        seen = {p for p, _ in rows}
        for prov in sorted(set(key_status) | set(base_urls)):
            if prov not in seen:
                rows.append((prov, prov))  # 自定义供应商: 代号即名字
                seen.add(prov)
        for prov, label in rows:
            row = QWidget(self._key_rows)
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            name = QLabel(label, row)
            if prov in base_urls:
                name.setToolTip(str(base_urls[prov]))
            h.addWidget(name, 1)
            masked = key_status.get(prov)
            status_text = (
                unavailable_message
                if unavailable_message
                else (
                    t("dlg.ai_gateway.key_set").format(masked=masked)
                    if masked
                    else t("dlg.ai_gateway.key_missing")
                )
            )
            st = QLabel(status_text, row)
            self._key_status[prov] = st
            h.addWidget(st)
            btn = QPushButton(t("dlg.ai_gateway.set_replace"), row)
            btn.setObjectName(f"set_key_{prov}")
            btn.clicked.connect(lambda _c=False, p=prov, n=label: self._on_set_key(p, n))
            h.addWidget(btn)
            self._key_rows_layout.addWidget(row)

    def _on_add_provider(self) -> None:
        """加任何 OpenAI 兼容的新供应商: 填 代号 + 接口地址 + key → 存服务器。网关用通用方式调它。"""
        if self._client is None:
            return
        pid, ok = QInputDialog.getText(
            self,
            t("dlg.ai_gateway.add_provider_title"),
            t("dlg.ai_gateway.add_provider_id_prompt"),
        )
        pid = str(pid or "").strip().lower()
        if not ok or not pid:
            return
        url, ok = QInputDialog.getText(
            self,
            t("dlg.ai_gateway.add_provider_title"),
            t("dlg.ai_gateway.add_provider_url_prompt").format(provider=pid),
        )
        url = str(url or "").strip()
        if not ok or not url:
            return
        key, ok = QInputDialog.getText(
            self,
            t("dlg.ai_gateway.add_provider_title"),
            t("dlg.ai_gateway.add_provider_key_prompt").format(provider=pid),
            QLineEdit.EchoMode.Password,
        )
        key = str(key or "").strip()
        if not ok or not key:
            return
        try:
            self._client.admin_set_config(f"{pid}_base_url", url)
            self._client.admin_set_key(pid, key)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, t("dlg.ai_gateway.title"), self._friendly_err(e))
            return
        QMessageBox.information(
            self,
            t("dlg.ai_gateway.title"),
            t("dlg.ai_gateway.add_provider_saved").format(provider=pid),
        )
        self._load()

    # ---- 保存 ----
    def _on_save_config(self) -> None:
        if self._client is None:
            return
        errs: list[str] = []
        for task, _label_key, _default_label in _TASKS:
            order = self._provider_edits[task].text().strip()
            model = self._model_edits[task].text().strip()
            try:
                if order:
                    self._client.admin_set_config(f"{task}_providers", order)
                first = (order.split(",")[0] or "").strip()
                if first and model:
                    self._client.admin_set_config(f"{task}_{first}_model", model)
            except Exception as e:  # noqa: BLE001
                errs.append(self._friendly_err(e))
        if errs:
            QMessageBox.warning(
                self,
                t("dlg.ai_gateway.title"),
                t("dlg.ai_gateway.partial_save_failed").format(errors="\n".join(errs)),
            )
        else:
            QMessageBox.information(
                self,
                t("dlg.ai_gateway.title"),
                t("dlg.ai_gateway.saved"),
            )

    def _on_set_key(self, provider: str, label: str) -> None:
        if self._client is None:
            return
        key, ok = QInputDialog.getText(
            self,
            t("dlg.ai_gateway.set_key_title").format(provider=label),
            t("dlg.ai_gateway.set_key_prompt").format(provider=label),
            QLineEdit.EchoMode.Password,
        )
        if not ok or not str(key).strip():
            return
        try:
            self._client.admin_set_key(provider, str(key).strip())
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, t("dlg.ai_gateway.title"), self._friendly_err(e))
            return
        QMessageBox.information(
            self,
            t("dlg.ai_gateway.title"),
            t("dlg.ai_gateway.key_saved").format(provider=label),
        )
        self._load()

    @staticmethod
    def _friendly_err(
        e,
        *,
        message_key: str = "dlg.ai_gateway.save_failed",
        context: str = "ai_gateway_admin_dialog._friendly_err",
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
