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

import math
import re
from collections import deque
from difflib import SequenceMatcher
from functools import lru_cache
from typing import List, Tuple

try:
    from rapidfuzz import fuzz as _rf_fuzz
    from rapidfuzz import process as _rf_process
except ImportError:  # pragma: no cover - runtime dependency, conservative fallback
    _rf_fuzz = None
    _rf_process = None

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


def _ancestor_codes(code) -> List[str]:
    """该码的上级(祖先)码, **近→远**: ``12-30-0040`` → ``["12-30-0000", "12-00-0000"]``;
    ``03-30-0000`` → ``["03-00-0000"]``; 一级码 → ``[]``(无上级)。"""
    parts = str(code or "").split("-")
    if len(parts) != 3:
        return []
    a, b, c = parts
    out: List[str] = []
    if c != "0000" and b != "00":  # 三级 → 先它的二级父码
        out.append(f"{a}-{b}-0000")
    if not (b == "00" and c == "0000"):  # 非一级 → 再它的一级父码
        out.append(f"{a}-00-0000")
    return out


def _exact_name_index(index: CostCodeIndex) -> dict:
    """缓存在 index 上: 规范化字典名(description / desc_zh) → ``[entry, …]``。供「名称完全相等」查找
    (owner 2026-06-13: 编码数字+名称合体一一匹配)。字典重建→index 换新对象→缓存自动失效。"""
    cache = getattr(index, "_exact_name_idx", None)
    if cache is None:
        cache = {}
        for e in index.ordered if index is not None else []:
            if not e.code:
                continue
            for nm in (e.description, e.desc_zh):
                key = _normalise_text(nm)
                if key:
                    bucket = cache.setdefault(key, [])
                    if e not in bucket:
                        bucket.append(e)
        try:
            index._exact_name_idx = cache  # type: ignore[attr-defined]
        except Exception:
            pass
    return cache


def _pick_by_suffix(entries, explicit: str):
    """多个同名字典条目时按原码**后缀(末段)消歧**(owner 2026-06-13): 原码 01-54-0000(末段 0000)
    → 取末段 0000 那个(=section, 01-56-0000); 0010→labor / 0020→material 同理。无同后缀→退 0000→首个。"""
    suf = explicit.split("-")[-1] if explicit and explicit.count("-") == 2 else ""
    if suf:
        for e in entries:
            if str(e.code).split("-")[-1] == suf:
                return e
    for e in entries:
        if str(e.code).split("-")[-1] == "0000":
            return e
    return entries[0]


def recognize_budget_row(
    cost_code_cell, name_cell, description_cell, index: CostCodeIndex
) -> tuple[str, str]:
    """Return ``(code, desc_zh)`` for a budget row, or ``("", "")`` if no match.

    owner 2026-06-13 锁定(关闭"新增字典"渠道, 识别流程**永不改动字典**; 编码数字+名称合体匹配;
    第三验收批订正——「归并到一级分部」太笼统会埋掉具体匹配, 改成「先具体、后笼统」):
      ① **编码优先 + 编码/名称一致性**: 单元格码命中字典 → 若本行名称为空、或与该码字典名有实词重叠
         → 用它。编码在字典里但名称毫无实词重叠(可疑码/重码)→ 落 ② 按名称重定。组合形命中→用它。
      ② **名称完全相等**(取「项目名 item」**或**「描述 description」, 不同预算把名字放不同列, 如 S0054
         名字在 description 列): 规范化后完全等于某字典名 → 用之; 多个同名→按原码后缀消歧。精确名称
         最稳, 可放心跨分部(Stucco→07-24-0000 / Temp Fencing Materials→01-56-0011)。
      ③ **归并到「二级」上级码**(仅字典外合法码, code_first 空; 跳过通用一级分部 aa-00-0000): owner——
         三级是二级的延伸、强关系, **优先于模糊**, 防 Curb 32-17-0010 撞 "gutter" 误配 33-43, 应归自己
         的二级 32-17-0000。**但不归一级分部**(01-00-0000 General Requirements 太笼统会埋掉 ④ 的具体
         匹配, 一级归并降为 ⑥ 兜底)。Grading 31-22-0030→31-22-0000 同理。
      ④⑤ **专业名词模糊·两段式**(词级 IDF 释义匹配, 停用 Labor/Material/Subcontractor/Fee 等通用词):
         先 **同分部**(只在 explicit 分部内, SWPPP 01-57→01-21 都是 01), 再 **跨分部·名称包含护栏**
         (字典英文名实词须全在预算名称内, Stucco→07-24 放行 / Block Walls 只撞 "walls" 拒)。命中的成本
         类型叶子(…0010/0020/0030)若预算名没提该成本类型 → 升级到其 section(:func:`_costtype_to_section`,
         Floor Joists→06-11-0000 而非 Framing Labor)。**防呆**: 命中码不能是 explicit 的祖先。
      ⑥ **归并到一级分部**(非字典码、②③④⑤都没具体匹配时的兜底): Block Walls→04-00-0000 等。
      ⑦ **可疑码**(在字典里但名称对不上)且没更好的 → 退回原编码; 都不行 → ``("", "")``(黄, 手填)。
    """
    if index is None:
        return ("", "")
    raw = str(cost_code_cell or "").strip()
    explicit = ""
    code_first = None  # 编码命中字典的条目(可疑时留作 ⑦ 兜底)
    # ① 编码优先 + 编码/名称一致性。
    if raw:
        norm = normalise_cost_code(raw)
        if looks_like_cost_code(norm):
            explicit = norm
            entry = index.get(norm)
            if entry is not None:
                code_first = entry
                nm = str(name_cell or "")
                if (
                    not nm.strip()
                    or _share_significant_word(nm, getattr(entry, "description", ""))
                    or _share_significant_word(nm, getattr(entry, "desc_zh", ""))
                ):
                    return (entry.code, entry.desc_zh)  # 编码与名称一致 → 用码
                # else: 编码可疑(名称对不上)→ 落 ② 按名称重定
        if code_first is None:
            entry = index.get(raw)  # also peels "<code> <desc>" combined form
            if entry is not None:
                return (entry.code, entry.desc_zh)
    # ② 名称完全相等(精确): 取 item 或 description(名字可能在任一列)。Stucco/Temp Fencing 强命中。
    for nm_try in (name_cell, description_cell):
        exact = _exact_name_index(index).get(_normalise_text(nm_try)) if nm_try else None
        if exact:
            chosen = _pick_by_suffix(exact, explicit) if len(exact) > 1 else exact[0]
            if not (explicit and chosen.code in _ancestor_codes(explicit)):
                return (chosen.code, chosen.desc_zh)
    # ③ 归并到「二级」上级码(跳过通用一级分部 aa-00-0000; 一级归并降为 ⑥ 兜底)。
    if code_first is None:
        for anc in _ancestor_codes(explicit):
            if anc.endswith("-00-0000"):
                continue
            a = index.get(anc)
            if a is not None:
                return (a.code, a.desc_zh)
    # ④⑤ 专业名词模糊: 同分部 → 跨分部(名称包含护栏)。命中成本类型叶子按名升级 section。
    name_text = f"{name_cell or ''} {description_cell or ''}"
    div = explicit.split("-")[0] if explicit else None
    if code_first is None and name_text.strip():
        matcher = _explanation_matcher(index)
        for cross in (False, True):  # 先同分部, 再跨分部
            ent = matcher.match(
                name_text, allow_specific_single=True, division=div, cross_containment=cross
            )
            if ent is not None and not (explicit and ent.code in _ancestor_codes(explicit)):
                code = _costtype_to_section(ent.code, name_text, index)
                e2 = index.get(code)
                return (
                    code,
                    getattr(e2, "desc_zh", ent.desc_zh) if e2 is not None else ent.desc_zh,
                )
    # ⑥ 归并到一级分部(非字典码、无任何具体匹配时的兜底)。
    if code_first is None:
        for anc in _ancestor_codes(explicit):
            a = index.get(anc)
            if a is not None:
                return (a.code, a.desc_zh)
    # ⑦ 可疑码(在字典里但名称对不上)且没找到更好的 → 退回原编码(仍有效)。
    if code_first is not None:
        return (code_first.code, code_first.desc_zh)
    # 留空(黄, 用户手填)。
    return ("", "")


def _sig_words(s) -> set:
    """提取 ≥4 字母的英文实词(小写), 用于判断两段描述是否真有词汇重叠。"""
    return set(re.findall(r"[a-z]{4,}", str(s or "").lower()))


def _share_significant_word(a, b) -> bool:
    return bool(_sig_words(a) & _sig_words(b))


def _fuzzy_candidates(index: CostCodeIndex):
    """预计算并缓存在 index 上的模糊匹配候选: ``[(entry, 归一化候选文本, 复用的 SequenceMatcher),
    …]``。SequenceMatcher 以候选为 seq2 建一次(b2j 缓存), 每行只 set_seq1(流程文本) ——
    省掉「每行 × 每候选」重复归一化 + 重复建 b2j。字典重建(编辑/导入)→ index 换新对象 → 缓存自动
    失效。性能根治: recognize_split_cost_code 原本 554 次 SequenceMatcher/行 × 24k 行 = 88 分钟。"""
    cache = getattr(index, "_fuzzy_cands", None)
    if cache is None:
        cache = []
        for entry in index.ordered if index is not None else []:
            if not entry.code:
                continue
            for raw in (entry.description, entry.desc_zh):
                cand = _normalise_text(raw)
                if cand:
                    cache.append((entry, cand, SequenceMatcher(None, "", cand)))
        try:
            index._fuzzy_cands = cache  # type: ignore[attr-defined]
        except Exception:
            pass
    return cache


def _indel_superset_candidate(
    text: str,
    candidate: str,
    *,
    substring: bool | None = None,
) -> bool:
    """Reject only candidates that cannot reach the exact difflib threshold.

    RapidFuzz ``ratio`` is normalized Indel similarity: twice the longest
    common-subsequence length divided by the combined input length.  The sum of
    ``SequenceMatcher`` matching blocks is itself a common subsequence, so this
    is an upper bound on the established recognition score.  Literal
    substrings always remain eligible because the rule promotes them to 0.9.

    If RapidFuzz is unavailable, the conservative ``True`` fallback retains the
    original full scan instead of changing recognition.
    """
    is_substring = candidate in text or text in candidate if substring is None else bool(substring)
    if is_substring or _rf_fuzz is None:
        return True
    return bool(
        _rf_fuzz.ratio(
            text,
            candidate,
            score_cutoff=FUZZY_THRESHOLD * 100.0,
        )
    )


def _fuzzy_candidate_metadata(
    index: CostCodeIndex,
    candidates: list[tuple],
) -> tuple[tuple[str, ...], dict[int, tuple[int, ...]]]:
    texts = getattr(index, "_fuzzy_candidate_texts", None)
    by_length = getattr(index, "_fuzzy_candidate_indices_by_length", None)
    if texts is None or by_length is None:
        texts = tuple(item[1] for item in candidates)
        mutable: dict[int, list[int]] = {}
        for candidate_index, candidate in enumerate(texts):
            mutable.setdefault(len(candidate), []).append(candidate_index)
        by_length = {length: tuple(indices) for length, indices in mutable.items()}
        try:
            index._fuzzy_candidate_texts = texts  # type: ignore[attr-defined]
            index._fuzzy_candidate_indices_by_length = by_length  # type: ignore[attr-defined]
        except Exception:
            pass
    return texts, by_length


def _indel_superset_indices(
    text: str,
    candidates: tuple[str, ...] | list[str],
    *,
    indices_by_length: dict[int, tuple[int, ...]] | None = None,
) -> set[int] | None:
    """Return the safe candidate superset in one C-level RapidFuzz batch.

    ``None`` requests the original full scan when RapidFuzz is unavailable.
    Literal substring indices are added because their established score floor
    (0.9) intentionally overrides the ordinary fuzzy threshold.
    """
    if _rf_process is None or _rf_fuzz is None:
        return None
    text_length = len(text)
    if indices_by_length is None:
        length_eligible = [
            index
            for index, candidate in enumerate(candidates)
            if 2.0 * min(text_length, len(candidate)) / (text_length + len(candidate))
            >= FUZZY_THRESHOLD
        ]
    else:
        minimum_length = (31 * text_length + 68) // 69
        maximum_length = (69 * text_length) // 31
        length_eligible = [
            candidate_index
            for candidate_length in range(minimum_length, maximum_length + 1)
            for candidate_index in indices_by_length.get(candidate_length, ())
        ]
    narrowed = [candidates[index] for index in length_eligible]
    eligible = {
        length_eligible[int(index)]
        for _choice, _score, index in _rf_process.extract(
            text,
            narrowed,
            scorer=_rf_fuzz.ratio,
            score_cutoff=FUZZY_THRESHOLD * 100.0,
            limit=None,
        )
    }
    eligible.update(_contained_candidate_indices(text, tuple(candidates)))
    if len(text) <= max(map(len, candidates), default=0):
        eligible.update(
            index
            for index, candidate in enumerate(candidates)
            if len(text) <= len(candidate) and text in candidate
        )
    return eligible


@lru_cache(maxsize=16)
def _substring_automaton(
    candidates: tuple[str, ...],
) -> tuple[list[dict[str, int]], list[int], list[list[int]]]:
    transitions: list[dict[str, int]] = [{}]
    failure = [0]
    outputs: list[list[int]] = [[]]
    for candidate_index, candidate in enumerate(candidates):
        state = 0
        for character in candidate:
            next_state = transitions[state].get(character)
            if next_state is None:
                next_state = len(transitions)
                transitions[state][character] = next_state
                transitions.append({})
                failure.append(0)
                outputs.append([])
            state = next_state
        outputs[state].append(candidate_index)

    queue = deque(transitions[0].values())
    while queue:
        state = queue.popleft()
        for character, next_state in transitions[state].items():
            queue.append(next_state)
            fallback = failure[state]
            while fallback and character not in transitions[fallback]:
                fallback = failure[fallback]
            failure[next_state] = transitions[fallback].get(character, 0)
            outputs[next_state].extend(outputs[failure[next_state]])
    return transitions, failure, outputs


def _contained_candidate_indices(text: str, candidates: tuple[str, ...]) -> set[int]:
    transitions, failure, outputs = _substring_automaton(candidates)
    state = 0
    matches: set[int] = set()
    for character in text:
        while state and character not in transitions[state]:
            state = failure[state]
        state = transitions[state].get(character, 0)
        matches.update(outputs[state])
    return matches


def recognize_split_cost_code(
    cost_code_cell, detail_text, index: CostCodeIndex, *, expense_context=None
) -> tuple[str, str, str]:
    """Recognize a flow split row's Cost Code (动态成本大改造 M1).

    Returns ``(code, desc_zh, state)`` where ``code`` is the bare canonical
    科目释义 code (the join key) and ``state`` mirrors the project-recognition
    states:
      * code-first — ``cost_code_cell`` normalises to a dict code → ``"confirmed"``;
      * else fuzzy text-match on ``detail_text`` (流程详情) → ``"suggested"``;
      * else → ``("", "", "unmatched")`` (the caller keeps the original code and
        marks the cell yellow, D3).

    性能根治: **记忆化**——一次重拆里同一 (原码, 详情) 文本大量重复(实测 ~2.3x), 结果缓存在
    index 上(字典重建即失效); 重活在 :func:`_recognize_split_impl`。
    """
    if index is None:
        return ("", "", "")
    if expense_context is not None:
        from .cost_code_utils import _label, expense_control_code, source_has_code
        from .expense_subjects import excludes_expense_inference, expense_subject

        if not source_has_code(cost_code_cell) and _label(cost_code_cell) in {"", "na", "n a", "none", "not applicable"}:
            if excludes_expense_inference(detail_text, expense_context.get("reason"), expense_context.get("supplier")):
                return ("", "", "unmatched")
            candidate = expense_subject(detail_text, index, **expense_context)
            control = expense_control_code(expense_context.get("kinds", ()), detail_text, index)
            if control and candidate and candidate[:6] != control[:6]:
                return ("", "", "unmatched")
            if candidate or control:
                key = candidate if candidate and not candidate.endswith("-0000") else control or candidate
                return key, getattr(index.get(key), "desc_zh", ""), "suggested"
    memo = getattr(index, "_recog_split_memo", None)
    if memo is None:
        memo = {}
        try:
            index._recog_split_memo = memo  # type: ignore[attr-defined]
        except Exception:
            pass
    mkey = (str(cost_code_cell or ""), str(detail_text or ""))
    cached = memo.get(mkey)
    if cached is not None:
        return cached
    result = _recognize_split_impl(cost_code_cell, detail_text, index)
    memo[mkey] = result
    return result


def _expense_work_match(detail, index):
    """Use work evidence without matching incidental words in a merchant or address."""
    from .cost_code_utils import _flow_labels, _label

    labels = _flow_labels(index)
    matcher = _explanation_matcher(index)
    hits = set()
    for line in str(detail or "").splitlines():
        words = _label(line)
        if not words or re.search(r"\b(?:llc|inc|corp|warehouse|supply|supplier|pros|distributors?)\b", words):
            continue
        if re.search(r"\bor\b|[&+/]", line, re.I):
            continue
        clauses = re.split(r"\band\b", line, flags=re.I)
        match = matcher.match(line)
        if match and match.scope_en:
            # Accept a whole scope expressed as a list of related tasks only
            # when every clause is supported by the same dictionary entry.
            scope = _explain_feats(match.scope_en + " " + match.description)
            parts = [_explain_feats(part) for part in clauses]
            terms = {term for part in parts for term in part if " " not in term}
            terms -= {"one", "two", "three"}
            complete = (
                len(terms) >= 3 and terms <= scope
                and all(any(" " in term for term in part & scope) for part in parts)
            )
            parent = match.code.endswith("-0000")
            if parent and len(clauses) == 1 and len(terms) >= 3 and terms <= scope:
                complete = _label(match.description) in words.split()
            if complete and (parent or not any(
                other.code != match.code and other.code[:6] == match.code[:6]
                for other in index.ordered
            )):
                hits.add(match.code)
        if len(clauses) > 1:
            continue
        # A trade alone can establish its parent when the line names the
        # work explicitly. Do not infer a labor/material split.
        trade = re.fullmatch(
            r"(?:(?:purpose|for record only) )?(?:(?:repair|repair of|replace|install|installation of) )?"
            r"([a-z]{4,})(?: repair| replacement| installation| work| delivery| deposit)?", words)
        if trade:
            hits.update(labels.get(trade[1], ()))
        if match:
            shared = _explain_feats(line) & _explain_feats(match.scope_en + " " + match.description)
            if any(" " in feat for feat in shared) and not match.code.endswith(("-0010", "-0020", "-0030")):
                hits.add(match.code)
        # A distinctive object and an action in the same scope phrase,
        # e.g. the rented item and its rental. Generic fees alone do not count.
        for word, action in re.findall(r"\b([a-z]{5,}) (rental|disposal|removal)\b", words):
            owners = matcher.inv.get(word, ())
            if len(owners) == 1:
                owner = matcher.entries[owners[0]]
                if f" {word} {action} " in f" {_label(owner.scope_en)} ":
                    hits.add(owner.code)
    return index.get(next(iter(hits))) if len(hits) == 1 else None


def _recognize_split_impl(
    cost_code_cell, detail_text, index: CostCodeIndex
) -> tuple[str, str, str]:
    from .cost_code_utils import (
        _flow_labels,
        _label,
        _specific_labels,
        flow_dictionary_cost_code,
        mixed_expense_text,
        source_has_code,
    )
    if source_has_code(cost_code_cell):
        explicit = flow_dictionary_cost_code(cost_code_cell, index, detail_text)
        if not explicit:
            return ("", "", "unmatched")
        entry = index.get(explicit)
        return (explicit, getattr(entry, "desc_zh", ""), "confirmed")
    raw = str(cost_code_cell or "").strip()
    if _label(raw) in {"na", "n a", "none", "not applicable"}:
        raw = ""
    if not raw and (not _label(detail_text) or mixed_expense_text(detail_text)):
        return ("", "", "unmatched")
    if raw:
        entry = None
        norm = normalise_cost_code(raw)
        compact_code_only = bool(re.fullmatch(r"\d{3}\s*-\s*\d{4}", raw))
        if looks_like_cost_code(norm) and (raw == norm or compact_code_only):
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
    text = _normalise_text(f"{raw} {detail_text or ''}")
    phrases = _specific_labels(raw, index) or _specific_labels(detail_text, index)
    if len(phrases) > 1:
        return ("", "", "unmatched")
    if phrases:
        entry = index.get(phrases.pop())
        if not raw:
            label = re.escape(_label(entry.description))
            # One side of a combined trade is insufficient, even when the
            # other side uses a shorthand missing from the vocabulary.
            for line in str(detail_text or "").splitlines():
                normal = _label(re.sub(r"[&+/]", " and ", line))
                if re.search(rf"\b(?:{label} and|and {label})\b", normal):
                    return ("", "", "unmatched")
        return entry.code, entry.desc_zh, "suggested"
    if not raw:
        # Free-form work can mention a supplier, a product or several trades.
        # A spelling score alone cannot establish an expense category.
        subject = _label(detail_text)
        subject = re.sub(r"^(?:purpose|for record only) ", "", subject)
        subject = re.sub(r"(?: n a| na)$", "", subject)
        subject = re.sub(r" (?:works?|payment|deposit|downpayment)$", "", subject)
        exact = _flow_labels(index).get(subject, ())
        # A short trade label can still be a leaf in an older dictionary.
        # Its cost type must agree with the words immediately following it.
        if not exact and (trade := re.match(r"^([a-z]{4,}) (labor|material|subcontractor)\b", subject)):
            exact = {c for c in _flow_labels(index).get(trade[1], ())
                     if trade[2] in _COSTTYPE_TAIL.get(c[-4:], ())}
        if len(exact) == 1:
            entry = index.get(next(iter(exact)))
            return entry.code, entry.desc_zh, "suggested"
        if not exact and (entry := _expense_work_match(detail_text, index)):
            return entry.code, entry.desc_zh, "suggested"
        return ("", "", "unmatched")
    if text:
        best = None
        best_key = (0.0, 0)
        # 性能根治: 用 SequenceMatcher 的廉价上界 quick_ratio/real_quick_ratio 先过滤——达不到
        # 接受阈值(0.62)的候选直接跳过昂贵的 ratio()(O(n²) find_longest_match)。**结果零变化**:
        # 被跳过的候选其 ratio ≤ quick_ratio < 0.62, 本就不可能被接受/成为最优。子串命中(score 取
        # max(ratio,0.9))仍照算 ratio 以保持原排序。候选/SM 由 _fuzzy_candidates 预计算复用。
        candidates = _fuzzy_candidates(index)
        candidate_texts, indices_by_length = _fuzzy_candidate_metadata(index, candidates)
        eligible = _indel_superset_indices(
            text,
            candidate_texts,
            indices_by_length=indices_by_length,
        )
        for candidate_index, (entry, cand, sm) in enumerate(candidates):
            is_sub = (f" {cand} " in f" {text} " or
                      (bool(raw) and len(text) >= 5 and f" {text} " in f" {cand} "))
            if eligible is not None and candidate_index not in eligible:
                continue
            try:
                sm.set_seq1(text)
                if not is_sub and (
                    sm.real_quick_ratio() < FUZZY_THRESHOLD or sm.quick_ratio() < FUZZY_THRESHOLD
                ):
                    continue
                score = sm.ratio()
                if is_sub and score < 0.9:
                    score = 0.9
            except (IndexError, ValueError, RecursionError):
                # difflib(Py3.14)对个别输入会内部崩(共享 SM 复用边角, item18 拍照崩源)。退化:
                # 子串命中仍给 0.9, 否则跳过该候选——绝不让识别/拍照因 difflib 边角而崩(识别不崩铁律)。
                if not is_sub:
                    continue
                score = 0.9
            key = (score, len(cand))
            if key > best_key:
                best_key = key
                best = entry
        if best is not None and best_key[0] >= FUZZY_THRESHOLD:
            return (best.code, best.desc_zh, "suggested")
    # ③ 释义兜底(owner: 根据科目释义中英文释义理解流程描述再匹配)。仅在 ①②都识别不出时, 用关键词
    #    /词组加权重叠保守补一个码 —— 短名权重高于释义、词组高于单词、必须明显甩开第二名, 避免错配
    #    污染财务(准确优先, 宁缺毋滥; 漏的交 AI 兜底/用户手填)。状态仍是 suggested(黄底待复核)。
    ent = _explanation_matcher(index).match(f"{cost_code_cell or ''} {detail_text or ''}")
    if ent is not None:
        return (ent.code, ent.desc_zh, "suggested")
    return ("", "", "unmatched")


# 成本类型叶子码尾段(owner 口径: 0010=人工/0020=材料/0030=分包)→ 对应英文成本类型词。
_COSTTYPE_TAIL = {
    "0010": ("labor", "labour"),
    "0020": ("material", "materials"),
    "0030": ("subcontractor", "subcontractors", "subcontract"),
}


def _costtype_leaf_mismatch(code: str, seg_text: str) -> bool:
    """合同范围段配到「成本类型叶子」(…人工/材料/分包, 尾段 0010/0020/0030)但**段本身没提**该成本
    类型 → 判错配(owner: 合同含人工+材料, 应配工种/section 级码, 不该掉进某成本类型叶子,
    如 "Mechanical / HVAC" 配到 "Mechanical Labor")。段里明说 labor/material 才允许配对应叶子。"""
    parts = str(code or "").split("-")
    if len(parts) != 3 or parts[2] not in _COSTTYPE_TAIL:
        return False
    low = str(seg_text or "").lower()
    return not any(w in low for w in _COSTTYPE_TAIL[parts[2]])


def _refine_contract_code(code: str, seg_text: str, index: CostCodeIndex) -> str:
    """成本类型叶子错配 → **升级到其 section 父码**(字典有且与段仍词汇重叠), 否则原样保留(总比留空
    好)。owner: 合同含人工+材料应落工种/section 级码, 不该是某成本类型叶子(如 Mechanical Labor)。"""
    if not _costtype_leaf_mismatch(code, seg_text):
        return code
    parts = str(code or "").split("-")
    section = f"{parts[0]}-{parts[1]}-0000"
    ent = index.get(section)
    if ent is not None and _share_significant_word(seg_text, getattr(ent, "description", "")):
        return section
    return code


def _costtype_to_section(code: str, name_text: str, index: CostCodeIndex) -> str:
    """预算识别用: 模糊命中了成本类型叶子(…0010人工/0020材料/0030分包)但预算名称里**没提**该成本
    类型 → 升级到它**自己的** section 父码(同工种、字典有即用)。与 :func:`_refine_contract_code`
    的区别: section 是命中叶子的亲父码, 同工种**无条件**升级(不要求词汇重叠), 故 Floor Joists 撞到
    "Framing Labor" 06-11-0010 → 升级 06-11-0000 Framing(预算名没说 Labor)。预算名明说 Labor/
    Material 的(Metal Fabrications Labor)→ 不算错配 → 保留叶子 05-50-0010。"""
    if not _costtype_leaf_mismatch(code, name_text):
        return code
    parts = str(code or "").split("-")
    section = f"{parts[0]}-{parts[1]}-0000"
    return section if index.get(section) is not None else code


def recognize_contract_scope(scope_text, index: CostCodeIndex) -> List[Tuple[str, str]]:
    """识别合同范围(R1)里涉及的**多个** Cost Code, 返回有序去重的 ``[(code, desc_zh), …]``。

    一份合同的「合同范围」常列多个子范围(如 "板式基础 人工, 板式基础 材料" 或
    "Framing Labor + Concrete")。按 :data:`_SCOPE_SPLIT_RE` 切成子段, 每段复用
    :func:`recognize_split_cost_code` 的 code-first→描述模糊 逻辑取一个码; 收集去重。

    **两道合同专用护栏**(owner 验收: Plastering→Planting / Mechanical→Mechanical Labor 等错配):
    ① 词汇重叠——匹配到的字典英文描述须与范围段至少共享一个 ≥4 字母实词, 否则丢弃(纯字形相近的
       Plastering↔Planting / Water Main↔EV Charger 不再误配); ② 成本类型叶子防误——范围段没明说
       人工/材料/分包却配到 …Labor/Material/Subcontractor 叶子时丢弃(合同含人工+材料, 应落工种级码)。
    整串切不出有效码时, 兜底对整串再识别一次。无任何命中 → 返回 ``[]``(合同台账渲空码行供手填)。"""
    if index is None:
        return []
    if isinstance(scope_text, (list, tuple)):
        return list(dict.fromkeys(hit for item in scope_text
                                 for hit in recognize_contract_scope(item, index)))
    if isinstance(scope_text, dict):
        for key in ("code", "value", "text", "name"):
            if key in scope_text:
                return recognize_contract_scope(scope_text[key], index)
        return []
    from .cost_code_utils import exact_cost_code_entry, source_cost_code_items, source_has_code
    if source_has_code(scope_text):
        return [(code, getattr(exact_cost_code_entry(code, index), "desc_zh", ""))
                for code in dict.fromkeys(source_cost_code_items(scope_text))
                if exact_cost_code_entry(code, index) is not None]
    text = str(scope_text or "").strip()
    if not text:
        return []

    def _resolve(seg):
        """段 → (code, desc_zh) 或 None。护栏①词汇重叠(否则丢弃); 护栏②成本类型叶子升级到 section。"""
        code, desc, state = recognize_split_cost_code(seg, "", index)
        if not code or state == "unmatched":
            return None
        ent = index.get(code)
        if not _share_significant_word(seg, getattr(ent, "description", "") if ent else ""):
            return None  # 护栏①: 纯字形相近(Plastering↔Planting)无实词重叠 → 丢弃
        code = _refine_contract_code(code, seg, index)  # 护栏②: 成本类型叶子 → 升级 section
        ent = index.get(code)
        return (code, getattr(ent, "desc_zh", desc) if ent is not None else desc)

    segments = [s.strip() for s in _SCOPE_SPLIT_RE.split(text) if s.strip()]
    out: List[Tuple[str, str]] = []
    seen: set = set()
    for seg in segments:
        hit = _resolve(seg)
        if hit and hit[0] not in seen:
            seen.add(hit[0])
            out.append(hit)
    if not out:
        hit = _resolve(text)
        if hit:
            out.append(hit)
    return out


# ---------------------------------------------------------------------------
# 合同口径(owner 2026-06-20): 合同 → 识别**末端叶子码**。
#   范围(scope_cost_code / 合同名)定一二级; 承包方式定三级(0010人工/0020材料/0030分包商)。
# ---------------------------------------------------------------------------

# 承包方式关键词(自由文本, 英文 + 中文 + 同义)。owner: 用户可能写 "Labor and Materials"/
# "only labor Not included materials"/"subcontractors"/"包工包料"/"清包工" 等, 须鲁棒分类。
_METHOD_SUB = (
    "subcontract",
    "sub-contract",
    "sub contract",
    "分包",
    "包工包料",
    "总包",
    "turnkey",
    "turn-key",
)
_METHOD_LABOR = ("labor", "labour", "人工", "清包工", "包清工", "清包", "工费", "劳务")
_METHOD_MATERIAL = ("material", "材料", "供料", "甲供材")
# 否定(该成本类型**不含**, 故剥离): "Labor only Not included materials"/"不含材料"/"甲供材(料)"…
_METHOD_NEG_MATERIAL = (
    "not include material",
    "not included material",
    "no material",
    "without material",
    "excl material",
    "exclude material",
    "不含材料",
    "材料另计",
    "材料不含",
    "甲供材",
    "甲供材料",
    "甲供料",
)
_METHOD_NEG_LABOR = (
    "not include labor",
    "not included labor",
    "no labor",
    "without labor",
    "excl labor",
    "不含人工",
    "人工另计",
    "甲供工",
)


def classify_contracting_method(method_text) -> str:
    """承包方式(自由文本) → 三级叶子尾段 ``"0010"``(人工)/``"0020"``(材料)/``"0030"``(分包商)。

    owner 2026-06-20 规则: 含「分包/subcontract/包工包料」→ 0030; 人工+材料都含且未否定 → 0030
    (包工包料=分包商); 只人工 / 材料被否定 → 0010; 只材料 / 人工被否定 → 0020; 缺省/识别不出
    (空/Consultant/Rental…) → 0030。英文/中文/同义/否定均覆盖, 识别不准的由 owner 在台账校。"""
    t = str(method_text or "").casefold()
    if not t.strip():
        return "0030"
    if any(k in t for k in _METHOD_SUB):
        return "0030"
    has_labor = any(k in t for k in _METHOD_LABOR)
    has_material = any(k in t for k in _METHOD_MATERIAL)
    if any(k in t for k in _METHOD_NEG_MATERIAL):
        has_material = False
    if any(k in t for k in _METHOD_NEG_LABOR):
        has_labor = False
    if has_labor and has_material:
        return "0030"  # 包工包料 = 分包商
    if has_labor:
        return "0010"
    if has_material:
        return "0020"
    return "0030"  # 缺省 → 分包商(owner 确认)


def recognize_contract_leaf_code(
    scope_cost_code, contracting_method, contract_name, index: CostCodeIndex
) -> Tuple[str, str]:
    """Resolve only the entered dictionary code; preserve unknown/blank as unclassified.

    Contract names and contracting methods do not supply or change allocation
    codes. A real dictionary parent may own its explicitly allocated amount.
    """
    from costflow.services.cost_code_utils import dictionary_cost_code

    code = dictionary_cost_code(scope_cost_code, index)
    entry = index.get(code) if code else None
    return (code, getattr(entry, "desc_zh", "") or "") if entry is not None else ("", "")


# ---------------------------------------------------------------------------
# ③ 释义匹配器(owner: 用科目释义中英文释义理解流程描述 → Cost Code, 保守高精度)
# ---------------------------------------------------------------------------
# 停用词: 通用英文 + 高频建筑/记账词(work/material/total/payment…)+ 地址/月份/公司后缀, 避免它们
# 主导匹配。短名(description/desc_zh)权重 > 释义(scope_en/scope_zh); 词组(bigram)权重 > 单词。
_EXPLAIN_STOP = frozenset(
    "the for and of to a an in on at with within into onto including include includes "
    "associated related cost costs labor labour material materials work works working fee "
    "fees other misc miscellaneous installation install installed installing removal remove "
    "removing etc per by from as or is are was were be been this that these those any all "
    "such use used using provide provides will only payment invoice total project construction "
    "service services new various general site offsite onsite ave avenue road street drive lane "
    "court way blvd inc llc company builders group purchase add adding get getting "
    # 成本类型通用后缀词(owner 2026-06-13: 不可拿这些通用词撞匹配, 否则 Grading Subcontractor →
    # Framing Subcontractor 这种纯靠 "subcontractor" 撞上的乱配; 必须按"具体专有名词"匹配)。
    "subcontractor subcontractors subcontract subcontracted sub allowance allowances "
    "supply supplies equipment rental rentals".split()
)
_EXPLAIN_MIN_SCORE = 4.0  # 最低加权重叠分(低于→不匹配)
_EXPLAIN_MARGIN = 1.4  # 最高分须 ≥ 次高分 × 此值(甩开第二名, 避免歧义错配)
_EXPLAIN_MIN_SHARED = 2  # 最少共享特征(单词/词组)数
_EXPLAIN_SPECIFIC_DF = 2  # 「高度专属词」阈值: 在字典里出现 ≤ 此数个条目的词(如 Stucco)算专属
_EXPLAIN_DESC_W = 1.6  # 短名特征权重
_EXPLAIN_SCOPE_W = 0.5  # 释义特征权重
_EXPLAIN_BIGRAM_W = 2.5  # 词组(bigram)特征权重倍数


def _explain_feats(text) -> set:
    """文本 → 特征集 = 单词(≥3字母、非停用词)∪ 相邻单词词组(bigram)。"""
    ws = [
        w
        for w in re.findall(r"[a-z]+", str(text or "").casefold())
        if len(w) >= 3 and w not in _EXPLAIN_STOP
    ]
    feats = set(ws)
    for a, b in zip(ws, ws[1:]):
        feats.add(f"{a} {b}")
    return feats


class _ExplanationMatcher:
    """从科目释义字典构建一次(按 IDF 加权关键词/词组), 把流程描述保守匹配到一个 Cost Code。"""

    def __init__(self, index: CostCodeIndex):
        ents = [e for e in (index.ordered if index is not None else []) if e.code]
        self.entries = ents
        self.dfeat = [_explain_feats(f"{e.description} {e.desc_zh}") for e in ents]
        sfeat = [_explain_feats(f"{e.scope_en} {e.scope_zh}") for e in ents]
        self.allf = [self.dfeat[i] | sfeat[i] for i in range(len(ents))]
        df: dict = {}
        for fs in self.allf:
            for f in fs:
                df[f] = df.get(f, 0) + 1
        n = max(1, len(ents))
        self.df = df  # 词→出现在多少个字典条目(含释义), 供 idf 加权
        # 名称专属度: 词只在多少个条目的「短名(description/desc_zh)」里出现。Stucco 出现在 3 个条目的
        # 释义里、但只是 1 个条目(07-24-0000)的**名字** → 按名称算它「几乎唯一」, 可单词跨分部匹配。
        ndf: dict = {}
        for fs in self.dfeat:
            for f in fs:
                ndf[f] = ndf.get(f, 0) + 1
        self.ndf = ndf
        self.idf = {f: math.log(1 + n / c) for f, c in df.items()}
        self.inv: dict = {}
        for i, fs in enumerate(self.allf):
            for f in fs:
                self.inv.setdefault(f, []).append(i)

    def match(
        self,
        text,
        allow_specific_single: bool = False,
        division=None,
        cross_containment: bool = False,
    ):
        """返回最佳匹配的 CostCodeEntry 或 None(保守: 达不到阈值/甩不开第二名→None)。

        ``allow_specific_single`` (owner 2026-06-13, 预算识别用): 默认要 ≥2 个共享特征才匹配; 开启后,
        若**仅 1 个共享特征但它是「高度专属词」**(在字典里出现 ≤ ``_EXPLAIN_SPECIFIC_DF`` 个条目、几乎
        唯一、无歧义, 如 Stucco)且仍甩开第二名 → 也接(让 Stucco 09-24-0000 跨分部认成 07-24-0000)。
        安全护栏: 词不唯一/有歧义(df 偏大)就不接, 防 100 项目导入时乱跳分部。流程识别不传此参→维持 ≥2。

        ``division`` + ``cross_containment`` (owner 2026-06-13 第三验收批, 预算识别两段式):
          * ``division`` 非空 **且 cross_containment=False** → 「同分部」模式: 只在该分部(码首段)内
            选候选(SWPPP 01-57→01-21, 都是 01; Block Walls 04-22 不会跳到 08)。
          * ``cross_containment=True`` → 「跨分部·名称包含护栏」模式: 不限分部, 但命中码若**跨出**
            ``division``, 要求其字典英文名的实词**全部**出现在 ``text`` 里(预算确在命名同一物, 至多多
            一个成本类型词)。Stucco(字典名仅 "Stucco")⊆ "Stucco Labor" → 放行; Block Walls 只撞
            "walls" 而 "Curtain Walls" 还有 entrances/storefronts → 名称未被包含 → 拒。
        两参都不传(默认)→ 流程识别原行为不变。
        """
        feats = _explain_feats(text)
        if not feats:
            return None
        scores: dict = {}
        for f in feats:
            w = self.idf.get(f)
            if w is None:
                continue
            bg = _EXPLAIN_BIGRAM_W if " " in f else 1.0
            for i in self.inv.get(f, ()):
                # 同分部模式: 只在 explicit 所在分部内候选(防跨分部乱配, 跨分部走 cross_containment)。
                if (
                    division is not None
                    and not cross_containment
                    and str(self.entries[i].code).split("-")[0] != division
                ):
                    continue
                src = _EXPLAIN_DESC_W if f in self.dfeat[i] else _EXPLAIN_SCOPE_W
                scores[i] = scores.get(i, 0.0) + w * bg * src
        if not scores:
            return None
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        bi, bs = ranked[0]
        ss = ranked[1][1] if len(ranked) > 1 else 0.0
        if bs < _EXPLAIN_MIN_SCORE or bs < _EXPLAIN_MARGIN * ss:
            return None
        shared = feats & self.allf[bi]
        # 单个高度专属词匹配(护栏: 共享词须是命中条目的**名字**、且按名称几乎唯一无歧义)。
        ok = len(shared) >= _EXPLAIN_MIN_SHARED or (
            allow_specific_single
            and shared
            and all(
                f in self.dfeat[bi] and self.ndf.get(f, 99) <= _EXPLAIN_SPECIFIC_DF for f in shared
            )
        )
        if not ok:
            return None
        # 跨分部·名称包含护栏: 命中码跨出 explicit 分部时, 字典英文名实词须全在预算名称内。
        if (
            cross_containment
            and division is not None
            and str(self.entries[bi].code).split("-")[0] != division
        ):
            nmw = _sig_words(self.entries[bi].description)
            if not nmw or not (nmw <= _sig_words(text)):
                return None
        return self.entries[bi]


def _explanation_matcher(index: CostCodeIndex) -> "_ExplanationMatcher":
    """惰性构建并缓存在 index 上(字典变更→index 重建→缓存自动刷新)。"""
    if index is None:
        return _ExplanationMatcher(None)  # type: ignore[arg-type]
    m = getattr(index, "_explain_matcher", None)
    if m is None:
        m = _ExplanationMatcher(index)
        try:
            index._explain_matcher = m  # type: ignore[attr-defined]
        except Exception:
            pass
    return m
