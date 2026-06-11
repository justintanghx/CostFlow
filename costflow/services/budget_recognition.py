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
    """Return ``(code, desc_zh)`` for a budget row, or ``("", "")`` if no match.

    ① code-first: 单元格码经规范化命中字典(或 "<code> <desc>" 组合形)。② 否则**借鉴流程视角的强
    识别** ``recognize_split_cost_code``(owner: 数字码不同但**描述相同/意思相同**也该匹配——如预算
    "Temp Fencing Materials"[01-56-0020] 应配字典 01-56-0011[Temp Fencing Materials])。强识别 =
    描述子串0.9 / 最长描述优先 / 释义兜底, 阈值足够高: 弱重叠(Administrative Requirements vs
    General Requirement)不会误配 → 留空。比旧的本地弱模糊更准, 且与流程识别口径一致。
    """
    if index is None:
        return ("", "")
    # ① code-first(单元格码命中字典)。
    raw = str(cost_code_cell or "").strip()
    if raw:
        norm = normalise_cost_code(raw)
        if looks_like_cost_code(norm):
            entry = index.get(norm)
            if entry is not None:
                return (entry.code, entry.desc_zh)
        entry = index.get(raw)  # also peels "<code> <desc>" combined form
        if entry is not None:
            return (entry.code, entry.desc_zh)
    # ② 借鉴流程视角强识别(描述/释义); 数字码不同但描述/意思相同 → 匹配, 弱重叠 → 留空。
    budget_text = f"{name_cell or ''} {description_cell or ''}"
    code, desc_zh, _state = recognize_split_cost_code(cost_code_cell, budget_text, index)
    # 防「释义兜底」把毫无词汇重叠的行也配上(如 Regulatory Requirements→Fire Suppression /
    # Project Management→General Requirement): 要求匹配到的字典英文描述与预算描述至少共享一个
    # ≥4 字母实词, 否则判不可靠 → 留空(准确优先, owner 反复强调宁缺毋滥别乱配)。
    if code:
        ent = index.get(code)
        cand_desc = getattr(ent, "description", "") if ent is not None else ""
        if not _share_significant_word(budget_text, cand_desc):
            return ("", "")
    return (code, desc_zh)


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
        for entry in (index.ordered if index is not None else []):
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

    性能根治: **记忆化**——一次重拆里同一 (原码, 详情) 文本大量重复(实测 ~2.3x), 结果缓存在
    index 上(字典重建即失效); 重活在 :func:`_recognize_split_impl`。
    """
    if index is None:
        return ("", "", "")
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


def _recognize_split_impl(
    cost_code_cell, detail_text, index: CostCodeIndex
) -> tuple[str, str, str]:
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
        # 性能根治: 用 SequenceMatcher 的廉价上界 quick_ratio/real_quick_ratio 先过滤——达不到
        # 接受阈值(0.62)的候选直接跳过昂贵的 ratio()(O(n²) find_longest_match)。**结果零变化**:
        # 被跳过的候选其 ratio ≤ quick_ratio < 0.62, 本就不可能被接受/成为最优。子串命中(score 取
        # max(ratio,0.9))仍照算 ratio 以保持原排序。候选/SM 由 _fuzzy_candidates 预计算复用。
        for entry, cand, sm in _fuzzy_candidates(index):
            is_sub = cand in text or text in cand
            try:
                sm.set_seq1(text)
                if not is_sub and (
                    sm.real_quick_ratio() < FUZZY_THRESHOLD
                    or sm.quick_ratio() < FUZZY_THRESHOLD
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
_COSTTYPE_TAIL = {"0010": ("labor", "labour"), "0020": ("material", "materials"),
                  "0030": ("subcontractor", "subcontractors", "subcontract")}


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


def recognize_contract_scope(
    scope_text, index: CostCodeIndex
) -> List[Tuple[str, str]]:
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
    "court way blvd inc llc company builders group purchase add adding get getting".split()
)
_EXPLAIN_MIN_SCORE = 4.0      # 最低加权重叠分(低于→不匹配)
_EXPLAIN_MARGIN = 1.4         # 最高分须 ≥ 次高分 × 此值(甩开第二名, 避免歧义错配)
_EXPLAIN_MIN_SHARED = 2       # 最少共享特征(单词/词组)数
_EXPLAIN_DESC_W = 1.6         # 短名特征权重
_EXPLAIN_SCOPE_W = 0.5        # 释义特征权重
_EXPLAIN_BIGRAM_W = 2.5       # 词组(bigram)特征权重倍数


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
        self.idf = {f: math.log(1 + n / c) for f, c in df.items()}
        self.inv: dict = {}
        for i, fs in enumerate(self.allf):
            for f in fs:
                self.inv.setdefault(f, []).append(i)

    def match(self, text):
        """返回最佳匹配的 CostCodeEntry 或 None(保守: 达不到阈值/甩不开第二名→None)。"""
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
                src = _EXPLAIN_DESC_W if f in self.dfeat[i] else _EXPLAIN_SCOPE_W
                scores[i] = scores.get(i, 0.0) + w * bg * src
        if not scores:
            return None
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        bi, bs = ranked[0]
        ss = ranked[1][1] if len(ranked) > 1 else 0.0
        if (
            bs >= _EXPLAIN_MIN_SCORE
            and bs >= _EXPLAIN_MARGIN * ss
            and len(feats & self.allf[bi]) >= _EXPLAIN_MIN_SHARED
        ):
            return self.entries[bi]
        return None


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
