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


# Approved migrations from retired expense selectors. These do not extend
# the set of valid budget or contract codes. Never guess a missing target.
_EXPENSE_REPLACEMENTS = {
    **dict.fromkeys(("01-30-0000", "01-30-0010", "01-30-0020", "01-30-0030",
                     "01-31-0013", "01-31-0021", "01-41-0023", "01-41-0026"), "01-21-0018"),
    "01-45-0023": "01-45-0000", "01-45-0029": "01-45-0000",
    "02-50-0020": "02-40-0000", "02-50-0030": "02-40-0000",
    "03-33-0030": "03-30-0030",
    "009-2400": "07-24-0030", "022-4100": "22-01-0020", "022-4120": "22-01-0020",
    "028-3100": "25-31-0000", "031-2500": "01-57-0000", "032-3120": "32-36-0021",
    "04-1400": "09-02-0020",
    "01-21-0019": "01-57-0000",
}


def _rental_subject(work):
    """Require a billed item, not a merchant name or an incidental reference."""
    text = str(work or "").casefold()
    if re.search(r"\b(?:permit|without|no|not|excluding|exclude|except|plus labor|installation|install|repair)\b", text):
        return ""
    waste = re.search(
        r"\b(?:\d+(?:-\d+)?\s*(?:cubic\s+)?(?:yards?|yds?)\s+(?:mixed trash\s+)?dumpster"
        r"|dumpster\s+(?:rental|swap|pickup|overweight)|overweight charge (?:of|for) (?:the )?dumpster)\b"
        r"|(?m:^\s*dumpster\s*[-:]\s*\$\d)", text)
    fence = re.search(r"(?m)^\s*(?:temp(?:orary)?\s+)?fenc(?:e|ing) rental(?: for \d+ months?)?\s*$", text)
    if re.search(r"\b(?:toilets?|power|pole|plumbing|electrical|concrete|framing|window|roofing|painting|labor)\b", text):
        return ""
    if waste and not re.search(r"\bfenc(?:es?|ing)\b", text):
        return "dumpster"
    if fence and "dumpster" not in text:
        return "temp fence rental"
    return ""


def _billed_trade(work):
    """A complete invoice subject can name a trade without a selector."""
    lines = [s.strip(" \t.") for s in str(work or "").splitlines()
             if _label(s) not in {"", "na", "n a", "for record only", "for records only"}]
    if len(lines) != 1:
        return ""
    line = re.sub(r"^(?:(?:wo\s+)?inv(?:oice)?|#(?:in|s))[\s#_-]*\d+[\s:_-]+", "", lines[0], flags=re.I)
    line = re.sub(r"[\s_]*\((?:inv|so)[\s#/a-z0-9]+\)$", "", line, flags=re.I)
    label = re.fullmatch(r"(?:add[- ]on )?([a-z -]+?)\s+(?:for )?payment", line, re.I)
    if not label:
        return ""
    subject = _label(label[1])
    # A price alone cannot distinguish purchase, installation and subcontract.
    aliases = {"range hood": "appliances", "kitchen cabinet": "cabinet", "cabinets": "cabinet",
               "floor": "flooring", "tile": "tiling", "windows": "window", "countertops": "countertop",
               "door": "doors and frames", "sliding door": "sliding doors", "baseboard": "finish carpentry"}
    trade = aliases.get(subject, subject)
    if (trade in aliases.values() or trade in {"countertop", "window", "hardware", "closet"}
            or trade.endswith((" labor", " material", " subcontractor"))):
        return trade
    return ""


def expense_control_code(types, work, index):
    """Read typed expense observations, never a vendor's trade or a budget."""
    if not index or mixed_expense_text(work):
        return ""
    labels = _flow_labels(index)
    # Earlier work schedules encode the trade and cost type separately.
    # Multiple types for one unpriced amount cannot establish a single leaf.
    choices = {_label(t) for t in types if isinstance(t, str)}
    kind = choices.intersection({"labor", "material", "subcontractor"})
    if len(kind) > 1:
        return ""
    aliases = {"sheetrock": "gypsum board", "painting": "painting and touch up",
               "mechanical hvac": "heating ventilating and air conditioning hvac",
               "demo": "demolition", "scaffolds": "scaffolding"}
    # These phrases describe the expense itself. Supplier names, general
    # construction stages and payment methods are deliberately not inputs.
    subjects = {
        "temp pole": "temp power", "temp pole rental": "temp power",
        "temp power pole": "temp power", "temp toilet rental": "temp toilet",
        "portable toilet rental": "temp toilet", "temp fence rental": "temp fence",
        "dumpster": "waste management and disposal construction waste management and disposal",
        "dumpster rental": "waste management and disposal construction waste management and disposal",
        "dumpster service": "waste management and disposal construction waste management and disposal",
    }
    lines = {_label(line) for line in str(work or "").splitlines()}
    lines = {re.sub(r"^(?:for records? only|purpose) ", "", line) for line in lines}
    lines -= {"", "n a", "na", "for record only", "for records only", "just for record"}
    if len(lines) == 1 and (subject := subjects.get(next(iter(lines)))):
        choices.add(subject)
    if not kind and (rental := _rental_subject(work)):
        choices.add(subjects[rental])
    if not choices and (billed := _billed_trade(work)):
        choices.add(billed)
    trades = {code for name in choices - kind
              for code in labels.get(aliases.get(name, name), ())}
    if len(trades) != 1:
        return ""
    parent = trades.pop()
    if not parent.endswith("-0000") or not kind:
        return parent
    # Restrict to the literal trade or one unambiguous child. Never
    # manufacture a child number by appending a type suffix.
    suffix = kind.pop()
    peers = {code for name, codes in labels.items() if name.endswith(" " + suffix)
             for code in codes if code[:6] == parent[:6]}
    return next(iter(peers)) if len(peers) == 1 else parent


def original_expense_selection(value):
    """A single labeled, well-formed expense outside the standard workbook."""
    text = str(value or "").strip()
    match = _SOURCE_CODE.match(text)
    if not match or len(source_cost_code_items(text)) != 1:
        return "", ""
    token = match.group()
    caption = " ".join(text[match.end():].strip(" |:\t").split())
    if (token in _EXPENSE_REPLACEMENTS or not re.fullmatch(r"(?:\d{2}-\d{2}-(?:\d{4}|\d{6})|0?\d\d-\d{4})", token)
            or not re.search(r"[a-zA-Z]{2}", caption) or "|" in caption):
        return "", ""
    return token, caption


def flow_dictionary_cost_code(value: str, index, detail_text="") -> str:
    """Resolve an expense only. Never use legacy labels as budget or ledger authority."""
    items = source_cost_code_items(value)
    if not items or len(set(items)) != 1:
        return ""
    token = items[0]
    from .expense_subjects import revised_selection

    if corrected := revised_selection(token, value, detail_text, index):
        return corrected
    replacement = _EXPENSE_REPLACEMENTS.get(token)
    if replacement and exact_cost_code_entry(replacement, index) is not None:
        return replacement
    if not (looks_like_cost_code(token) or re.fullmatch(r"0\d{2}-\d{4}", token)):
        return ""
    code = explicit_cost_code(token)
    entry = exact_cost_code_entry(code, index)
    if entry is not None and not code.endswith("-0000"):
        # A retired selector can share a current number but explicitly
        # specify the other cost type of the very same trade.
        tail = _label(re.split(r"\s+[-–—]\s+", _SOURCE_CODE.sub("", str(value), count=1))[-1])
        if tail.endswith((" labor", " material", " subcontractor")):
            peers = {c for c in _flow_labels(index).get(tail, ()) if c[:6] == code[:6]}
            if len(peers) == 1:
                return peers.pop()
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
    m = re.match(r"^(\d{1,2})\s*-\s*(\d{1,2})\s*-\s*(\d{1,4})(?!\d)", text)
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
