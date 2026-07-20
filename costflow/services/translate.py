"""单元格本地翻译 —— Hy-MT2(Ollama) + 造价术语词表 + SQLite 缓存。

2026-06-24 大改造: 删云端 DeepSeek 翻译 provider 与 key 存取(owner: 单元格翻译**只用本地**)。
只保留**纯本地、离线、免费**的 Hy-MT2(via Ollama) provider + 术语词表(精确命中/注入)。
"""

from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from ..db import Database, SettingsDAO, TranslationCacheDAO


log = logging.getLogger(__name__)
_provider_lock = threading.Lock()


class TranslationUnavailable(RuntimeError):
    pass


@dataclass
class TranslationResult:
    text: str
    provider: str
    cached: bool


def _sha1(text: str, src: str, dst: str) -> str:
    h = hashlib.sha1()
    h.update(f"{src}|{dst}|{text}".encode("utf-8"))
    return h.hexdigest()


def _setting(db: Optional[Database], key: str, default: str) -> str:
    if db is None:
        return default
    try:
        return SettingsDAO(db).get(key, default) or default
    except Exception:
        return default


DEFAULT_LOCAL_TRANSLATION_MODEL = "maternion/hy-mt2:1.8b"  # Hy-MT2-1.8B 专做翻译, 纯本地/离线
SETTING_LOCAL_MODEL = "translation.local_model"


def _provider_hymt2_local(
    text: str, src: str, dst: str, timeout: int, db: Optional[Database]
) -> str:
    """本地 Hy-MT2(Ollama)翻译 —— **纯本地、离线、免费**(owner: 只要本地不要云)。

    ① 整格正好是造价词表里的词 → 直接返回译文(秒级、100% 准, 不调模型)。
    ② 否则 Hy-MT2 翻译 + 把文本里出现的造价术语作"术语对照"注入提示词(钉死 mortar=砂浆 这类歧义)。
    Ollama 没起/没装模型 → 抛 ``TranslationUnavailable`` 给清晰指引(不静默失败)。
    """
    from . import construction_glossary as gl
    from . import local_ai
    from .ai import _post_json

    to_zh = dst in {"zh", "zh-CN", "cn", "中文", "简体中文"}
    target = "Chinese" if to_zh else "English"
    src_text = (text or "").strip()
    if not src_text:
        return ""
    # ① 词表精确命中 → 秒级直返(单元格常是单个术语/列名)。
    exact = gl.lookup_exact(src_text, to_zh=to_zh)
    if exact:
        return exact
    # ② Hy-MT2 + 术语对照(官方提示词格式 + 推荐参数)。
    # ★保持"简单提示词"(owner 反馈 + 实测): 含中文的格(如"【原因】he buy the gas")Hy-MT2 本身就把
    #   英文翻成中文、保留中文/【】标签/数字(实测正确, 不像旧 DeepSeek 见中文就跳过)。**实测加"强制
    #   翻译所有英文"这类强化指令反而让它漏译**(如把句尾"done"留着不翻) → 故不强化, 官方简单格式最稳。
    prompt = f"Translate the following text into {target}, without additional explanation"
    hint = gl.glossary_hint(src_text, to_zh=to_zh)
    if hint:
        prompt += f". Strictly use these terminology translations where they appear: {hint}"
    prompt += f":\n\n{src_text}"

    base = local_ai.OLLAMA_DEFAULT_BASE
    try:
        cfg = local_ai.load_config(db)
        base = str((cfg or {}).get("base_url") or base)
    except Exception:  # noqa: BLE001 — 取配置失败用默认 localhost
        pass
    model = _setting(db, SETTING_LOCAL_MODEL, DEFAULT_LOCAL_TRANSLATION_MODEL)
    # 彻底免装 Ollama(owner 2026-06-18): 优先系统 Ollama(已跑且有模型), 否则拉起**内置引擎**
    # (随软件附带的 ollama.exe + 模型仓库, 私有端口)。详见 services/ollama_runtime。
    try:
        from . import ollama_runtime

        base = ollama_runtime.ensure_engine(base, model)
    except Exception:  # noqa: BLE001 — 内置引擎不可用则维持原 base(系统 Ollama / 失败给清晰指引)
        pass
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {
            "temperature": 0.7,
            "top_p": 0.6,
            "top_k": 20,
            "repeat_penalty": 1.05,
            "num_predict": 2048,
        },
    }
    try:
        resp = _post_json(
            base.rstrip("/") + "/api/chat", payload, timeout=max(60, int(timeout or 60))
        )
    except Exception as e:  # noqa: BLE001 — Ollama 没起/没装模型/超时 → 清晰指引
        raise TranslationUnavailable(
            "本地翻译未就绪：请确认已安装并启动 Ollama。\n"
            "翻译模型已随软件附带（无需下载）——可点 AI 菜单 →「安装本地翻译模型（已附带·免下载）」；"
            f"或手动 `ollama pull {DEFAULT_LOCAL_TRANSLATION_MODEL}`。\n底层错误：{e}"
        ) from e
    out = str(((resp or {}).get("message") or {}).get("content") or "").strip()
    if not out:
        raise TranslationUnavailable("本地翻译返回空结果，请重试或检查模型。")
    return out


# owner 决策(2026-06-15): 单元格翻译**只用本地**(Hy-MT2, 纯离线免费)。云端 DeepSeek provider
# 已于 2026-06-24 大改造删除(不再依赖云、不再存 key)。
_PROVIDERS: List[Tuple[str, Callable[[str, str, str, int, Optional[Database]], str]]] = [
    ("hymt2-local", _provider_hymt2_local),
]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


class Translator:
    def __init__(
        self, db: Optional[Database] = None, src: str = "auto", dst: str = "zh", timeout: int = 15
    ):
        # A cloud-authority session may translate a currently displayed value,
        # but shared business text must never enter the local SQLite cache.
        cloud_authority = bool(
            db is not None and getattr(db, "cloud_authority_guard_active", False)
        )
        self.cache = (
            TranslationCacheDAO(db)
            if db is not None and not cloud_authority
            else None
        )
        self.db = db
        self.src = src
        self.dst = dst
        self.timeout = max(1, int(timeout or 15))
        self._failures: List[str] = []

    def translate(self, text: str) -> TranslationResult:
        text = (text or "").strip()
        if not text:
            return TranslationResult(text="", provider="empty", cached=False)

        key = _sha1(text, self.src, self.dst)
        if self.cache:
            hit = self.cache.get(key)
            if hit:
                return TranslationResult(text=hit, provider="cache", cached=True)

        last_err: Optional[Exception] = None
        attempted: List[str] = []
        for name, fn in _PROVIDERS:
            attempted.append(name)
            try:
                with _provider_lock:
                    result = fn(text, self.src, self.dst, self.timeout, self.db)
            except ImportError:
                continue
            except TranslationUnavailable:
                raise
            except Exception as e:
                last_err = e
                log.debug("Translator %s failed: %s", name, e)
                continue
            if not result:
                continue
            if self.cache:
                try:
                    self.cache.put(key, text, result, name)
                except Exception:
                    pass
            return TranslationResult(text=result, provider=name, cached=False)

        # Item 22 fix — surface how many providers failed and which.
        msg = (
            f"翻译失败，已尝试 {', '.join(attempted)}。"
            "请确认本地 Ollama 正在运行；翻译模型已随软件附带（无需下载），"
            "可点 AI 菜单 →「安装本地翻译模型（已附带·免下载）」后重试。"
        )
        if last_err:
            msg += f"\n最后错误：{last_err}"
        raise TranslationUnavailable(msg)


# Convenience module-level function used by the right-click cell-translate action.
def translate_text(
    text: str,
    db: Optional[Database] = None,
    src: str = "auto",
    dst: str = "zh",
    timeout: int = 15,
) -> TranslationResult:
    return Translator(db=db, src=src, dst=dst, timeout=timeout).translate(text)
