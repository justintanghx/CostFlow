"""本地 AI 接入(大改造III F, req#7/8/9) —— 纯本地、全离线, 经 Ollama 跑 Phi-4-multimodal。

owner 决策(12): **Phi-4-multimodal 当唯一本地大脑**(OCR + 抽取 + 分析 + 审计 + 对话), 纯本地慢点没
关系。Ollama 暴露 OpenAI 兼容端点(``http://localhost:11434/v1``), 故复用 ``services.ai``
的 ``OpenAICompatibleProvider`` 指向本地即可, 无需新协议。

本模块只做 **本地服务探测 + provider 装配 + 配置存取**, HTTP 可注入便于单测:
  * ``check_ollama`` —— GET ``/api/tags`` 探测 Ollama 在不在 + 列已拉取模型; **连不上不抛**,
    返回 ``available=False``(优雅降级铁律: 没装/没起 → 提示安装, 绝不崩)。
  * ``build_local_provider`` —— 据 base_url/model 造 ``OpenAICompatibleProvider``(api_key 占位)。
  * 配置经 ``SettingsDAO`` 存(base_url / model / enabled), 缺省 localhost:11434 + 决策模型。

铁律: **代码做算术、模型做语言**(提取/分析/解释/对话); 模型产出经代码校验, 低置信走人工复核。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, List, Optional

OLLAMA_DEFAULT_BASE = "http://localhost:11434"
# F 批修正(实测 Phi-4-mm 在本机 GTX1050 4G 跑不动+不会看图): "看图"改走 RapidOCR(纯 CPU),
# Ollama 小模型只做**可选**的"组织语言/把结果转人话/兜底判断"。owner 选 Qwen2.5-3B(中文原生强、4G
# 显存带得动; 老 NVIDIA 驱动下会退 CPU 较慢, 更新驱动可启用 GPU 提速)。owner 可在设置改。
DEFAULT_MODEL = "qwen2.5:3b"

# SettingsDAO 配置键。
SETTING_ENABLED = "local_ai_enabled"
SETTING_BASE_URL = "local_ai_base_url"
SETTING_MODEL = "local_ai_model"

# 安装指引(优雅降级时显示给 owner)。
INSTALL_HINT = (
    "未检测到本地 AI 服务（Ollama）。注意：看图识字 / 本地核对 / 拆 Cost Code 走 RapidOCR，"
    "不需要 Ollama；只有「把结果转成更顺的人话 / 兜底判断」才需要它。要启用请：\n"
    "1) 到 https://ollama.com 下载安装 Ollama 并启动；\n"
    "2) 命令行运行：ollama pull qwen2.5:3b   （中文小文本模型，约 2GB，仅首次）；\n"
    "3) 回到本软件「AI ▾ → 本地 AI 设置」点「检测」并勾选启用。\n"
    "（纯本地离线运行，数据不出本机；首次较慢属正常。）"
)


@dataclass
class LocalAIStatus:
    """一次本地 AI 服务探测结果。``available=False`` 即未装/未起/连不上(``error`` 给原因)。"""

    available: bool
    base_url: str
    models: List[str] = field(default_factory=list)
    error: str = ""

    def has_model(self, model: str) -> bool:
        return model_present(self.models, model)


def _http_get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(url, method="GET")
    # Ollama 本机回环地址: 绕过系统代理(owner 机器 HTTP_PROXY=Clash 127.0.0.1:7890 且未排除 localhost
    # → 不绕过则探测被路由进代理、连不上自己, "检测"会误报未安装)。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as rsp:  # noqa: S310 — 本机回环地址
        text = rsp.read().decode("utf-8", errors="replace")
        return json.loads(text) if text else {}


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


def check_ollama(
    base_url: str = OLLAMA_DEFAULT_BASE,
    *,
    timeout: float = 2.0,
    _getter: Optional[Callable[[str, float], dict]] = None,
) -> LocalAIStatus:
    """探测 Ollama 是否在跑 + 列已拉取模型。连不上**不抛**(优雅降级), 返回 available=False。

    ``_getter`` 仅供单测注入(默认走本机 HTTP GET ``/api/tags``)。
    """
    getter = _getter or _http_get_json
    root = str(base_url or OLLAMA_DEFAULT_BASE).rstrip("/")
    try:
        data = getter(root + "/api/tags", timeout)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        return LocalAIStatus(available=False, base_url=root, models=[], error=str(e))
    except Exception as e:  # noqa: BLE001 — 任何探测异常都降级, 绝不让 UI 崩
        return LocalAIStatus(available=False, base_url=root, models=[], error=str(e))
    models = [
        str(m.get("name") or "")
        for m in (data.get("models") or [])
        if isinstance(m, dict) and m.get("name")
    ]
    return LocalAIStatus(available=True, base_url=root, models=models, error="")


def build_local_provider(base_url: str, model: str, *, timeout: int = 600):
    """据本地 base_url + 模型造 OpenAI 兼容 provider(Ollama 的 ``/v1`` 端点)。

    Ollama 不校验 api_key, 但 OpenAI 协议需要一个非空值 → 占位 "ollama"。timeout 给大(本地慢)。
    """
    from costflow.services.ai import OpenAICompatibleProvider

    root = str(base_url or OLLAMA_DEFAULT_BASE).rstrip("/")
    return OpenAICompatibleProvider(
        api_key="ollama", model=str(model or DEFAULT_MODEL), base_url=root, timeout=timeout
    )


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


# ---- model_caller: 把 provider 包成 doc_intelligence 要的 (prompt, image_path)->str ----
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def _image_data_uri(image_path: str) -> str:
    """读图片成 ``data:image/...;base64,...``(OpenAI/Ollama 视觉消息格式)。"""
    import base64
    import os

    ext = os.path.splitext(image_path)[1].lower()
    mime = _IMAGE_MIME.get(ext, "image/png")
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def make_model_caller(provider):
    """把一个 ``services.ai`` provider 包成 ``doc_intelligence`` 的 ``(prompt, image_path)->str``。

    有 image_path → 构造 OpenAI 视觉消息(text + image_url data-uri, Ollama 多模态走同格式);
    无 → 纯文本消息。模型抛错由上层(extract)捕获降级。
    """

    def _call(prompt: str, image_path=None) -> str:
        if image_path:
            content = [
                {"type": "text", "text": str(prompt or "")},
                {"type": "image_url", "image_url": {"url": _image_data_uri(image_path)}},
            ]
            messages = [{"role": "user", "content": content}]
        else:
            messages = [{"role": "user", "content": str(prompt or "")}]
        return provider.analyze(messages)

    return _call
