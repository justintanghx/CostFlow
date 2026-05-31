"""Classify a payment row's amount split (item 1.⑭).

Five basis labels in priority order:

    计算拆分  -- regex extracts amount per project (sums match total within 0.5 %)
    比例拆分  -- regex extracts days/hours per project but no rate; distribute proportionally
    按流程拆分 -- 流程拆分Amount column already pipe-separated → use directly
    平均拆分  -- nothing parseable → divide total by project count
    手工      -- user edited the cell (skipped here; written when override is taken)

Example inputs (from item 1.⑭):

    "南加高师傅2月工资\n214 11天\n306 9天\n1500 2天\n139 0.5天\n779 0.5天\n合计23天，每天300\n合计：6900\n国内发工资"
    "Salary  $350x13 days=$4,550\n2 days at 1500|11 days at 2970"
    "Salary $330x14 Days\n4 days at 2970|9 days at 10341|0.5 day at 2475|0.5 day at 1381"
    "Dat Kim labor 1 - 16 March 8 days *27.50\n10050 N Foothill Office - 13 Hours|1274 Vine ADU SJ - 8 Hours|214 Sequoia - 16 Hours|2469 Richard  - 8 Hours|536 Sandhill  - 16 Hours"

All return one entry per project token (in the order the user gave).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

# Basis labels (Chinese, displayed verbatim in the 拆分金额依据 column).
BASIS_CALC = "计算拆分"
BASIS_RATIO = "比例拆分"
BASIS_FLOW = "按流程拆分"
BASIS_AVERAGE = "平均拆分"
BASIS_MANUAL = "手工"


@dataclass
class AmountSplit:
    project: str
    amount: float
    basis: str
    note: str = ""

    def as_money(self) -> str:
        return f"{self.amount:,.2f}"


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


def _project_aliases(project: str) -> List[str]:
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
    return list(dict.fromkeys(a for a in aliases if a))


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

        alias_pattern = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
        pattern = re.compile(
            rf"(?<![A-Za-z0-9])(?:{alias_pattern})(?![A-Za-z0-9])"
            rf"(?P<gap>[^\r\n|$]{{0,{_PROJECT_AMOUNT_LOOKAHEAD}}}?)"
            rf"\$\s*(?P<amount>{_NUM})",
            re.IGNORECASE,
        )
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
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", text, re.IGNORECASE):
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
    return [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]


def _segment_amount(seg: str, fallback_rate: float = 0.0) -> Tuple[Optional[float], Optional[float], str]:
    """Return ``(amount, hours_or_days, label)`` for one segment.

    Logic:
      * If "<days> at <rate>" → amount = days * rate.
      * If "<rate> x <days> = <amount>" → use amount if explicit, else rate * days.
      * If "<hours>" only and ``fallback_rate`` > 0 → amount = hours * fallback_rate.
      * Otherwise just return (None, hours/days, label) for downstream ratio logic.
    """
    label = seg

    m = RE_DAYS_AT_RATE.search(seg)
    if m:
        days = _to_float(m.group("days"))
        rate = _to_float(m.group("rate"))
        return (days * rate, days, label)

    m = RE_RATE_X_DAYS_EQ.search(seg)
    if m:
        rate = _to_float(m.group("rate"))
        days = _to_float(m.group("days"))
        amt_s = m.group("amount")
        amount = _to_float(amt_s) if amt_s else rate * days
        return (amount, days, label)

    # "10050 N Foothill Office - 13 Hours"
    m = RE_SEG_LABEL_VALUE.match(seg)
    if m:
        num = _to_float(m.group("num"))
        unit = (m.group("unit") or "").lower()
        if unit.startswith("hour") or unit in {"hr", "hrs", "h"}:
            return (num * fallback_rate if fallback_rate else None, num, m.group("label").strip())
        if unit.startswith("day") or unit == "d":
            return (num * fallback_rate if fallback_rate else None, num, m.group("label").strip())

    # Chinese "214 11天"
    m = RE_CN_KEY_DAYS.search(seg)
    if m:
        days = _to_float(m.group("days"))
        return (days * fallback_rate if fallback_rate else None, days, m.group("key").strip())

    # Plain hours number anywhere in the segment.
    m = RE_HOURS_ONLY.search(seg)
    if m:
        hours = _to_float(m.group("hours"))
        return (hours * fallback_rate if fallback_rate else None, hours, label)

    return (None, None, label)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def classify_and_split(
    reason: str,
    details: str,
    sw_split_amount: str,
    project_tokens: Sequence[str],
    total_amount: float,
) -> List[AmountSplit]:
    """Compute per-project amount splits.

    Args:
        reason: ``流程描述Reason for payment`` (header line, often "Salary $X").
        details: ``流程描述Details`` (multi-line / pipe-segmented breakdown).
        sw_split_amount: ``软件拆分Amount`` cell (pipe-separated explicit numbers).
        project_tokens: project tokens already split from the project address.
        total_amount: the row's Amount value.
    """
    n = max(1, len(project_tokens))
    total = float(total_amount or 0.0) or _parse_total(reason) or _parse_total(details)

    # Details may already contain per-project dollar amounts repeated across
    # several people.  Sum those explicit allocations before trying ratio or
    # average fallback logic.
    explicit = _explicit_project_amounts(details, project_tokens)
    if explicit:
        explicit_sum = sum(x.amount for x in explicit)
        if total > 0 and abs(explicit_sum - total) / max(total, 1.0) > 0.005:
            for item in explicit:
                item.note = "sum_mismatch"
        return explicit

    # 3) 按流程拆分 if sw_split_amount has pipe-separated numbers matching project count
    if sw_split_amount and "|" in sw_split_amount:
        nums = [_to_float(p) for p in sw_split_amount.split("|") if p.strip()]
        if len(nums) == n and all(x > 0 for x in nums):
            return [
                AmountSplit(project=project_tokens[i], amount=nums[i], basis=BASIS_FLOW)
                for i in range(n)
            ]

    # Detect a fallback rate from the reason line (e.g. "*27.50" or "$350x13")
    fallback_rate = 0.0
    m = re.search(rf"[\*x×]\s*(?P<r>{_NUM})\b", reason or "")
    if m:
        fallback_rate = _to_float(m.group("r"))
    if not fallback_rate:
        m = RE_CN_DAILY_RATE.search(details or "")
        if m:
            fallback_rate = _to_float(m.group("rate"))
    if not fallback_rate:
        m = RE_CN_DAILY_RATE.search(reason or "")
        if m:
            fallback_rate = _to_float(m.group("rate"))

    # 1)/2) try regex on detail segments
    segments = _split_segments(details)

    # Parse each segment, dropping pure-narrative lines (no number/days/hours).
    parsed_all = [(seg, _segment_amount(seg, fallback_rate)) for seg in segments]
    parseable = [
        (seg, p) for seg, p in parsed_all
        if p[0] is not None or p[1] is not None
    ]

    parsed = [p for _, p in parseable]
    if parsed:
        amounts = [p[0] for p in parsed]
        weights = [p[1] for p in parsed]

        # Decide which label list to use:
        #   * if parsed segments count == project count, prefer user-given projects
        #   * else use the labels extracted from segments themselves
        if n == len(parsed):
            labels = list(project_tokens)
        else:
            labels = [p[2] for p in parsed]

        # 1) 计算拆分 — every segment has an amount AND they sum to total ±0.5%.
        if all(a is not None and a > 0 for a in amounts):
            ssum = sum(amounts)  # type: ignore[arg-type]
            if total <= 0 or abs(ssum - total) / max(total, 1.0) <= 0.005:
                return [
                    AmountSplit(project=labels[i], amount=float(amounts[i] or 0.0), basis=BASIS_CALC)
                    for i in range(len(parsed))
                ]

        # 2) 比例拆分 — segment weights known, distribute total proportionally.
        if total > 0 and any(w is not None and w > 0 for w in weights):
            usable = [(i, w) for i, w in enumerate(weights) if w is not None and w > 0]
            if usable:
                wsum = sum(w for _, w in usable)
                out: List[AmountSplit] = []
                for i in range(len(parsed)):
                    w = weights[i] or 0.0
                    amt = round(total * (w / wsum), 2) if w else 0.0
                    out.append(AmountSplit(project=labels[i], amount=amt, basis=BASIS_RATIO))
                return out

    # 4) 平均拆分
    even = round(total / n, 2) if total else 0.0
    return [AmountSplit(project=project_tokens[i], amount=even, basis=BASIS_AVERAGE) for i in range(n)]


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
