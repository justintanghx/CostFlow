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


def _label(text):
    variants = {"materials": "material", "subcontractors": "subcontractor", "labour": "labor",
                "temporary": "temp", "fencing": "fence", "rentals": "rental"}
    return " ".join(variants.get(word, word) for word in re.findall(r"\w+", str(text or "").casefold()))


def _flow_labels(index):
    cached = getattr(index, "_expense_labels", None)
    if cached is not None:
        return cached
    labels = {}
    for key, entry in getattr(index, "by_code", index).items():
        name = _label(getattr(entry, "description", ""))
        if name and looks_like_cost_code(key):
            labels.setdefault(name, set()).add(key)
    if hasattr(index, "by_code"):
        index._expense_labels = labels
    return labels


def _specific_labels(text, index):
    """Only complete phrases. A longer label owns its contained shorter phrase."""
    # A payee line ending in "Hardware" followed by a generic "Materials"
    # line is not a selection of the Hardware Materials category.
    words = "\n".join(" " + _label(line) + " " for line in str(text or "").splitlines())
    labels = _flow_labels(index)
    found = {label for label in labels if " " in label and f" {label} " in words}
    return {code for name in found if not any(
        other != name and f" {name} " in f" {other} " for other in found
    ) for code in labels[name]}


def mixed_expense_text(text):
    """Avoid assigning the entire invoice to one incidental scope in a schedule."""
    text = str(text or "")
    if sum(bool(re.search(r"\$\s*\d", line)) for line in text.splitlines()) > 1:
        return True
    return bool(re.search(r"\b(?:labor|labour|installation)\s*(?:&|and|/|\+)\s*materials?\b"
                          r"|\bmaterials?\s*(?:&|and|/|\+)\s*(?:labor|labour|installation)\b", text, re.I))


def flow_dictionary_cost_code(value: str, index, detail_text="") -> str:
    """Resolve an expense only. Never use legacy labels as budget or ledger authority."""
    items = source_cost_code_items(value)
    if not items or len(set(items)) != 1:
        return ""
    token = items[0]
    if not (looks_like_cost_code(token) or re.fullmatch(r"0\d{2}-\d{4}", token)):
        return ""
    code = explicit_cost_code(token)
    entry = exact_cost_code_entry(code, index)
    if entry is not None and not code.endswith("-0000"):
        return code
    # A retired number may have moved within a division. Require the complete
    # terminal label of the original selection, never prose or a nearby number.
    text = str(value or "").strip()
    match = _SOURCE_CODE.match(text)
    caption = text[match.end():].strip(" |:") if match else ""
    if entry is None:
        name = _label(re.split(r"\s+[-–—]\s+", caption)[-1])
        choices = {key for key in _flow_labels(index).get(name, ())
                   if key[:3] == code[:3] and not key.endswith("-0000")}
        if " " in name and len(choices) == 1 and not _SOURCE_CODE.search(caption):
            return choices.pop()
        return ""
    if not detail_text and not caption:
        return code
    evidence = f"{caption} {detail_text}"
    if len(set(re.findall(r"\b(?:labor|material|subcontractor|installation)\b",
                          _label(evidence).replace("installation labor", "labor")))) > 1:
        return code
    prefix = code[:3] if code.endswith("-00-0000") else code[:6]
    matches = {key for key in _specific_labels(evidence, index) if not key.endswith("-0000")}
    if len(matches) == 1:
        child = matches.pop()
        if child.startswith(prefix):
            return child
    return code


def source_cost_code_labels(value, *, preserve_empty=False):
    """Retain a code's own caption when preparing positional amount rows."""
    items = source_cost_code_items(value, preserve_empty=preserve_empty)
    if not isinstance(value, str) or not items or "" in items:
        return items
    matches = list(_SOURCE_CODE.finditer(value))
    if len(matches) != len(items):
        return items
    return [value[m.start():matches[i+1].start() if i+1 < len(matches) else None].strip(" |\n\r\t")
            for i,m in enumerate(matches)]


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
