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

# 三类任务(网关计费的云端 AI)。translate 默认走本地, 这里只配云端兜底。
_TASKS = [
    ("vision", "视觉识别（读小票/发票）"),
    ("chat", "AI 对话"),
    ("translate", "翻译（云端兜底；单元格翻译已走本地）"),
]
# 软件里可设 key 的供应商(单段密钥; 腾讯翻译双段密钥仍在服务器 env)。
_KEY_PROVIDERS = [("glm", "智谱 GLM"), ("qwen", "通义千问 Qwen"), ("deepseek", "DeepSeek")]


class AiGatewayAdminDialog(QDialog):
    """换 AI 用哪家/哪个模型 + 输入各家 key(打码)。``client`` = GatewayClient(或 None)。"""

    def __init__(self, client, *, parent: QWidget | None = None):
        super().__init__(parent)
        self._client = client
        self.setObjectName("ai_gateway_admin_dialog")
        self.setWindowTitle("AI 设置（超级管理员）")
        self.resize(700, 600)
        self._provider_edits: dict[str, QLineEdit] = {}
        self._model_edits: dict[str, QLineEdit] = {}
        self._key_status: dict[str, QLabel] = {}
        self._build()
        self._load()

    # ---- 构建 ----
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "在这里换 AI 用哪家 / 哪个模型，输入各家 API Key。\n"
                "🔑 Key 只会加密送到服务器保存，软件里只显示打码（****后4位），绝不外泄。"
            )
        )

        gb_model = QGroupBox("AI 模型配置（每类任务用哪家 / 哪个模型）", self)
        grid = QGridLayout(gb_model)
        grid.addWidget(QLabel("任务"), 0, 0)
        grid.addWidget(QLabel("供应商顺序（逗号分隔，前面的先试）"), 0, 1)
        grid.addWidget(QLabel("首选模型名（留空=用默认）"), 0, 2)
        for i, (task, label) in enumerate(_TASKS, start=1):
            grid.addWidget(QLabel(label), i, 0)
            pe = QLineEdit(self)
            pe.setPlaceholderText("如 glm,qwen")
            me = QLineEdit(self)
            me.setPlaceholderText("如 glm-4v-flash")
            self._provider_edits[task] = pe
            self._model_edits[task] = me
            grid.addWidget(pe, i, 1)
            grid.addWidget(me, i, 2)
        layout.addWidget(gb_model)

        gb_key = QGroupBox("供应商 API Key（只存服务器，显示打码）", self)
        kgrid = QGridLayout(gb_key)
        for i, (prov, label) in enumerate(_KEY_PROVIDERS):
            kgrid.addWidget(QLabel(label), i, 0)
            st = QLabel("（加载中…）", self)
            self._key_status[prov] = st
            kgrid.addWidget(st, i, 1)
            btn = QPushButton("设置 / 更换", self)
            btn.setObjectName(f"set_key_{prov}")
            btn.clicked.connect(lambda _checked=False, p=prov, n=label: self._on_set_key(p, n))
            kgrid.addWidget(btn, i, 2)
        layout.addWidget(gb_key)

        self._default_label = QLabel("（加载中…）", self)
        self._default_label.setWordWrap(True)
        layout.addWidget(self._default_label)

        row = QHBoxLayout()
        row.addStretch()
        save = QPushButton("保存模型配置", self)
        save.setObjectName("save_config")
        save.clicked.connect(self._on_save_config)
        close = QPushButton("关闭", self)
        close.clicked.connect(self.reject)
        row.addWidget(save)
        row.addWidget(close)
        layout.addLayout(row)

    # ---- 载入当前配置 ----
    def _load(self) -> None:
        client = self._client
        if client is None:
            self._default_label.setText("未连接 AI 网关（请先在设置里配置网关地址并登录）。")
            return
        try:
            cfg = client.admin_get_config() or {}
        except Exception as e:  # noqa: BLE001
            self._default_label.setText(self._friendly_err(e))
            return
        conf = cfg.get("config") or {}
        env = cfg.get("env_defaults") or {}
        for task, _ in _TASKS:
            order = conf.get(f"{task}_providers") or ",".join(env.get(f"{task}_providers") or [])
            self._provider_edits[task].setText(str(order or ""))
            first = (str(order or "").split(",")[0] or "").strip()
            model = conf.get(f"{task}_{first}_model") if first else ""
            self._model_edits[task].setText(str(model or ""))
        try:
            ks = (client.admin_key_status() or {}).get("providers") or {}
        except Exception:  # noqa: BLE001
            ks = {}
        for prov, lbl in self._key_status.items():
            masked = ks.get(prov)
            lbl.setText(f"已设置 {masked}" if masked else "未设置")
        try:
            d = (client.admin_list_quota() or {}).get("defaults") or {}
            tasks = "+".join(d.get("tasks") or [])
            self._default_label.setText(
                f"全员默认额度：每人每天 {d.get('daily')} 次 / 每月 {d.get('monthly')} 次"
                f"（计入 {tasks}）。要单独给某人调额度 → 在「用户管理」里设。"
            )
        except Exception:  # noqa: BLE001
            self._default_label.setText("")

    # ---- 保存 ----
    def _on_save_config(self) -> None:
        if self._client is None:
            return
        errs: list[str] = []
        for task, _ in _TASKS:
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
            QMessageBox.warning(self, "AI 设置", "部分保存失败：\n" + "\n".join(errs))
        else:
            QMessageBox.information(self, "AI 设置", "模型配置已保存，网关立即生效（无需重启）。")

    def _on_set_key(self, provider: str, label: str) -> None:
        if self._client is None:
            return
        key, ok = QInputDialog.getText(
            self,
            f"设置 {label} 的 API Key",
            f"粘贴 {label} 的 API Key（只会送到服务器保存，软件里显示打码）：",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not str(key).strip():
            return
        try:
            self._client.admin_set_key(provider, str(key).strip())
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "AI 设置", self._friendly_err(e))
            return
        QMessageBox.information(self, "AI 设置", f"{label} 的 Key 已保存（仅服务器）。")
        self._load()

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
