"""Shared parsing for user-entered filter terms.

Commas are valid business text in vendor names, addresses, and amounts, so
they are never treated as separators here. Users can split terms with newlines
or an unescaped ``||`` token, or paste a JSON string array.
"""

from __future__ import annotations

import json
from typing import Iterable, List


def parse_filter_terms(value, *, keep_empty: bool = False) -> List[str]:
    """Parse a filter input into terms without splitting on commas.

    Supported forms:
    * JSON array: ``["2 Lowery Dr, Atherton", "Speed, Inc."]``
    * Plain text separated by newlines or unescaped ``||``
    * Escapes in plain text: ``\\||`` for a literal separator, ``\\\\`` for a
      literal backslash.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return _clean_terms((str(v) for v in value), keep_empty=keep_empty)

    raw = str(value).strip()
    if not raw:
        return [""] if keep_empty else []

    if raw.startswith("["):
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            loaded = None
        if isinstance(loaded, list):
            return _clean_terms((str(v) for v in loaded if v is not None), keep_empty=keep_empty)

    return _clean_terms(_split_plain_terms(raw), keep_empty=keep_empty)


def join_filter_terms(terms: Iterable[str]) -> str:
    """Serialize terms back to an editable text field."""
    return "\n".join(str(term or "") for term in terms)


def has_legacy_comma_separator(value) -> bool:
    """Return whether the input likely came from the old comma separator UI."""
    raw = str(value or "")
    return "," in raw or "，" in raw or ";" in raw or "；" in raw


def _clean_terms(terms: Iterable[str], *, keep_empty: bool) -> List[str]:
    out: List[str] = []
    for term in terms:
        cleaned = str(term or "").strip()
        if cleaned or keep_empty:
            out.append(cleaned)
    return out


def _split_plain_terms(raw: str) -> List[str]:
    terms: List[str] = []
    buf: List[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\":
            if i + 1 < len(raw):
                nxt = raw[i + 1]
                if nxt == "\\":
                    buf.append("\\")
                    i += 2
                    continue
                if nxt == "|" and i + 2 < len(raw) and raw[i + 2] == "|":
                    buf.append("||")
                    i += 3
                    continue
            buf.append(ch)
            i += 1
            continue
        if ch in "\r\n":
            terms.append("".join(buf))
            buf = []
            if ch == "\r" and i + 1 < len(raw) and raw[i + 1] == "\n":
                i += 2
            else:
                i += 1
            continue
        if ch == "|" and i + 1 < len(raw) and raw[i + 1] == "|":
            terms.append("".join(buf))
            buf = []
            i += 2
            continue
        buf.append(ch)
        i += 1
    terms.append("".join(buf))
    return terms
