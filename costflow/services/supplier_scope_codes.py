"""Supplier scope suggestions and exact dictionary validation, without writes."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from costflow.cost_code import CostCodeIndex

from .budget_recognition import recognize_contract_scope
from .cost_code_utils import normalise_cost_code

_SEPARATORS = re.compile(r"[,，;；、/|\n\r\t]+|\s+(?=\d{1,3}\s*[-‐‑‒–—−－])")
_CODE = re.compile(r"(?:\d{1,2}\s*-\s*\d{1,2}\s*-\s*\d{1,4}|\d{3}\s*-\s*\d{4})")
_DASHES = str.maketrans({char: "-" for char in "‐‑‒–—−－"})


def _text(value):
    return unicodedata.normalize("NFKC", str(value or "")).translate(_DASHES).strip()


def parse_supplier_codes(value: str | Sequence[str], index: CostCodeIndex) -> tuple[str, ...]:
    """Accept explicit codes or exact dictionary labels; never fuzzy-match a paste."""
    if isinstance(value, str):
        items = _SEPARATORS.split(_text(value))
    elif isinstance(value, Sequence):
        items = list(value)
    else:
        raise ValueError("cost_codes_invalid")
    codes = []
    for item in items:
        text = _text(item)
        if not text:
            continue
        if _CODE.fullmatch(text):
            code = normalise_cost_code(text)
        else:
            aliases = {f"{entry.code} {label}".strip(): entry.code for entry in index.ordered
                       for label in (entry.description, entry.desc_zh) if label}
            code = aliases.get(text, "")
        if not code or code not in index.by_code:
            raise ValueError(f"cost_code_not_in_dictionary: {text}")
        if code not in codes:
            codes.append(code)
    return tuple(codes)


def suggest_supplier_codes(scope: str, index: CostCodeIndex) -> tuple[str, ...]:
    """Reuse contracting-scope rules, retaining identical-label alternatives."""
    text = _text(scope)
    if not text:
        return ()
    try:
        return parse_supplier_codes(text, index)
    except ValueError:
        pass
    codes = []
    for code, _description in recognize_contract_scope(text, index):
        entry = index.by_code[code]
        labels = {_text(label).casefold() for label in (entry.description, entry.desc_zh) if label}
        alternatives = [other.code for other in index.ordered
                        if other.level == entry.level and labels.intersection(
                            {_text(label).casefold() for label in (other.description, other.desc_zh) if label})]
        for candidate in alternatives or [code]:
            if candidate not in codes:
                codes.append(candidate)
    return tuple(codes)
