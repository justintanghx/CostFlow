"""Shared helpers for importing and validating cost-code shaped values."""

from __future__ import annotations

import re
import unicodedata


def explicit_cost_code(value: str) -> str:
    """Normalize only a complete code token; never drop trailing unknown text."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = text.translate(str.maketrans({dash: "-" for dash in "‐‑‒–—−－"}))
    if re.fullmatch(r"(?:\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{1,4}|\d{3}\s*-\s*\d{4})", text):
        return normalise_cost_code(text)
    return ""


def exact_cost_code_entry(token, index):
    """Look up the complete source identity, bypassing display-label peeling."""
    mapping = getattr(index, "by_code", index)
    entry = mapping.get(token)
    if entry is not None and str(getattr(entry, "code", token)) == token:
        return entry
    return None


def dictionary_cost_code(value: str, index) -> str:
    """Resolve an existing dictionary identity, never a guessed parent or name.

    ``index`` may be the dictionary mapping or CostCodeIndex. Recognized labels
    may include their display suffix; normalization still has to match a full
    existing code. Multiple distinct codes are not one financial identity.
    """
    items = source_cost_code_items(value)
    if len(set(items)) != 1:
        return ""
    token = items[0]
    # Exact dictionary identity only: no width repair or prefix truncation.
    entry = exact_cost_code_entry(token, index)
    return str(getattr(entry, "code", token)) if entry is not None else ""


def flow_dictionary_cost_code(value: str, index, detail_text="") -> str:
    """Resolve legacy approval codes using the flow dictionary's exact identities."""
    if code := dictionary_cost_code(value, index):
        return code
    items = source_cost_code_items(value)
    if not items or len(set(items)) != 1:
        return ""
    token = items[0]
    if not re.fullmatch(r"0\d{2}-\d{4}", token):
        return ""
    code = explicit_cost_code(token)
    if exact_cost_code_entry(code, index) is None:
        return ""
    if not code.endswith("-0000") or not detail_text:
        return code
    # The old category can describe both labor and materials. Only narrow it
    # when this expense names one specific child in that same dictionary family.
    def words(text):
        return re.sub(r"\bmaterials\b", "material", " ".join(re.findall(r"\w+", text.casefold())))

    description = words(str(detail_text))
    if re.search(r"\b(?:material (?:and )?(?:labor|installation|subcontractor)"
                 r"|(?:labor|installation|subcontractor) (?:and )?material)\b", description):
        return code
    mapping = getattr(index, "by_code", index)
    matches = set()
    for child, entry in mapping.items():
        if child == code or not child.startswith(code[:-4]):
            continue
        label = words(str(getattr(entry, "description", "") or ""))
        if " " in label and re.search(r"\b" + re.escape(label) + r"\b", description):
            matches.add(child)
    return next(iter(matches)) if len(matches) == 1 else code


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


# Capture the whole numeric token, including malformed widths, before validation.
_SOURCE_CODE = re.compile(r"(?<![\w-])(?:\d+(?:\s*-\s*\d+){2,}|\d{2,}\s*-\s*\d{4,})(?:[A-Za-z_][\w.-]*|\.[\w.-]+|-[A-Za-z_][\w.-]*)?(?![\w-])")


def source_cost_code_items(value, *, preserve_empty=False):
    """Read ordered source items without splitting a code's display description.

    Repeated codes and explicit empty array slots remain positional. Unknown or
    malformed numeric codes remain raw, never padded or truncated. Text-only
    entries retain the existing text recognition path.
    """
    if isinstance(value, (list, tuple)):
        return [item for entry in value for item in
                source_cost_code_items(entry, preserve_empty=preserve_empty)]
    if isinstance(value, dict):
        for key in ("code", "value", "text", "name"):
            if key in value:
                return source_cost_code_items(value[key], preserve_empty=preserve_empty)
        return []
    text = str(value or "").strip()
    if not text:
        return [""] if preserve_empty else []
    parts = text.split("|")
    if preserve_empty and len(parts) > 1 and all(
        not part.strip() or _SOURCE_CODE.fullmatch(part.strip()) for part in parts
    ):
        return [part.strip() for part in parts]
    matches = list(_SOURCE_CODE.finditer(text))
    if matches:
        return [re.sub(r"\s+", "", match.group()) for match in matches]
    from ..schema import split_multi_token
    return split_multi_token(text)


def source_has_code(value):
    """Whether this source explicitly supplies code-shaped identities."""
    return any(_SOURCE_CODE.fullmatch(item) for item in source_cost_code_items(value))
