"""Classify a payment row's amount split (item 1.⑭).

拆分金额依据 column shows just THREE user-facing categories:

    分析计算拆分 -- 任何由代码分析/计算得到的拆分 (合并原 计算/比例/按流程 三种内部算法)
    平均拆分    -- 源数据给不出每项目工天/金额 → 总额 ÷ 项目数 (标红待确认)
    人工拆分    -- 用户手动修改了该单元格

Internally we still distinguish the three "分析计算" sub-algorithms for clarity
(calc/ratio/flow) but they all DISPLAY as "分析计算拆分".

Example inputs (from item 1.⑭):

    "南加高师傅2月工资\n214 11天\n306 9天\n1500 2天\n139 0.5天\n779 0.5天\n合计23天，每天300\n合计：6900\n国内发工资"
    "Salary  $350x13 days=$4,550\n2 days at 1500|11 days at 2970"
    "Salary $330x14 Days\n4 days at 2970|9 days at 10341|0.5 day at 2475|0.5 day at 1381"
    "Dat Kim labor 1 - 16 March 8 days *27.50\n10050 N Foothill Office - 13 Hours|1274 Vine ADU SJ - 8 Hours|214 Sequoia - 16 Hours|2469 Richard  - 8 Hours|536 Sandhill  - 16 Hours"

All return one entry per project token (in the order the user gave).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

# Basis labels (Chinese, displayed verbatim in the 拆分金额依据 column). 用户视角
# 只分 3 类：CALC/RATIO/FLOW 都属"分析计算拆分"(代码算出来的)，故共用同一显示值。
BASIS_CALC = "分析计算拆分"
BASIS_RATIO = "分析计算拆分"
BASIS_FLOW = "分析计算拆分"
BASIS_AVERAGE = "平均拆分"
BASIS_MANUAL = "人工拆分"
# AI 读零售小票按工种把一票拆成多个 Cost Code(税费已按比例摊入各码)。用户须复核。
BASIS_RECEIPT = "小票拆分"


@dataclass
class AmountSplit:
    project: str
    amount: float
    basis: str
    note: str = ""

    def as_money(self) -> str:
        return f"{self.amount:,.2f}"


_CENT = Decimal("0.01")


def _assign_cent_residual(
    rows: list[AmountSplit],
    total: float,
) -> list[AmountSplit]:
    """Keep calculated allocations currency-exact without changing their basis."""
    if not rows:
        return rows
    target = Decimal(str(total or 0)).quantize(_CENT, rounding=ROUND_HALF_EVEN)
    allocated = sum(
        (
            Decimal(str(row.amount or 0)).quantize(
                _CENT,
                rounding=ROUND_HALF_EVEN,
            )
            for row in rows
        ),
        Decimal(),
    )
    residual = target - allocated
    if residual:
        residual_cents = int(residual / _CENT)
        step = _CENT if residual_cents > 0 else -_CENT
        for offset in range(abs(residual_cents)):
            index = len(rows) - 1 - (offset % len(rows))
            rows[index].amount = float(
                (
                    Decimal(str(rows[index].amount or 0)) + step
                ).quantize(_CENT, rounding=ROUND_HALF_EVEN)
            )
    return rows


# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

_NUM = r"[\d,]+(?:\.\d+)?"

# "$350 x 13 days = $4,550" or "350x13 days" - rate × days [ = amount ]
RE_RATE_X_DAYS_EQ = re.compile(
    rf"\$?\s*(?P<rate>{_NUM})\s*[xX×*]\s*(?P<days>{_NUM})\s*(?:Days?|days?|D|d)\b"
    rf"(?:\s*=\s*\$?\s*(?P<amount>{_NUM}))?",
    re.IGNORECASE,
)

# "2 days at 1500" / "0.5 day at 2475"
RE_DAYS_AT_RATE = re.compile(
    rf"(?P<days>{_NUM})\s*(?:Days?|days?|D|d)\s*at\s*\$?\s*(?P<rate>{_NUM})",
    re.IGNORECASE,
)

# "13 Hours" with implicit per-hour rate from preamble (e.g. "*27.50")
RE_HOURS_ONLY = re.compile(
    rf"(?P<hours>{_NUM})\s*(?:Hours?|hours?|hrs?|H|h)\b",
    re.IGNORECASE,
)

# Chinese: "214 11天" or "1500 2天" -- key followed by days
RE_CN_KEY_DAYS = re.compile(
    rf"(?P<key>\S+?)\s+(?P<days>{_NUM})\s*天"
)

# Chinese unit-price hint: "每天300" or "每天 300"
RE_CN_DAILY_RATE = re.compile(rf"每天\s*(?P<rate>{_NUM})")

# Generic "<project label> - <amount> Hours" segment
RE_SEG_LABEL_VALUE = re.compile(
    rf"^(?P<label>.+?)\s*[-\u2014]\s*(?P<num>{_NUM})\s*(?P<unit>Hours?|Days?|hrs?|days?|h|H|d|D)?\s*$",
    re.IGNORECASE,
)

# Explicit project allocation fragments, e.g.
# "1049 $1400+280 yerbua $1400 +1377 $525 + 2970 $175".
_PROJECT_AMOUNT_LOOKAHEAD = 48

# 工时换算 (owner-confirmed): 8 小时 = 1 工天。
WORKDAY_HOURS = 8.0

# 一段里"<数字><单位>"的工天/工时；只数紧跟单位的数字，裸项目门牌号(如 "1585")无单位不计。
_RE_DAY_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*(?:个工作日|工作日|days?|天)", re.IGNORECASE)
_RE_HOUR_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|小时|h)\b", re.IGNORECASE)
_RE_MIN_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|min|分钟)\b", re.IGNORECASE)
_RE_HALF_DAY = re.compile(r"half\s+day|半天", re.IGNORECASE)
# 汇总/费率行(合计/Total/每天…)，不是某个项目的工天，解析时跳过。
_RE_SUMMARY_LINE = re.compile(
    r"合计|总计|小计|共计|subtotal|\btotal\b|每天|每小时|per\s+(?:day|hour)", re.IGNORECASE
)


def _combined_day_weight(seg: str) -> Optional[float]:
    """该段的工天合计 = 天 + 工时/8 + 分钟/(8*60)，half day/半天 计 0.5。

    把"3 days 1h"正确合并为 3.125 天 (旧代码只抓到 "1h"→1，导致按 1 分配金额而出错)。
    无任何工天/工时单位时返回 None，交给下游(显式金额/平均)处理。
    """
    body = _RE_HALF_DAY.sub(" ", seg)
    days = 0.0
    found = False
    if _RE_HALF_DAY.search(seg):
        days += 0.5
        found = True
    for m in _RE_DAY_QTY.finditer(body):
        days += float(m.group(1))
        found = True
    for m in _RE_HOUR_QTY.finditer(body):
        days += float(m.group(1)) / WORKDAY_HOURS
        found = True
    for m in _RE_MIN_QTY.finditer(body):
        days += float(m.group(1)) / (WORKDAY_HOURS * 60.0)
        found = True
    return days if found else None


def _to_float(s: str) -> float:
    if s is None:
        return 0.0
    s = str(s).replace(",", "").replace("$", "").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0


def _parse_total(text: str) -> float:
    """Try to extract a total amount from header text like "$4,550" or "合计：6900"."""
    text = text or ""
    m = re.search(rf"\bTotal\s*[:=]?\s*\$?\s*(?P<a>{_NUM})", text, re.IGNORECASE)
    if m:
        return _to_float(m.group("a"))
    m = re.search(rf"\$\s*(?P<a>{_NUM})\b", text)
    if m:
        return _to_float(m.group("a"))
    m = re.search(rf"合计[：:]\s*(?P<a>{_NUM})", text)
    if m:
        return _to_float(m.group("a"))
    return 0.0


@lru_cache(maxsize=8_192)
def _project_alias_tuple(project: str) -> tuple[str, ...]:
    """Return stable aliases for matching a project token inside free text.

    Project cells usually contain full names ("1049 Woodland"), while flow
    details often use just the leading door number ("1049 $1400").  Prefer the
    full token, then its first numeric id, while keeping order deterministic.
    """
    aliases: List[str] = []
    token = (project or "").strip()
    if token:
        aliases.append(token)
    m = re.search(r"\d{2,}", token)
    if m:
        aliases.append(m.group(0))
    return tuple(dict.fromkeys(a for a in aliases if a))


def _project_aliases(project: str) -> List[str]:
    return list(_project_alias_tuple(project))


@lru_cache(maxsize=8_192)
def _project_amount_pattern(aliases: tuple[str, ...]) -> re.Pattern[str]:
    alias_pattern = "|".join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True))
    return re.compile(
        rf"(?<![A-Za-z0-9])(?:{alias_pattern})(?![A-Za-z0-9])"
        rf"(?P<gap>[^\r\n|$]{{0,{_PROJECT_AMOUNT_LOOKAHEAD}}}?)"
        rf"\$\s*(?P<amount>{_NUM})",
        re.IGNORECASE,
    )


@lru_cache(maxsize=8_192)
def _project_alias_boundary_pattern(alias: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])",
        re.IGNORECASE,
    )


def _explicit_project_amounts(details: str, project_tokens: Sequence[str]) -> Optional[List[AmountSplit]]:
    """Parse details that already list project amounts and sum repeats.

    This handles multi-person labor details where each person has their own
    total followed by per-project amounts.  The person total must not be used;
    only amounts immediately following known project aliases are aggregated.
    """
    text = details or ""
    if not text or not project_tokens:
        return None

    totals: Dict[int, float] = {i: 0.0 for i in range(len(project_tokens))}
    hits: Dict[int, int] = {i: 0 for i in range(len(project_tokens))}

    for i, project in enumerate(project_tokens):
        aliases = _project_aliases(project)
        if not aliases:
            continue

        pattern = _project_amount_pattern(tuple(aliases))
        for match in pattern.finditer(text):
            gap = match.group("gap") or ""
            # If another known project id appears before the amount, this match
            # has crossed into the next allocation fragment; skip it.
            if _contains_other_project_alias(gap, project_tokens, i):
                continue
            amount = _to_float(match.group("amount"))
            if amount > 0:
                totals[i] += amount
                hits[i] += 1

    if not all(hits.values()):
        return None

    return [
        AmountSplit(project=project_tokens[i], amount=round(totals[i], 2), basis=BASIS_CALC)
        for i in range(len(project_tokens))
    ]


def _contains_other_project_alias(text: str, project_tokens: Sequence[str], current_index: int) -> bool:
    for j, project in enumerate(project_tokens):
        if j == current_index:
            continue
        for alias in _project_aliases(project):
            if _project_alias_boundary_pattern(alias).search(text):
                return True
    return False


# ---------------------------------------------------------------------------
# Segment parsing
# ---------------------------------------------------------------------------

def _split_segments(details: str) -> List[str]:
    """Break details into per-project segments.

    Strategy:
      * Prefer ``|`` (the user's explicit per-project delimiter).
      * Otherwise newline-separated.
    """
    text = (details or "").strip()
    if not text:
        return []
    if "|" in text:
        # Use only the segment line that contains |, since headers may exist
        candidates = [seg.strip() for seg in text.split("|") if seg.strip()]
        if len(candidates) >= 2:
            return candidates
    lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
    if len(lines) >= 2:
        return lines
    # 单行、无 | 无换行：尝试 "/" 分隔的"项目 工天"组 (如 "809 1Day/1429 half Day/...")。
    if "/" in text:
        parts = [seg.strip() for seg in text.split("/") if seg.strip()]
        if len(parts) >= 2:
            return parts
    return lines or [text]


def _segment_amount(seg: str, fallback_rate: float = 0.0) -> Tuple[Optional[float], Optional[float], str]:
    """Return ``(amount, weight_in_days, label)`` for one segment.

    weight_in_days = 该段工天合计 (天 + 工时/8)，是按比例分配的权重；裸项目门牌号
    (如 "6 days at 1585" 里的 1585) 不带单位、不计入。amount 的来源:
      * 段内显式 ``$金额`` (如 "$1600/410/5days") → 直接用;
      * 否则有 ``fallback_rate`` (来自 reason 的 *N / 每天N) → 工天 × 费率;
      * 否则 None，交给下游"比例拆分"。
    注意: 不再把 "days at <数字>" 里的数字当费率——那个数字其实是项目门牌号。
    """
    label = seg
    weight = _combined_day_weight(seg)
    m_dollar = re.search(rf"\$\s*(?P<a>{_NUM})", seg)

    if weight is not None:
        if m_dollar:
            return (_to_float(m_dollar.group("a")), weight, label)
        amount = weight * fallback_rate if fallback_rate else None
        return (amount, weight, label)

    # 该段无工天/工时单位：可能只有显式金额。
    if m_dollar:
        return (_to_float(m_dollar.group("a")), None, label)
    return (None, None, label)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _parseable_segments(text: str, fallback_rate: float):
    """Split ``text`` into segments and keep only those carrying an amount or a
    工天/工时 weight (drop summary/rate lines and pure narrative)."""
    out = []
    for seg in _split_segments(text):
        if _RE_SUMMARY_LINE.search(seg):
            continue
        p = _segment_amount(seg, fallback_rate)
        if p[0] is not None or p[1] is not None:
            out.append((seg, p))
    return out


# ---------------------------------------------------------------------------
# Phase B v2: door-number (门牌号) keyed splitting
# ---------------------------------------------------------------------------
#
# The v1 engine paired detail amounts to projects BY POSITION, which silently
# mispairs whenever the project list (sw order, de-duplicated) and the detail
# segments differ in order or count — the root cause behind the 5 bug classes
# the owner found.  v2 instead keys each project by its leading door number and
# matches every detail segment back to the project(s) it names, so order and
# duplicates no longer matter.  A segment naming several projects ("1 day at
# 870&872", "4 days at 1270/1250") shares its 工天/金额 equally among them.

# Per-project percentage: "667（50%）" / "97：25%" / "355 30%".
_RE_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
# Time-unit word, used to reject a number that is really a quantity (e.g. the
# "8" in "8 Hours") from being mistaken for a project door number.
_RE_LEADING_UNIT = re.compile(
    r"(?i)^\s*(?:hours?|hrs?|days?|个工作日|工作日|小时|天|mins?|minutes?|分钟)\b"
)


def _door_key(token: str) -> Optional[str]:
    """Leading door number of a project token ("2469 Richard" → "2469",
    "8 fern Way" → "8"); ``None`` when the token has no leading number."""
    m = re.match(r"\s*(\d+)", str(token or ""))
    return m.group(1) if m else None


def _seg_references(seg: str, key: str) -> bool:
    """True when ``seg`` names door number ``key`` as a project (not as a
    quantity).  A match immediately followed by a time unit ("8 Hours") is a
    quantity, not a door number, so it is ignored."""
    for m in re.finditer(rf"(?<!\d){re.escape(key)}(?!\d)", seg):
        if not _RE_LEADING_UNIT.match(seg[m.end():m.end() + 10]):
            return True
    return False


def _segment_single_dollar(seg: str) -> Optional[float]:
    """The one explicit ``$amount`` in a segment, or ``None`` (only trust a
    single occurrence — multi-``$`` segments go through the legacy
    ``_explicit_project_amounts`` per-alias parser)."""
    hits = re.findall(rf"\$\s*({_NUM})", seg)
    if len(hits) == 1:
        return _to_float(hits[0])
    return None


def _maybe_split_slash(seg: str, keys: Sequence[Optional[str]]) -> List[str]:
    """Split ``seg`` on "/" only when EVERY resulting piece names a door number
    and carries a 工天/工时 weight (so "372 17hrs/1467 28hrs" splits into
    per-project pieces, but "4 days at 1270/1250" — where "1250" has no weight —
    stays whole and shares its 4 days between 1270 and 1250)."""
    if "/" not in seg:
        return [seg]
    pieces = [p.strip() for p in seg.split("/") if p.strip()]
    if len(pieces) < 2:
        return [seg]

    def _ok(piece: str) -> bool:
        names = any(k and _seg_references(piece, k) for k in keys)
        return names and _combined_day_weight(piece) is not None

    return pieces if all(_ok(p) for p in pieces) else [seg]


def _keying_segments(text: str, keys: Sequence[Optional[str]]) -> List[str]:
    """Break ``text`` into per-project segments for door-number keying: by
    ``|`` else by newline, then apply the guarded "/" split per segment."""
    text = (text or "").strip()
    if not text:
        return []
    if "|" in text:
        base = [s.strip() for s in text.split("|") if s.strip()]
        if len(base) < 2:
            base = [text]
    else:
        base = [s.strip() for s in re.split(r"[\r\n]+", text) if s.strip()] or [text]
    out: List[str] = []
    for seg in base:
        out.extend(_maybe_split_slash(seg, keys))
    return out


def _unit_hint(text: str) -> str:
    """Whether a breakdown is dominated by 工时 or 工天 — used to read a bare
    rate ("*$27.50") as per-hour vs per-day."""
    hours = len(_RE_HOUR_QTY.findall(text or ""))
    days = len(_RE_DAY_QTY.findall(text or ""))
    return "hour" if hours > days else "day"


def _detect_day_rate(reason: str, hint: str) -> Optional[float]:
    """A per-WORKDAY rate from the reason line, normalising 工时 rates ×8.
    Returns ``None`` when no rate is stated (so no mismatch check is made)."""
    t = reason or ""
    # 1) explicit unit: "$37.5/hour", "$300/day"
    m = re.search(rf"\$?\s*({_NUM})\s*/\s*(hour|hr|day)", t, re.IGNORECASE)
    if m:
        r = _to_float(m.group(1))
        return r * WORKDAY_HOURS if m.group(2).lower().startswith(("hour", "hr")) else r
    # 2) "rate x qty Unit": "$160x25 Days", "$ 250 x 12 Days"
    m = re.search(rf"\$?\s*({_NUM})\s*[xX×*]\s*{_NUM}\s*(days?|hours?|hrs?)", t, re.IGNORECASE)
    if m:
        r = _to_float(m.group(1))
        return r * WORKDAY_HOURS if m.group(2).lower().startswith(("hour", "hr")) else r
    # 3) Chinese "每天340"
    m = RE_CN_DAILY_RATE.search(t)
    if m:
        return _to_float(m.group("rate"))
    # 4) bare "*$27.50" / "*220" — unit inferred from the breakdown.
    m = re.search(rf"[xX×*]\s*\$?\s*({_NUM})", t)
    if m:
        r = _to_float(m.group(1))
        return r * WORKDAY_HOURS if hint == "hour" else r
    return None


def _percentage_amounts(
    reason: str,
    details: str,
    project_text: str,
    project_tokens: Sequence[str],
    total: float,
) -> Optional[List[AmountSplit]]:
    """④ 百分比拆分 — when every project has a "<project> … N%" and the
    percentages sum to ~100, allocate ``total × pct``.  Single stray
    "10% downpayment" fragments never qualify (need ≥2 projects summing to 100).

    The percentage may sit in ANY of the three description columns; in practice
    it most often lives in 流程描述PROJECT (``project_text`` / app【归属】列), e.g.
    ``"97：25%，8 fern Way：45%，355：30%"`` — so the ``%`` can follow the project
    NAME, not just its door number (see [[data-model-columns]])."""
    if total <= 0:
        return None
    text = "，".join(p for p in (project_text, details, reason) if p)
    pcts: Dict[int, float] = {}
    for i, token in enumerate(project_tokens):
        key = _door_key(token)
        tok = str(token or "").strip()
        # Anchor on the project's door number AND its full name; the matching %
        # is the first one after the anchor with no OTHER project in between.
        positions = []
        if key:
            positions += [m.end() for m in re.finditer(rf"(?<!\d){re.escape(key)}(?!\d)", text)]
        if tok and not tok.isdigit():
            positions += [m.end() for m in re.finditer(re.escape(tok), text)]
        for p in sorted(positions):
            pm = _RE_PCT.search(text[p:p + 24])
            if not pm:
                continue
            if _contains_other_project_alias(text[p:p + pm.start()], project_tokens, i):
                continue
            pcts[i] = _to_float(pm.group(1))
            break
    if len(pcts) >= 2 and len(pcts) == len(project_tokens):
        if abs(sum(pcts.values()) - 100.0) <= 1.0:
            return [
                AmountSplit(
                    project=project_tokens[i],
                    amount=round(total * pcts[i] / 100.0, 2),
                    basis=BASIS_CALC,
                )
                for i in range(len(project_tokens))
            ]
    return None


def _keyed_amounts(
    reason: str, details: str, project_tokens: Sequence[str], total: float
) -> Optional[List[AmountSplit]]:
    """①②③⑤ — distribute ``total`` to each project by its 工天/工时 weight,
    matching detail segments to projects by door number.  Succeeds only when a
    weight is found for EVERY project (partial coverage falls through to the
    average fallback, which the owner reviews via the red cell)."""
    keys = [_door_key(t) for t in project_tokens]
    if len(keys) < 2 or any(k is None for k in keys) or total <= 0:
        return None

    for text in (details, reason):
        weights = [0.0] * len(keys)
        covered = [False] * len(keys)
        for seg in _keying_segments(text, keys):
            if _RE_SUMMARY_LINE.search(seg):
                continue
            idxs = [i for i, k in enumerate(keys) if k and _seg_references(seg, k)]
            if not idxs:
                continue
            w = _combined_day_weight(seg)
            if w is None:
                continue
            share = w / len(idxs)
            for i in idxs:
                weights[i] += share
                covered[i] = True
        if all(covered):
            wsum = sum(weights)
            if wsum <= 0:
                return None
            out = [
                AmountSplit(
                    project=project_tokens[i],
                    amount=round(total * weights[i] / wsum, 2),
                    basis=BASIS_RATIO,
                )
                for i in range(len(keys))
            ]
            # ② 明细工天 × 费率 与流程 Amount 不符 → 标红复核 (沿用 sum_mismatch)。
            day_rate = _detect_day_rate(reason, _unit_hint(text))
            if day_rate:
                expected = day_rate * wsum
                if abs(expected - total) / total > 0.005:
                    for item in out:
                        item.note = "sum_mismatch"
            return out
    return None


def _positional_amounts(
    reason: str, details: str, project_tokens: Sequence[str], total: float
) -> Optional[List[AmountSplit]]:
    """Legacy by-position parser, kept only for project tokens WITHOUT door
    numbers (synthetic labels).  Requires one parseable segment per project so
    it can no longer emit the "1 amount, rest blank" bug (which came from
    accepting fewer segments than projects)."""
    n = len(project_tokens)
    fallback_rate = 0.0
    m = re.search(rf"[\*x×]\s*(?P<r>{_NUM})\b", reason or "")
    if m:
        fallback_rate = _to_float(m.group("r"))
    if not fallback_rate:
        m = RE_CN_DAILY_RATE.search(details or "") or RE_CN_DAILY_RATE.search(reason or "")
        if m:
            fallback_rate = _to_float(m.group("rate"))

    parseable = _parseable_segments(details, fallback_rate)
    if len(parseable) != n:
        alt = _parseable_segments(reason, fallback_rate)
        if len(alt) == n:
            parseable = alt
    if len(parseable) != n:
        return None

    parsed = [p for _, p in parseable]
    amounts = [p[0] for p in parsed]
    weights = [p[1] for p in parsed]
    if all(a is not None and a > 0 for a in amounts):
        ssum = sum(amounts)  # type: ignore[arg-type]
        if total <= 0 or abs(ssum - total) / max(total, 1.0) <= 0.005:
            return [
                AmountSplit(project=project_tokens[i], amount=float(amounts[i] or 0.0), basis=BASIS_CALC)
                for i in range(n)
            ]
    if total > 0 and any(w for w in weights if w):
        wsum = sum(w for w in weights if w)
        return [
            AmountSplit(
                project=project_tokens[i],
                amount=round(total * ((weights[i] or 0.0) / wsum), 2) if weights[i] else 0.0,
                basis=BASIS_RATIO,
            )
            for i in range(n)
        ]
    return None


_RE_EXPLICIT_MONEY = re.compile(
    r"(?P<before>[+-]?)\s*\$\s*(?P<after>[+-]?)"
    r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)\s*"
)
_RE_EXPLICIT_RATE = re.compile(
    r"\$\s*[+-]?\s*[\d,.]+\s*(?:/\s*(?:hours?|hrs?|h|days?|d)\b"
    r"|per\s+(?:hours?|days?)\b"
    r"|[xX*×]\s*[\d,.]+\s*(?:days?|hours?|hrs?)\b)",
    re.IGNORECASE,
)
NOTE_AMOUNT_MAPPING_UNRESOLVED = "split_amount_mapping_unresolved"


def reason_project_amounts(
    reason: str, details: str, project_tokens: Sequence[str], total_amount: float,
) -> list[AmountSplit] | None:
    """Resolve explicit reason allocations without a positional fallback.

    None means no anchored non-rate money evidence. An unresolved note means
    evidence exists but its ownership, completeness or total is unproved.
    Only a standalone project label and signed, cent-exact dollar amount per
    pipe/newline fragment is accepted. This deliberately leaves the existing
    salary/time parsers and the older details-only parser unchanged.
    """
    unique = list(dict.fromkeys(project_tokens))
    aliases = {p: _project_alias_tuple(p) for p in unique}

    def fragments(text):
        return [part.strip() for part in re.split(r"[|\r\n]", text or "") if part.strip()]

    def anchored(part):
        # Money may precede the project. Even unsupported layouts must block
        # position guessing; mask money digits so $940 is not project 940.
        labels = re.sub(r"[+-]?\s*\$\s*[+-]?\s*[\d,.]+", " ", part)
        return any(_project_alias_boundary_pattern(alias).search(labels)
                   for values in aliases.values() for alias in values)

    def rate_only(part):
        return part.count("$") == 1 and _RE_EXPLICIT_RATE.search(part)

    reason_parts = fragments(reason)
    if not any("$" in part and anchored(part) and not rate_only(part)
               for part in reason_parts):
        return None

    def unresolved():
        return [AmountSplit(p, 0.0, "", NOTE_AMOUNT_MAPPING_UNRESOLVED)
                for p in project_tokens]

    def parse(parts):
        result = {p: [] for p in unique}
        for part in parts:
            if "$" not in part:
                continue
            if part.count("$") != 1 or _RE_EXPLICIT_RATE.search(part):
                return None
            marker = part.index("$")
            start = marker
            # A sign belongs to the amount, never to the project label.
            prefix = part[:start].rstrip()
            if prefix.endswith(("-", "+")):
                start = len(prefix) - 1
            money = _RE_EXPLICIT_MONEY.fullmatch(part[start:])
            if not money or (money["before"] and money["after"]):
                return None
            label = part[:start].strip().rstrip(":").strip().casefold()
            owners = [p for p, values in aliases.items()
                      if label in {alias.casefold() for alias in values}]
            if len(owners) != 1:
                return None
            value = Decimal(money["number"].replace(",", ""))
            if (money["before"] or money["after"]) == "-":
                value = -value
            if not math.isfinite(float(value)):
                return None
            result[owners[0]].append(value)
        return result if all(result.values()) else None

    allocations = parse(reason_parts)
    if allocations is None:
        return unresolved()
    if "$" in (details or ""):
        other = parse(fragments(details))
        # Compare facts by project and value, never the extraction order.
        if other is None or any(sorted(other[p]) != sorted(allocations[p]) for p in unique):
            return unresolved()
    try:
        total = Decimal(str(total_amount))
        allocated = sum((sum(values, Decimal()) for values in allocations.values()), Decimal())
        if not total.is_finite() or total != allocated:
            return unresolved()
    except (ValueError, ArithmeticError):
        return unresolved()

    counts = {p: project_tokens.count(p) for p in unique}
    if any(counts[p] > 1 and counts[p] != len(allocations[p]) for p in unique):
        return unresolved()
    positions = {p: 0 for p in unique}
    result = []
    for project in project_tokens:
        values = allocations[project]
        amount = sum(values, Decimal()) if counts[project] == 1 else values[positions[project]]
        positions[project] += 1
        result.append(AmountSplit(project, float(amount), BASIS_CALC))
    return result


def classify_and_split(
    reason: str,
    details: str,
    sw_split_amount: str,
    project_tokens: Sequence[str],
    total_amount: float,
    project_text: str = "",
) -> List[AmountSplit]:
    """Compute per-project amount splits (Phase B v2).

    Resolution order, highest-trust first:
      0. explicit per-project ``$`` allocations in details (multi-person labour);
      1. ``软件拆分Amount`` pipe numbers (one per project);
      2. ④ percentage split;
      3. ①②③⑤ door-number keyed 工天/工时 split;
      4. legacy by-position split (only for door-less synthetic tokens);
      5. ⑤/D fallback: equal split across all projects + 平均拆分 red flag.

    Args:
        reason: ``流程描述Reason for payment`` (header line, often "Salary $X").
        details: ``流程描述Details`` (multi-line / pipe-segmented breakdown).
        sw_split_amount: ``软件拆分Amount`` cell (pipe-separated explicit numbers).
        project_tokens: project tokens already split from the project address.
        total_amount: the row's Amount value.
        project_text: ``流程描述PROJECT`` (app【归属】列) — often carries the
            percentage breakdown; see [[data-model-columns]].
    """
    # The explicit reason path must run before any by-position heuristic and
    # must see the real zero total (not a dollar amount borrowed from reason).
    reason_explicit = (reason_project_amounts(reason, details, project_tokens, total_amount)
                       if not str(sw_split_amount or "").strip() else None)
    if reason_explicit is not None:
        return reason_explicit

    n = max(1, len(project_tokens))
    total = float(total_amount or 0.0) or _parse_total(reason) or _parse_total(details)

    # 0) Details may already list per-project dollar amounts repeated across
    #    several people.  Sum those explicit allocations first.
    explicit = _explicit_project_amounts(details, project_tokens)
    if explicit:
        explicit_sum = sum(x.amount for x in explicit)
        if total > 0 and abs(explicit_sum - total) / max(total, 1.0) > 0.005:
            for item in explicit:
                item.note = "sum_mismatch"
        return explicit

    # 1) 按流程拆分 — sw_split_amount pipe numbers, one per project.
    if sw_split_amount and "|" in sw_split_amount:
        nums = [_to_float(p) for p in sw_split_amount.split("|") if p.strip()]
        if len(nums) == n and all(x > 0 for x in nums):
            return [
                AmountSplit(project=project_tokens[i], amount=nums[i], basis=BASIS_FLOW)
                for i in range(n)
            ]

    # 2) ④ percentage split (the % most often lives in 流程描述PROJECT/归属列).
    pct = _percentage_amounts(reason, details, project_text, project_tokens, total)
    if pct:
        return _assign_cent_residual(pct, total)

    # 3) ①②③⑤ door-number keyed 工天/工时 split.
    keyed = _keyed_amounts(reason, details, project_tokens, total)
    if keyed:
        return _assign_cent_residual(keyed, total)

    # 4) legacy by-position split (door-less synthetic tokens only).
    positional = _positional_amounts(reason, details, project_tokens, total)
    if positional:
        return _assign_cent_residual(positional, total)

    # 5) 平均拆分 — no per-project breakdown found; equal split + red flag.
    even = round(total / n, 2) if total else 0.0
    return _assign_cent_residual(
        [
            AmountSplit(
                project=project_tokens[i],
                amount=even,
                basis=BASIS_AVERAGE,
            )
            for i in range(n)
        ],
        total,
    )


# ---------------------------------------------------------------------------
# Self-test (executed when run directly)
# ---------------------------------------------------------------------------

def _selftest() -> None:
    cases = [
        # (label, reason, details, sw_split, projects, total)
        (
            "南加高师傅2月工资",
            "南加高师傅2月工资",
            "南加高师傅2月工资\n214 11天\n306 9天\n1500 2天\n139 0.5天\n779 0.5天\n合计23天，每天300\n合计：6900\n国内发工资",
            "",
            ["214", "306", "1500", "139", "779"],
            6900.0,
        ),
        (
            "Salary $350x13 days=$4,550",
            "Salary  $350x13 days=$4,550",
            "2 days at 1500|11 days at 2970",
            "",
            ["P1", "P2"],
            4550.0,
        ),
        (
            "Salary $330x14 Days",
            "Salary $330x14 Days",
            "4 days at 2970|9 days at 10341|0.5 day at 2475|0.5 day at 1381",
            "",
            ["A", "B", "C", "D"],
            4620.0,
        ),
        (
            "Dat Kim labor",
            "Dat Kim labor 1 - 16 March 8 days *27.50",
            "10050 N Foothill Office - 13 Hours|1274 Vine ADU SJ - 8 Hours|214 Sequoia - 16 Hours|2469 Richard  - 8 Hours|536 Sandhill  - 16 Hours",
            "",
            ["10050", "1274", "214", "2469", "536"],
            61 * 27.5,  # 61 hours total
        ),
    ]
    for label, reason, details, sw, projects, total in cases:
        out = classify_and_split(reason, details, sw, projects, total)
        print(f"--- {label} (total={total:.2f}) ---")
        for s in out:
            print(f"  {s.project!s:>20}  {s.amount:>10.2f}  [{s.basis}]")
        print(f"  sum = {sum(x.amount for x in out):.2f}")


if __name__ == "__main__":  # pragma: no cover
    _selftest()
