"""Dictionary-based Cost Code recognition for project-budget rows (Feature 2).

Pure functions (no Qt / no DB): given a budget row's raw Cost Code / Name /
Description cells and a :class:`CostCodeIndex`, return the matched
``(code, desc_zh)``. Owner-confirmed algorithm:

  ① if the Cost Code cell normalises to a dictionary code → use it (and append
     its 中文描述);
  ② else fuzzy text-match ``Name + Description`` against each dictionary entry's
     Description / 中文描述;
  ③ else blank — the user fills it via the col-0 dropdown.

The summary (汇总) row is excluded from recognition by the caller.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..cost_code import CostCodeIndex
from .cost_code_utils import looks_like_cost_code, normalise_cost_code

# Minimum fuzzy ratio for a text match to be accepted (below this → blank).
FUZZY_THRESHOLD = 0.62


def _normalise_text(value) -> str:
    """Lowercase, keep alnum + CJK, collapse runs of other chars to a space."""
    text = str(value or "").casefold()
    text = re.sub(r"[^0-9a-z一-鿿]+", " ", text)
    return " ".join(text.split())


def recognize_budget_row(
    cost_code_cell, name_cell, description_cell, index: CostCodeIndex
) -> tuple[str, str]:
    """Return ``(code, desc_zh)`` for a budget row, or ``("", "")`` if no match."""
    if index is None:
        return ("", "")
    # ① code-first
    raw = str(cost_code_cell or "").strip()
    if raw:
        entry = None
        norm = normalise_cost_code(raw)
        if looks_like_cost_code(norm):
            entry = index.get(norm)
        if entry is None:
            entry = index.get(raw)  # also peels "<code> <desc>" combined form
        if entry is not None:
            return (entry.code, entry.desc_zh)
    # ② fuzzy text on name + description
    text = _normalise_text(f"{name_cell or ''} {description_cell or ''}")
    if text:
        best = None
        best_score = 0.0
        for entry in index.ordered:
            if not entry.code:
                continue
            for candidate in (entry.description, entry.desc_zh):
                cand = _normalise_text(candidate)
                if not cand:
                    continue
                score = SequenceMatcher(None, text, cand).ratio()
                if cand in text or text in cand:
                    score = max(score, 0.9)
                if score > best_score:
                    best_score = score
                    best = entry
        if best is not None and best_score >= FUZZY_THRESHOLD:
            return (best.code, best.desc_zh)
    return ("", "")


def recognize_split_cost_code(
    cost_code_cell, detail_text, index: CostCodeIndex
) -> tuple[str, str, str]:
    """Recognize a flow split row's Cost Code (动态成本大改造 M1).

    Returns ``(code, desc_zh, state)`` where ``code`` is the bare canonical
    科目释义 code (the join key) and ``state`` mirrors the project-recognition
    states:
      * code-first — ``cost_code_cell`` normalises to a dict code → ``"confirmed"``;
      * else fuzzy text-match on ``detail_text`` (流程详情) → ``"suggested"``;
      * else → ``("", "", "unmatched")`` (the caller keeps the original code and
        marks the cell yellow, D3).
    """
    if index is None:
        return ("", "", "")
    raw = str(cost_code_cell or "").strip()
    if raw:
        entry = None
        norm = normalise_cost_code(raw)
        if looks_like_cost_code(norm):
            entry = index.get(norm)
        if entry is None:
            entry = index.get(raw)  # also peels "<code> <desc>" combined form
        if entry is not None:
            return (entry.code, entry.desc_zh, "confirmed")
    text = _normalise_text(detail_text)
    if text:
        best = None
        best_score = 0.0
        for entry in index.ordered:
            if not entry.code:
                continue
            for candidate in (entry.description, entry.desc_zh):
                cand = _normalise_text(candidate)
                if not cand:
                    continue
                score = SequenceMatcher(None, text, cand).ratio()
                if cand in text or text in cand:
                    score = max(score, 0.9)
                if score > best_score:
                    best_score = score
                    best = entry
        if best is not None and best_score >= FUZZY_THRESHOLD:
            return (best.code, best.desc_zh, "suggested")
    return ("", "", "unmatched")
