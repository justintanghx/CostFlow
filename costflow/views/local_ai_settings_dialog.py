"""本地 AI 设置对话框(大改造III F-M1) —— 配 Ollama 地址/模型 + 一键检测 + 启用开关。

owner 决策(12): Phi-4-multimodal 经 Ollama 当唯一本地大脑。本对话框让 owner: 填地址(默认
localhost:11434)+ 模型名 → 点「检测」实时看是否连得上 + 已装哪些模型(连不上给安装指引)→ 勾选
启用 → 保存进 SettingsDAO。``checker`` 可注入便于 offscreen 冒烟(不依赖真装 Ollama)。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.ai import load_api_key, store_api_key
from costflow.services.doc_intelligence.vision_eye import (
    ZHIPU_KEY_NAME,
    load_vision_source,
    save_vision_source,
)
from costflow.services.local_ai import (
    DEFAULT_MODEL,
    INSTALL_HINT,
    OLLAMA_DEFAULT_BASE,
    check_ollama,
    load_config,
    save_config,
)


class LocalAISettingsDialog(QDialog):
    """本地 AI(Ollama)设置: 地址 / 模型 / 检测 / 启用。"""

    def __init__(self, parent=None, *, db=None, checker=None):
        super().__init__(parent)
        self._db = db
        self._checker = checker or check_ollama
        from costflow.services.i18n import label as _lbl  # 条28

        self.setWindowTitle(_lbl("本地 AI 设置（Ollama）"))
        self.setMinimumWidth(520)
        cfg = load_config(db)
        self._build_ui(cfg)

    def _build_ui(self, cfg: dict) -> None:
        from costflow.services.i18n import label as _lbl  # 条28

        outer = QVBoxLayout(self)
        intro = QLabel(
            _lbl(
                "纯本地、全离线运行——文档与数据不出本机。需先安装 Ollama 并拉取模型（见下方「检测」提示）。"
            )
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        outer.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.edt_base_url = QLineEdit(str(cfg.get("base_url") or OLLAMA_DEFAULT_BASE), self)
        self.edt_base_url.setPlaceholderText(OLLAMA_DEFAULT_BASE)
        form.addRow(_lbl("服务地址:"), self.edt_base_url)
        self.edt_model = QLineEdit(str(cfg.get("model") or DEFAULT_MODEL), self)
        self.edt_model.setPlaceholderText(_lbl("如 qwen2.5:3b（中文小模型，约 2GB）"))
        form.addRow(_lbl("模型名:"), self.edt_model)
        outer.addLayout(form)

        det_row = QHBoxLayout()
        self.btn_detect = QPushButton(_lbl("🔍 检测"), self)
        self.btn_detect.clicked.connect(self._on_detect)
        det_row.addWidget(self.btn_detect)
        det_row.addStretch(1)
        outer.addLayout(det_row)

        self.lbl_status = QLabel(_lbl("尚未检测。"), self)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#5f6368; padding:6px; background:#F6F8FA; border-radius:4px;")
        outer.addWidget(self.lbl_status)

        self.chk_enabled = QCheckBox(_lbl("启用本地 AI（识别复核 / 文档导入 / 对话框）"), self)
        self.chk_enabled.setChecked(bool(cfg.get("enabled")))
        outer.addWidget(self.chk_enabled)

        # --- 云视觉读小票(owner 自测; Key 存本机, 不分发) ---
        sep = QFrame(self)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color:#ddd;")
        outer.addWidget(sep)
        cloud_title = QLabel("☁ 云视觉读小票（读照片更准）", self)
        cloud_title.setStyleSheet("font-weight:bold; color:#1a73e8;")
        outer.addWidget(cloud_title)
        self.chk_cloud_vision = QCheckBox(
            "用云端 AI 视觉读小票（登录后走服务器网关、团队共用；卷边照片更准）", self
        )
        self.chk_cloud_vision.setChecked(load_vision_source(self._db) in ("direct", "auto"))
        outer.addWidget(self.chk_cloud_vision)
        kform = QFormLayout()
        kform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.edt_zhipu_key = QLineEdit(load_api_key(ZHIPU_KEY_NAME) or "", self)
        self.edt_zhipu_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.edt_zhipu_key.setPlaceholderText("智谱 GLM-4V 的 API Key（在 bigmodel.cn 免费申请）")
        kform.addRow("智谱 Key:", self.edt_zhipu_key)
        outer.addLayout(kform)
        cloud_note = QLabel(
            "勾选后:登录用户自动走【服务器网关】(中心 Key 在服务器、每日限额、不进客户端)——团队共用。"
            "下面的智谱 Key 可选,是本机直连备用(网关不可达/没登录时,也供你自测)。"
            "读小票仍由代码核对金额、求和=总额。"
        )
        cloud_note.setWordWrap(True)
        cloud_note.setStyleSheet("color:#888; font-size:11px;")
        outer.addWidget(cloud_note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _on_detect(self) -> None:
        base = self.edt_base_url.text().strip() or OLLAMA_DEFAULT_BASE
        model = self.edt_model.text().strip() or DEFAULT_MODEL
        status = self._checker(base)
        if not status.available:
            self.lbl_status.setText(
                f"❌ 未检测到本地 AI 服务（{status.error or '连接失败'}）。\n\n{INSTALL_HINT}"
            )
            self.lbl_status.setStyleSheet(
                "color:#8a1f11; padding:6px; background:#FDECEA; border-radius:4px;"
            )
            return
        has = status.has_model(model)
        models = "、".join(status.models) if status.models else "（无）"
        if has:
            self.lbl_status.setText(f"✅ 已连接。已安装模型：{models}\n模型「{model}」可用。")
            self.lbl_status.setStyleSheet(
                "color:#0b6b2f; padding:6px; background:#E7F4EA; border-radius:4px;"
            )
        else:
            self.lbl_status.setText(
                f"⚠ 已连接，但未找到模型「{model}」。已安装：{models}\n"
                f"请运行：ollama pull {model}"
            )
            self.lbl_status.setStyleSheet(
                "color:#8a6d00; padding:6px; background:#FEF7E0; border-radius:4px;"
            )

    def config(self) -> dict:
        return {
            "enabled": self.chk_enabled.isChecked(),
            "base_url": self.edt_base_url.text().strip() or OLLAMA_DEFAULT_BASE,
            "model": self.edt_model.text().strip() or DEFAULT_MODEL,
        }

    def accept(self) -> None:
        cfg = self.config()
        save_config(self._db, enabled=cfg["enabled"], base_url=cfg["base_url"], model=cfg["model"])
        # 云视觉读小票(owner 自测): 存 Key 到本机 keyring + 记开关(direct/off)。
        try:
            key = self.edt_zhipu_key.text().strip()
            if key:
                store_api_key(ZHIPU_KEY_NAME, key)
            # auto = 登录走网关(团队/中心 key)优先, 不可达再退本机直连(智谱 key), 再退本地 OCR。
            save_vision_source(self._db, "auto" if self.chk_cloud_vision.isChecked() else "off")
        except Exception as e:  # noqa: BLE001 — 设置保存失败不阻断关闭
            print(f"cloud vision settings save warning: {e}")
        super().accept()
