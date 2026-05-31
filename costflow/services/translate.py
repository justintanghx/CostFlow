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


_PROVIDERS: List[Tuple[str, Callable[[str, str, str, int, Optional[Database]], str]]] = [
    ("deepseek.deepseek-v4-flash", _provider_deepseek),
]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class Translator:
    def __init__(self, db: Optional[Database] = None,
                 src: str = "auto", dst: str = "zh", timeout: int = 15):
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
            "请检查 DeepSeek API Key、模型权限和网络后重试。"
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
