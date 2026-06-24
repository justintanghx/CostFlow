"""本地 Ollama 配置存取（2026-06-24 大改造·瘦身）。

原"本地多模态大模型(Phi-4 / Qwen)接入"——OCR / 抽取 / 分析 / 对话 / provider 装配——已整体
退役清洗。本模块**只保留单元格本地翻译(``services.translate``)仍依赖的 Ollama 配置存取**：
``OLLAMA_DEFAULT_BASE`` + ``load_config``。**不含任何模型调用 / provider / OCR**(那些已删)。
"""

from __future__ import annotations

from typing import List

OLLAMA_DEFAULT_BASE = "http://localhost:11434"
DEFAULT_MODEL = "qwen2.5:3b"

# SettingsDAO 配置键。
SETTING_ENABLED = "local_ai_enabled"
SETTING_BASE_URL = "local_ai_base_url"
SETTING_MODEL = "local_ai_model"


def model_present(models: List[str], wanted: str) -> bool:
    """Ollama 模型名带 tag(如 ``phi4:latest``); 用户配 ``phi4`` 也算命中(比对 tag 前缀)。"""
    w = str(wanted or "").strip().lower()
    if not w:
        return False
    for m in models or []:
        ml = str(m or "").strip().lower()
        if ml == w or ml.split(":", 1)[0] == w.split(":", 1)[0]:
            return True
    return False


# ---- 配置存取(SettingsDAO) ----
def load_config(db) -> dict:
    """读本地 AI 配置(enabled/base_url/model); db 为空或读失败 → 缺省。"""
    base_url, model, enabled = OLLAMA_DEFAULT_BASE, DEFAULT_MODEL, False
    if db is not None:
        try:
            from costflow.db import SettingsDAO

            dao = SettingsDAO(db)
            base_url = dao.get(SETTING_BASE_URL, OLLAMA_DEFAULT_BASE) or OLLAMA_DEFAULT_BASE
            model = dao.get(SETTING_MODEL, DEFAULT_MODEL) or DEFAULT_MODEL
            enabled = str(dao.get(SETTING_ENABLED, "0") or "0") in ("1", "true", "True")
        except Exception:  # noqa: BLE001
            pass
    return {"enabled": enabled, "base_url": base_url, "model": model}


def save_config(db, *, enabled: bool, base_url: str, model: str) -> None:
    if db is None:
        return
    from costflow.db import SettingsDAO

    dao = SettingsDAO(db)
    dao.set(SETTING_ENABLED, "1" if enabled else "0")
    dao.set(SETTING_BASE_URL, str(base_url or OLLAMA_DEFAULT_BASE))
    dao.set(SETTING_MODEL, str(model or DEFAULT_MODEL))
