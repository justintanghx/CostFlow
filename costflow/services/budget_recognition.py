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
from typing import List, Tuple

from ..cost_code import CostCodeIndex
from .cost_code_utils import looks_like_cost_code, normalise_cost_code

# Minimum fuzzy ratio for a text match to be accepted (below this → blank).
FUZZY_THRESHOLD = 0.62

# 合同范围(R1)按这些分隔符切成多个子范围, 每段各识别一个 Cost Code。
_SCOPE_SPLIT_RE = re.compile(r"[,，、;；/\\\n\r\t|]+|\s{2,}|\+")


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
    # ② 描述匹配。流程Cost Code 单元格常是 "<原码> <英文描述>"(如 "006-1110 Framing Labor"),
    #    其原码格式可能与科目释义字典不一致(字典里是 06-11-0010), 致 ① 码匹配失败; 但英文
    #    描述往往与字典完全一致。故把**单元格文本(含描述)**与流程详情一起做模糊匹配 ——
    #    字典描述作为子串命中即得 0.9; 同分时偏好更长(更具体)的描述, 避免 "Framing" 抢过
    #    "Framing Labor"。这修复 owner 报障"流程视角很多明显能识别的 Cost Code 没识别出来"。
    text = _normalise_text(f"{cost_code_cell or ''} {detail_text or ''}")
    if text:
        best = None
        best_key = (0.0, 0)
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
                key = (score, len(cand))
                if key > best_key:
                    best_key = key
                    best = entry
        if best is not None and best_key[0] >= FUZZY_THRESHOLD:
            return (best.code, best.desc_zh, "suggested")
    return ("", "", "unmatched")


def recognize_contract_scope(
    scope_text, index: CostCodeIndex
) -> List[Tuple[str, str]]:
    """识别合同范围(R1)里涉及的**多个** Cost Code, 返回有序去重的 ``[(code, desc_zh), …]``。

    一份合同的「合同范围」常列多个子范围(如 "板式基础 人工, 板式基础 材料" 或
    "Framing Labor + Concrete")。按 :data:`_SCOPE_SPLIT_RE` 切成子段, 每段复用
    :func:`recognize_split_cost_code` 的 code-first→描述模糊 逻辑取一个码; 收集去重。
    整串切不出有效码时, 兜底对整串再识别一次。无任何命中 → 返回 ``[]``(此时合同台账仍
    按项目渲染空码行供用户手填)。"""
    if index is None:
        return []
    text = str(scope_text or "").strip()
    if not text:
        return []
    segments = [s.strip() for s in _SCOPE_SPLIT_RE.split(text) if s.strip()]
    out: List[Tuple[str, str]] = []
    seen: set = set()
    for seg in segments:
        code, desc, state = recognize_split_cost_code(seg, "", index)
        if code and state != "unmatched" and code not in seen:
            seen.add(code)
            out.append((code, desc))
    if not out:
        code, desc, state = recognize_split_cost_code(text, "", index)
        if code and state != "unmatched":
            out.append((code, desc))
    return out
