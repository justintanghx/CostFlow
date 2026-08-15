"""界面中英切换(大改造III req#4, E 批) —— 轻量 JSON 词条机制(非 Qt .ts/.qm)。

owner 决策 4: **仅界面英文**(按钮/菜单/列名/视角名/右键菜单/对话框/状态栏/提示全切), 数据值不译。
单一全局 ``Translator``: ``t(key)`` 按当前语言取词条; 切换语言 → 通知已注册的 retranslate 回调
重绘 UI。本模块 **Qt 无关**, 可单测; UI 层(toolbar 切换按钮 + 各 widget 的 retranslate)在上层接。

词条形如 ``{key: {"zh": "...", "en": "..."}}``。缺当前语言 → 回退另一语言 → 回退 default/key,
保证永不显示空串(迁移期某些 key 只补了一种语言也不崩)。
"""

from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional

LANG_ZH = "zh"
LANG_EN = "en"
_VALID = (LANG_ZH, LANG_EN)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def normalize_language(lang: str | None) -> str:
    return lang if lang in _VALID else LANG_ZH


class Translator:
    """界面词条翻译器 + 语言切换通知中心(Qt 无关, 便于单测)。"""

    def __init__(
        self, strings: Optional[Dict[str, Dict[str, str]]] = None, language: str = LANG_ZH
    ) -> None:
        self._strings: Dict[str, Dict[str, str]] = dict(strings or {})
        self._labels_zh_to_en: Dict[str, str] = {}
        self._labels_en_to_zh: Dict[str, str] = {}
        self._lang: str = normalize_language(language)
        self._listeners: List[Callable[[], None]] = []
        self._missing_keys: set[str] = set()
        self._unmapped_labels: set[str] = set()

    # ---- 语言状态 ----
    def language(self) -> str:
        return self._lang

    def is_english(self) -> bool:
        return self._lang == LANG_EN

    def set_language(self, lang: str) -> None:
        """切语言并通知所有 retranslate 监听者; 同语言/非法值 → 无操作。"""
        lang = normalize_language(lang)
        if lang == self._lang:
            return
        self._lang = lang
        self._notify()

    def toggle(self) -> str:
        """中⇄英 互切, 返回切换后的语言。"""
        self.set_language(LANG_EN if self._lang == LANG_ZH else LANG_ZH)
        return self._lang

    # ---- 取词条 ----
    def _translate_entry(
        self, entry: Optional[Dict[str, str]], language: str, default: Optional[str], key: str
    ) -> str:
        if entry is None:
            self._missing_keys.add(str(key))
            return default if default is not None else str(key)
        val = entry.get(language)
        if val:
            return val
        other = entry.get(LANG_EN if language == LANG_ZH else LANG_ZH)
        if other:
            return other
        return default if default is not None else str(key)

    def t(self, key: str, default: Optional[str] = None) -> str:
        """按当前语言取界面文字。缺当前语言→回退另一语言→回退 default→回退 key(永不空串)。"""
        return self._translate_entry(self._strings.get(key), self._lang, default, key)

    def t_for_language(self, key: str, lang: str, default: Optional[str] = None) -> str:
        """按显式语言取词条, 不改变当前全局语言。"""
        return self._translate_entry(self._strings.get(key), normalize_language(lang), default, key)

    def has(self, key: str) -> bool:
        return key in self._strings

    # ---- 标签反查翻译(列名/分组名等已硬编码中文的, 按中文原文映射英文, 免改 158 处列定义) ----
    def register_labels(self, mapping: Dict[str, str]) -> None:
        for k, v in (mapping or {}).items():
            if not k or not v:
                continue
            zh = str(k)
            en = str(v)
            self._labels_zh_to_en[zh] = en
            self._labels_en_to_zh[en] = zh

    def register_reverse_labels(self, mapping: Dict[str, str]) -> None:
        """Register canonical English-to-Chinese system labels.

        Several legacy column definitions were authored in English.  A plain
        reversal of the harvested Chinese-to-English table is not reliable
        because generic English labels such as ``Cost Code`` have multiple
        Chinese source phrases.  This explicit table resolves only UI chrome;
        business cell values never pass through :meth:`label`.
        """
        for en, zh in (mapping or {}).items():
            if en and zh:
                self._labels_en_to_zh[str(en)] = str(zh)

    def label(self, text: str) -> str:
        """Translate a Chinese-authored system label for the English UI.

        This compatibility helper is intentionally one-way because the global
        Qt hook cannot distinguish a QLabel used as chrome from one displaying
        a business value.  Explicit presentation surfaces use
        :meth:`label_for_language` for safe two-way system-label rendering.
        """
        raw = str(text)
        if self._lang == LANG_EN:
            mapped = self._labels_zh_to_en.get(raw)
            if mapped is not None:
                return mapped
            if _CJK_RE.search(raw):
                self._unmapped_labels.add(raw)
            return raw
        return raw

    def label_for_language(self, text: str, lang: str) -> str:
        """Translate a registered system label for an explicit target language."""
        raw = str(text)
        target = normalize_language(lang)
        if target == LANG_EN:
            mapped = self._labels_zh_to_en.get(raw)
            if mapped is not None:
                return mapped
            if _CJK_RE.search(raw):
                self._unmapped_labels.add(raw)
            return raw
        return self._labels_en_to_zh.get(raw, raw)

    def reset_debug_tracking(self) -> None:
        self._missing_keys.clear()
        self._unmapped_labels.clear()

    def debug_snapshot(self) -> Dict[str, List[str]]:
        return {
            "missing_keys": sorted(self._missing_keys),
            "unmapped_labels": sorted(self._unmapped_labels),
        }

    # ---- 词条注册(分模块增量补充) ----
    def register(self, strings: Dict[str, Dict[str, str]]) -> None:
        for k, v in (strings or {}).items():
            cur = self._strings.setdefault(k, {})
            cur.update({lang: text for lang, text in v.items() if lang in _VALID})

    # ---- 语言切换监听(UI 注册 retranslate 回调) ----
    def add_listener(self, callback: Callable[[], None]) -> None:
        if callable(callback) and callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[], None]) -> None:
        try:
            self._listeners.remove(callback)
        except ValueError:
            pass

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001 — 单个 retranslate 失败不该影响其它
                pass


# ---- 模块级全局单例(全软件共用一个语言状态) ----
_translator = Translator()
_strings_installed = False


def _ensure_strings_installed() -> None:
    """首次取词条前确保 i18n_strings 已注册(免每个调用点都记得 import; 防 key 未注册回退成 key 串)。"""
    global _strings_installed
    if _strings_installed:
        return
    _strings_installed = True
    try:
        import costflow.i18n_strings  # noqa: F401 — 导入触发 install()
    except Exception:  # noqa: BLE001 — 词条表缺失也不该让取词崩
        pass


def translator() -> Translator:
    _ensure_strings_installed()
    return _translator


def t(key: str, default: Optional[str] = None) -> str:
    _ensure_strings_installed()
    return _translator.t(key, default)


def t_for_language(key: str, lang: str, default: Optional[str] = None) -> str:
    _ensure_strings_installed()
    return _translator.t_for_language(key, lang, default)


def set_language(lang: str) -> None:
    _translator.set_language(lang)


def current_language() -> str:
    return _translator.language()


def is_english() -> bool:
    return _translator.is_english()


def register_strings(strings: Dict[str, Dict[str, str]]) -> None:
    _translator.register(strings)


def register_labels(mapping: Dict[str, str]) -> None:
    _translator.register_labels(mapping)


def register_reverse_labels(mapping: Dict[str, str]) -> None:
    _translator.register_reverse_labels(mapping)


def add_listener(callback: Callable[[], None]) -> None:
    _translator.add_listener(callback)


def remove_listener(callback: Callable[[], None]) -> None:
    _translator.remove_listener(callback)


def label(text: str) -> str:
    _ensure_strings_installed()
    return _translator.label(text)


def label_for_language(text: str, lang: str) -> str:
    _ensure_strings_installed()
    return _translator.label_for_language(text, lang)


def reset_debug_tracking() -> None:
    _ensure_strings_installed()
    _translator.reset_debug_tracking()


def debug_snapshot() -> Dict[str, List[str]]:
    _ensure_strings_installed()
    return _translator.debug_snapshot()
