"""零售小票工种分类(大改造III F, owner: "小票是解决问题的大头")。

owner 否决"货号→Code 表"(产品太多、owner 没有表)。改用**工种关键词**像人一样读小票:
看到一堆 breaker/outlet → 电气; PVC/coupling → 水暖; stucco/lath → 抹灰 …… 把**整张小票判成
一个工种** → 配该工种的 Cost Code(单一工种小票整笔归过去)。这张几十个工种词的小表由代码维护,
owner 不用管(不是货号, 是工种词)。

纯逻辑(吃文本 + mapper 找码), 可单测。多工种混合的票先取主工种, 后续可按工种分组拆。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

# 工种 → 该工种小票里常见的"产品/材料词"(不是货号, 是工种词)。命中得多 → 判这个工种。
TRADE_KEYWORDS: Dict[str, List[str]] = {
    "electrical": [
        "breaker",
        "outlet",
        "gfci",
        r"\bgfi\b",
        "afci",
        "receptacle",
        "switch",
        "dimmer",
        r"\bwire\b",
        "romex",
        "conduit",
        "siemens",
        "square d",
        r"\bsqd\b",
        r"\bamp\b",
        "volt",
        "120/240",
        "240v",
        r"\bpanel\b",
        "junction",
        "electric",
        "plug-in",
        "plug in",
        "decora",
        r"\bcb\b",
        "load center",
        "wiring",
        "lutron",
        "leviton",
    ],
    "plumbing": [
        "pvc",
        r"\bpex\b",
        r"\babs\b",
        "cpvc",
        "pipe",
        "fitting",
        "coupling",
        "valve",
        "faucet",
        "toilet",
        "drain",
        r"\bnds\b",
        r"\bhub\b",
        r"\bsink\b",
        "p-trap",
        "plumb",
        "water heater",
        "supply line",
        "shut-off",
        "shutoff",
    ],
    "framing": [
        "lumber",
        "2x4",
        "2x6",
        "2x8",
        "2x10",
        r"\bstud\b",
        "joist",
        "plywood",
        r"\bosb\b",
        "framing",
        r"\bheader\b",
        r"\bbeam\b",
        "douglas fir",
        r"\bdf\b",
    ],
    "stucco": ["stucco", r"\blath\b", "plaster", r"\bmesh\b", "scratch coat", "brown coat"],
    "drywall": ["drywall", "gypsum", "sheetrock", "joint compound", "corner bead", r"\bmud\b"],
    "roofing": ["shingle", "roofing", r"\bfelt\b", "underlayment", r"\bridge\b", "flashing"],
    "paint": [r"\bpaint\b", "primer", r"\bbrush\b", r"\broller\b", "sherwin", "behr"],
    "insulation": ["insulation", r"\bbatt\b", "fiberglass", "foam board", "r-13", "r-19", "r-30"],
    "concrete": [
        "concrete",
        "rebar",
        r"\bcement\b",
        r"\bmortar\b",
        "sakrete",
        "quikrete",
        r"\bgrout\b",
    ],
    "doors_windows": [r"\bdoor\b", "window", r"\bjamb\b", "threshold", "weatherstrip"],
}

# 工种 → 给 mapper 找 Cost Code 用的"干净工种短语"(中英都给, 提升命中)。
TRADE_QUERY: Dict[str, str] = {
    "electrical": "electrical wiring breaker outlet switch conduit receptacle 电气 电线 开关 插座 配电",
    "plumbing": "plumbing pipe fitting valve drain water supply 水暖 管道 给排水",
    "framing": "wood framing lumber studs joists 木框架 框架 木结构",
    "stucco": "exterior stucco plaster lath 抹灰 外墙抹灰 拉毛",
    "drywall": "gypsum board drywall sheetrock 石膏板 干墙 轻钢龙骨",
    "roofing": "roofing asphalt shingles 屋面 屋顶",
    "paint": "paint primer coating 油漆 涂料 粉刷",
    "insulation": "thermal insulation batts 保温 隔热",
    "concrete": "concrete foundation rebar cement 混凝土 基础 钢筋",
    "doors_windows": "doors and windows 门窗",
}

_COMPILED = {t: [re.compile(k, re.I) for k in kws] for t, kws in TRADE_KEYWORDS.items()}


@dataclass
class TradeResult:
    trade: str = ""
    code: str = ""
    desc: str = ""
    hits: int = 0  # 命中了几"种"该工种关键词(去重)
    score: float = 0.0  # mapper 给工种短语配到 code 的置信
    scores: Optional[Dict[str, int]] = None  # 各工种命中数(调试/多工种用)


def detect_trade(text: str) -> Tuple[str, int, Dict[str, int]]:
    """文本里各工种命中的关键词**种数** → 命中最多的工种(及其种数 + 全部工种得分)。"""
    t = str(text or "")
    scores: Dict[str, int] = {}
    for trade, pats in _COMPILED.items():
        hits = sum(1 for p in pats if p.search(t))
        if hits:
            scores[trade] = hits
    if not scores:
        return "", 0, {}
    trade = max(scores, key=lambda k: scores[k])
    return trade, scores[trade], scores


def classify_receipt(text: str, mapper, *, min_hits: int = 2) -> Optional[TradeResult]:
    """整张小票文本 → 主工种 → Cost Code(经 mapper 用工种短语找码)。

    命中不足 ``min_hits`` 种工种词、或找不到码 → None(交人工, 不瞎判)。
    """
    trade, hits, scores = detect_trade(text)
    if not trade or hits < min_hits:
        return None
    code, desc, score, _method = mapper.map_text(TRADE_QUERY[trade])
    if not code:
        return None
    return TradeResult(
        trade=trade, code=code, desc=desc, hits=hits, score=round(float(score), 3), scores=scores
    )
