"""AI provider configuration dialog (Phase 18).

Lets the user pick a provider (OpenAI / Anthropic / Google / DeepSeek), enter
an API key, and choose a model. Keys are stored in the OS keyring via
``costflow.services.ai.store_api_key`` so they never appear in SQLite or the
on-disk settings file.

This is a stub — the "测试连接" button currently just verifies that the
provider can be instantiated; it does not make a network round-trip. The
"分析当前筛选项目" toolbar action shows an "AI 功能开发中" message until the
review-pane work in a later batch.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QGroupBox, QLabel, QLineEdit, QMessageBox, QPushButton, QSizePolicy, QSpinBox,
    QVBoxLayout, QWidget,
)


# Per-provider default model lists (user can still type any value).
PROVIDER_MODELS: Dict[str, List[str]] = {
    "openai":    ["gpt-4o-mini", "gpt-4o", "gpt-4.1", "gpt-4.1-mini", "o3-mini"],
    "anthropic": ["claude-sonnet-4-5", "claude-opus-4", "claude-3-5-haiku"],
    "google":    ["gemini-1.5-flash", "gemini-1.5-pro", "gemini-2.0-flash"],
    "deepseek":  ["deepseek-v4-flash", "deepseek-chat", "deepseek-coder"],
    "openai_compatible": ["gpt-4o-mini", "qwen-plus", "glm-4", "moonshot-v1-8k"],
}


class AISettingsDialog(QDialog):
    def __init__(self, parent=None, settings_dao=None):
        super().__init__(parent)
        self._settings = settings_dao
        self._task_checks: Dict[str, QCheckBox] = {}
        self._restoring = False
        self.setWindowTitle("AI 设置")
        self.setMinimumWidth(560)
        self._build_ui()
        self._restore_current()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        intro = QLabel(
            "选择一个 AI 服务商并填入 API Key，键值保存在本机的密钥环（keyring）中。\n"
            "可按需选择 AI 分析事项，批量数据建议使用 Batch 模式以降低费用。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        outer.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 8, 0, 0)

        self.cmb_provider = QComboBox(self)
        self.cmb_provider.addItem("OpenAI", "openai")
        self.cmb_provider.addItem("Anthropic", "anthropic")
        self.cmb_provider.addItem("Google (Gemini)", "google")
        self.cmb_provider.addItem("DeepSeek", "deepseek")
        self.cmb_provider.addItem("OpenAI-compatible", "openai_compatible")
        self.cmb_provider.currentIndexChanged.connect(self._reload_models)
        form.addRow("AI 服务商:", self.cmb_provider)

        self.edt_api_key = QLineEdit(self)
        self.edt_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_api_key.setPlaceholderText("sk-... 或对应供应商的 Key")
        api_row = QHBoxLayout()
        api_row.setContentsMargins(0, 0, 0, 0)
        api_row.addWidget(self.edt_api_key, 1)
        self.chk_show_key = QCheckBox("显示", self)
        self.chk_show_key.toggled.connect(
            lambda s: self.edt_api_key.setEchoMode(
                QLineEdit.EchoMode.Normal if s else QLineEdit.EchoMode.Password
            )
        )
        api_row.addWidget(self.chk_show_key)
        api_wrap = QWidget(self)
        api_wrap.setLayout(api_row)
        form.addRow("API Key:", api_wrap)

        self.cmb_model = QComboBox(self)
        self.cmb_model.setEditable(True)
        form.addRow("模型:", self.cmb_model)

        self.edt_base_url = QLineEdit(self)
        self.edt_base_url.setPlaceholderText("OpenAI-compatible 或特殊供应商使用，例如 https://api.example.com/v1")
        form.addRow("Base URL:", self.edt_base_url)

        self.cmb_preset = QComboBox(self)
        try:
            from costflow.services.ai import AI_PRESETS
            for key, meta in AI_PRESETS.items():
                self.cmb_preset.addItem(str(meta.get("label") or key), key)
        except Exception:
            self.cmb_preset.addItem("快速检查", "quick_check")
            self.cmb_preset.addItem("自定义", "custom")
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_changed)
        form.addRow("分析预设:", self.cmb_preset)

        self.chk_review_only = QCheckBox(
            "AI 建议仅显示在审阅面板，不直接写入表格", self
        )
        self.chk_review_only.setChecked(True)
        self.chk_review_only.setEnabled(False)  # always-on for now
        form.addRow("", self.chk_review_only)

        outer.addLayout(form)

        task_box = QGroupBox("按需选择分析事项", self)
        task_layout = QVBoxLayout(task_box)
        try:
            from costflow.services.ai import AI_TASKS
            for key, label in AI_TASKS.items():
                chk = QCheckBox(label, self)
                chk.toggled.connect(self._on_task_changed)
                self._task_checks[key] = chk
                task_layout.addWidget(chk)
        except Exception:
            for key, label in {
                "cost_code_check": "Cost Code 判断",
                "split_amount_check": "拆分金额判断",
                "edit_suggestions": "可一键应用的修改建议",
            }.items():
                chk = QCheckBox(label, self)
                chk.toggled.connect(self._on_task_changed)
                self._task_checks[key] = chk
                task_layout.addWidget(chk)
        self.chk_include_attachments = QCheckBox("允许读取下载附件摘要（会增加 token 成本）", self)
        self.chk_include_attachments.toggled.connect(self._on_task_changed)
        task_layout.addWidget(self.chk_include_attachments)
        outer.addWidget(task_box)

        batch_box = QGroupBox("批量省费模式", self)
        batch_layout = QFormLayout(batch_box)
        self.chk_batch_enabled = QCheckBox("批量分析时优先使用供应商 Batch API / 本地分批队列", self)
        batch_layout.addRow("", self.chk_batch_enabled)
        self.cmb_batch_mode = QComboBox(self)
        self.cmb_batch_mode.addItem("自动选择", "auto")
        self.cmb_batch_mode.addItem("供应商 Batch API", "provider_batch")
        self.cmb_batch_mode.addItem("本地分批队列", "local_queue")
        batch_layout.addRow("Batch 模式:", self.cmb_batch_mode)
        self.spin_max_rows = QSpinBox(self)
        self.spin_max_rows.setRange(1, 100000)
        self.spin_max_rows.setValue(200)
        self.spin_max_rows.setSuffix(" 行")
        batch_layout.addRow("单次批量上限:", self.spin_max_rows)
        outer.addWidget(batch_box)

        # Test connection
        action_row = QHBoxLayout()
        self.btn_test = QPushButton("测试连接", self)
        self.btn_test.clicked.connect(self._test_connection)
        action_row.addWidget(self.btn_test)
        action_row.addStretch(1)
        outer.addLayout(action_row)

        # OK / Cancel
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        btns.accepted.connect(self._save_and_accept)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

        self._reload_models()

    # ------------------------------------------------------------------
    def _provider(self) -> str:
        return str(self.cmb_provider.currentData() or "openai")

    def _reload_models(self) -> None:
        prov = self._provider()
        prev = self.cmb_model.currentText().strip()
        self.cmb_model.clear()
        self.cmb_model.addItems(PROVIDER_MODELS.get(prov, []))
        if prev:
            self.cmb_model.setCurrentText(prev)
        self.edt_base_url.setEnabled(prov in {"openai_compatible", "deepseek"})
        # Restore last-used key if we have one
        try:
            from costflow.services.ai import load_api_key
            key = load_api_key(prov) or ""
            self.edt_api_key.setText(key)
        except Exception:
            pass

    def _restore_current(self) -> None:
        self._restoring = True
        try:
            provider = self._get_setting("ai.provider", "openai") or "openai"
            idx = self.cmb_provider.findData(provider)
            if idx >= 0:
                self.cmb_provider.setCurrentIndex(idx)
            self._reload_models()
            model = self._get_setting("ai.model", "")
            if model:
                self.cmb_model.setCurrentText(model)
            self.edt_base_url.setText(self._get_setting("ai.base_url", "") or "")
            preset = self._get_setting("ai.preset", "quick_check") or "quick_check"
            pidx = self.cmb_preset.findData(preset)
            if pidx >= 0:
                self.cmb_preset.setCurrentIndex(pidx)
            tasks = self._get_setting("ai.tasks", "")
            if tasks:
                self._set_selected_tasks([x.strip() for x in tasks.split(",") if x.strip()])
            else:
                self._apply_preset(preset)
            self.chk_include_attachments.setChecked(
                (self._get_setting("ai.include_attachments", "0") or "0") == "1"
            )
            self.chk_batch_enabled.setChecked(
                (self._get_setting("ai.batch_enabled", "0") or "0") == "1"
            )
            bmode = self._get_setting("ai.batch_mode", "auto") or "auto"
            bidx = self.cmb_batch_mode.findData(bmode)
            if bidx >= 0:
                self.cmb_batch_mode.setCurrentIndex(bidx)
            try:
                self.spin_max_rows.setValue(int(self._get_setting("ai.max_rows", "200") or "200"))
            except ValueError:
                self.spin_max_rows.setValue(200)
        finally:
            self._restoring = False

    def _get_setting(self, key: str, default: str = "") -> str:
        if self._settings is None:
            return default
        try:
            return str(self._settings.get(key, default) or default)
        except Exception:
            return default

    def _selected_tasks(self) -> List[str]:
        return [key for key, chk in self._task_checks.items() if chk.isChecked()]

    def _set_selected_tasks(self, tasks: List[str]) -> None:
        task_set = set(tasks)
        for key, chk in self._task_checks.items():
            chk.setChecked(key in task_set)

    def _apply_preset(self, preset: str) -> None:
        try:
            from costflow.services.ai import AI_PRESETS
            meta = AI_PRESETS.get(preset) or AI_PRESETS.get("quick_check") or {}
            self._set_selected_tasks(list(meta.get("tasks") or []))
            self.chk_include_attachments.setChecked(bool(meta.get("include_attachments")))
        except Exception:
            self._set_selected_tasks(["cost_code_check", "split_amount_check", "edit_suggestions"])

    def _on_preset_changed(self) -> None:
        if self._restoring:
            return
        preset = str(self.cmb_preset.currentData() or "quick_check")
        if preset != "custom":
            self._restoring = True
            try:
                self._apply_preset(preset)
            finally:
                self._restoring = False

    def _on_task_changed(self) -> None:
        if self._restoring:
            return
        custom_idx = self.cmb_preset.findData("custom")
        if custom_idx >= 0 and self.cmb_preset.currentData() != "custom":
            self.cmb_preset.setCurrentIndex(custom_idx)

    def set_provider_model(self, provider: str, model: str = "") -> None:
        """Preselect a provider/model when another feature opens this dialog."""
        idx = self.cmb_provider.findData(provider)
        if idx >= 0:
            self.cmb_provider.setCurrentIndex(idx)
            self._reload_models()
        if model:
            self.cmb_model.setCurrentText(model)

    # ------------------------------------------------------------------
    def _test_connection(self) -> None:
        prov = self._provider()
        key = self.edt_api_key.text().strip()
        model = self.cmb_model.currentText().strip()
        if not key:
            QMessageBox.warning(self, "测试失败", "请先填写 API Key。")
            return
        # Stub — just verify the provider class loads.
        try:
            from costflow.services.ai import PROVIDER_REGISTRY
            cls = PROVIDER_REGISTRY.get(prov)
            if not cls:
                raise RuntimeError(f"未知服务商：{prov}")
            base_url = self.edt_base_url.text().strip() or None
            cls(api_key=key, model=model, base_url=base_url) if model else cls(api_key=key, base_url=base_url)
            QMessageBox.information(
                self, "测试成功",
                "AI 客户端已成功创建（本地配置 OK，真实网络调用将在后续版本接入）。",
            )
        except Exception as e:
            QMessageBox.warning(self, "测试失败", f"无法创建 AI 客户端：\n{e}")

    def _save_and_accept(self) -> None:
        prov = self._provider()
        key = self.edt_api_key.text().strip()
        model = self.cmb_model.currentText().strip()
        if not key:
            QMessageBox.warning(self, "请填写", "API Key 不能为空。")
            return
        try:
            from costflow.services.ai import store_api_key
            store_api_key(prov, key)
            # Persist provider + model selection in plain settings (not keyring).
            try:
                from costflow.db import default_db_path, open_db, SettingsDAO
                # Caller is responsible for opening the right DB — use the
                # default path so this dialog stands alone in testing.
                # The actual main window calls store_api_key + persists the
                # provider+model via settings on its own as well.
                pass
            except Exception:
                pass
        except Exception as e:
            QMessageBox.warning(self, "保存失败", f"无法保存 API Key：\n{e}")
            return
        self.accept()

    # Public read-back for the caller (so the main window can persist the
    # provider + model in settings without re-opening the DB here).
    def selection(self) -> Dict[str, str]:
        return {
            "provider": self._provider(),
            "model": self.cmb_model.currentText().strip(),
            "base_url": self.edt_base_url.text().strip(),
            "preset": str(self.cmb_preset.currentData() or "quick_check"),
            "tasks": ",".join(self._selected_tasks()),
            "include_attachments": "1" if self.chk_include_attachments.isChecked() else "0",
            "batch_enabled": "1" if self.chk_batch_enabled.isChecked() else "0",
            "batch_mode": str(self.cmb_batch_mode.currentData() or "auto"),
            "max_rows": str(self.spin_max_rows.value()),
        }
