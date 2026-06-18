"""DeepSeek-backed translation service with SQLite cache."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from ..db import Database, SettingsDAO, TranslationCacheDAO


log = logging.getLogger(__name__)
_provider_lock = threading.Lock()
TRANSLATION_KEYRING_SERVICE = "costflow.translation"
TRANSLATION_KEY_NAME = "deepseek_api_key"
DEFAULT_TRANSLATION_MODEL = "deepseek-v4-flash"
DEFAULT_TRANSLATION_BASE_URL = "https://api.deepseek.com/v1"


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


def store_translation_api_key(key: str) -> None:
    """Store the translation-only DeepSeek key, separate from AI analysis."""
    try:
        import keyring

        keyring.set_password(TRANSLATION_KEYRING_SERVICE, TRANSLATION_KEY_NAME, key or "")
    except Exception as e:
        log.warning("translation keyring write failed: %s", e)
        raise RuntimeError(f"保存翻译 API Key 到系统 keyring 失败: {e}") from e


def load_translation_api_key() -> Optional[str]:
    try:
        import keyring

        return keyring.get_password(TRANSLATION_KEYRING_SERVICE, TRANSLATION_KEY_NAME)
    except Exception:
        return None


def _setting(db: Optional[Database], key: str, default: str) -> str:
    if db is None:
        return default
    try:
        return SettingsDAO(db).get(key, default) or default
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Provider wrappers — each returns the translated string or raises.
# ---------------------------------------------------------------------------


def _provider_deepseek(text: str, src: str, dst: str, timeout: int, db: Optional[Database]) -> str:
    api_key = load_translation_api_key()
    if not api_key:
        raise TranslationUnavailable("翻译专用 DeepSeek API Key 未配置。")
    model = _setting(db, "translation.model", DEFAULT_TRANSLATION_MODEL)
    base_url = _setting(db, "translation.base_url", DEFAULT_TRANSLATION_BASE_URL)
    target = "简体中文" if dst in {"zh", "zh-CN", "cn"} else dst
    source_hint = "自动识别" if src == "auto" else src
    return _deepseek_chat_completion(
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout=timeout,
        messages=[
            {
                "role": "system",
                "content": (
                    "你是美国房地产开发与建筑工程领域的专业中英翻译引擎。"
                    "只输出翻译结果。禁止任何解释，禁止输出“好的”、“以下是翻译结果”、"
                    "“这是翻译结果”等任何对话语、标题、前缀、后缀或 Markdown 包装。"
                    "必须把所有英文单词、英文短语、工程项目、地址单位、合同/发票字段全部翻译成简体中文；"
                    "不得原样保留英文词句，除非是金额、数字、发票号、合同号、URL、邮箱、专有编号或【】标签。"
                    "地址中的 Ave、St、Blvd、Dr、Ct、Rd、Way、Fontana 等地名/道路类型也要中文化或音译。"
                    "使用专业美国房地产建筑工程用词，例如："
                    "Development Inc. 译为开发股份有限公司；"
                    "air test sewer 译为下水道气密测试；"
                    "sewer final video inspection 译为下水道最终视频检查；"
                    "Contract Amount 译为合同金额；"
                    "Invoice Amount 译为发票金额；"
                    "Invoice Number 译为发票编号；"
                    "Percentage 译为比例。"
                    "保持原有换行、项目符号、金额和编号格式。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"从{source_hint}翻译为{target}。"
                    "再次强调：每个英文单词都必须翻译，不能留下英文工程描述或英文字段名。\n"
                    f"{text}"
                ),
            },
        ],
    ).strip()


def _deepseek_chat_completion(
    *,
    api_key: str,
    model: str,
    base_url: str,
    timeout: int,
    messages: List[dict],
) -> str:
    root = (base_url or DEFAULT_TRANSLATION_BASE_URL).rstrip("/")
    if not root.endswith("/v1"):
        root = root + "/v1"
    payload = {
        "model": model or DEFAULT_TRANSLATION_MODEL,
        "messages": messages,
        "temperature": 0.0,
    }
    req = urllib.request.Request(
        root + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as rsp:
            data = json.loads(rsp.read().decode("utf-8", errors="replace") or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"翻译 API HTTP {e.code}: {detail[:1000]}") from e
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    return str(msg.get("content") or "")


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


# owner 决策(2026-06-15): 单元格翻译**只用本地**(云仅这月免费, 不依赖)。云 DeepSeek provider
# 保留在上面(_provider_deepseek)以备将来, 但不挂进 _PROVIDERS。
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
        self.cache = TranslationCacheDAO(db) if db is not None else None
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
