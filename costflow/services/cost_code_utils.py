"""Shared helpers for importing and validating cost-code shaped values."""

from __future__ import annotations

import re
import unicodedata

_CODE_SEPARATOR = r"[-\u2010-\u2015\u2212\ufe58\ufe63\uff0d]"
_SOURCE_CODE_TOKEN_RE = re.compile(
    rf"(?<![\w.-])(?:\d{{1,2}}\s*{_CODE_SEPARATOR}\s*\d{{1,2}}\s*{_CODE_SEPARATOR}\s*\d{{1,4}}"
    rf"|\d{{3}}\s*{_CODE_SEPARATOR}\s*\d{{4}})(?![\w.-])"
)


def multiple_source_cost_codes(text: str) -> bool:
    """Detect distinct complete code identities, independent of list punctuation."""
    tokens = {explicit_cost_code(match.group()) for match in
              _SOURCE_CODE_TOKEN_RE.finditer(unicodedata.normalize("NFKC", text))}
    tokens.discard("")
    return len(tokens) > 1


def explicit_cost_code(value: str) -> str:
    """Normalize only a complete code token; never drop trailing unknown text."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = text.translate(str.maketrans({dash: "-" for dash in "‐‑‒–—−－"}))
    if re.fullmatch(r"(?:\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{1,4}|\d{3}\s*-\s*\d{4})", text):
        return normalise_cost_code(text)
    return ""


def source_cost_code_token(text: str) -> str:
    """Read a complete numeric code optionally followed by a spaced display label.

    Unlike the permissive display normalizer, never truncate an extra digit or
    an adjacent suffix. The strict token validator owns Unicode and compact forms.
    """
    code = explicit_cost_code(text)
    if code:
        return code
    if multiple_source_cost_codes(text):
        return ""
    for boundary in re.finditer(r"\s+", text):
        code = explicit_cost_code(text[:boundary.start()])
        if code:
            return code
    return ""


def dictionary_cost_code(value: str, index) -> str:
    """Resolve an existing dictionary identity, never a guessed parent or name.

    ``index`` may be the dictionary mapping or CostCodeIndex. Recognized labels
    may include their display suffix; normalization still has to match a full
    existing code. Multiple distinct codes are not one financial identity.
    """
    text = str(value or "").strip()
    if not text or "|" in text:
        return ""
    token = text.split()[0]
    for candidate in dict.fromkeys((text, token, explicit_cost_code(token))):
        if not candidate:
            continue
        entry = index.get(candidate)
        if entry is not None:
            return str(getattr(entry, "code", candidate))
    return ""


def normalise_cost_code(value: str) -> str:
    text = str(value or "").strip()
    # Legacy Speed/Lark exports compact the canonical three segments as
    # ``0AA-BBCC`` (for example ``006-1110`` means ``06-11-0010``).
    # Normalize this shared source shape before the ordinary three-segment
    # parser so descriptions appended in the same cell cannot create a second
    # cost bucket.
    compact = re.match(r"^(\d{3})\s*-\s*(\d{2})(\d{2})(?!\d)", text)
    if compact:
        return (
            f"{int(compact.group(1)):02d}-{int(compact.group(2)):02d}-"
            f"{int(compact.group(3)):04d}"
        )
    m = re.match(r"^(\d{1,2})\s*-\s*(\d{1,2})\s*-\s*(\d{1,4})", text)
    if not m:
        return text
    return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}-{int(m.group(3)):04d}"


def looks_like_cost_code(value: str) -> bool:
    return bool(re.match(r"^\d{2}-\d{2}-\d{4}$", value or ""))
