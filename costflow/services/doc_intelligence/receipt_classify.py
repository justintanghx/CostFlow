"""零售小票工种分类(大改造III F, owner: "小票是解决问题的大头")。

owner 否决"货号→Code 表"(产品太多、owner 没有表)。改用**工种关键词**像人一样读小票:
看到一堆 breaker/outlet → 电气; PVC/coupling → 水暖; stucco/lath → 抹灰 …… 把**整张小票判成
一个工种** → 配该工种的 Cost Code(单一工种小票整笔归过去)。这张几十个工种词的小表由代码维护,
owner 不用管(不是货号, 是工种词)。

纯逻辑(吃文本 + mapper 找码), 可单测。多工种混合的票先取主工种, 后续可按工种分组拆。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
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
        "nipple",
        "pop-up",
        "popup",
        "sup line",
        "supply",
        r"\bnds\b",
        r"\bhub\b",
        r"\bsink\b",
        "p-trap",
        "plumb",
        "water heater",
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
    "paint": ["paint", "primer", r"\bbrush\b", r"\broller\b", "sherwin", "behr", "enamel", "stain"],
    "insulation": ["insulation", r"\bbatt\b", "fiberglass", "foam board", "r-13", "r-19", "r-30"],
    "concrete": [
        "concrete",
        "rebar",
        r"\bcement\b",
        "quikrete",
        "fast set",
        "fast-set",
        "post mix",
    ],
    # 瓷砖/铺贴(放在 masonry 前: "versabond mortar" 这类平局归瓷砖, 因 versabond 是瓷砖薄贴砂浆)。
    "tile": [
        "schluter",
        "versabond",
        "polyblend",
        r"\bgrout\b",
        "shower pan",
        "pan liner",
        "backer",
        "durock",
        "hardiebacker",
        "redgard",
        r"\bditra\b",
        r"\btile\b",
        "mosaic",
        "trowel",
    ],
    "masonry": [
        "sakrete",
        "masonry",
        r"\btype s\b",
        r"\btype n\b",
        r"\bmortar\b",
        "thinset",
        "thin-set",
    ],
    "caulk": ["silicone", r"\bcaulk\b", "dynaflex", "sealant", "siliconized", r"\bvulkem\b"],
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
    "tile": "ceramic tile thinset grout backer board waterproofing 瓷砖 墙地砖 铺贴 填缝 防水",
    "masonry": "masonry mortar block brick 砌筑 砌砖 砂浆",
    "caulk": "caulk silicone sealant 打胶 嵌缝 密封胶",
    "doors_windows": "doors and windows 门窗",
}

# 工种 → CSI 标准大类码(owner 字典按 CSI MasterFormat 编, 这些大类码字典里就有 → 比嵌入"猜"更稳)。
# 真实库实测: 09-30=瓷砖, 09-90=油漆/嵌缝, 26=电气, 22=水管, 04=砌体, 03=混凝土, 07=屋面/保温, 06=框架。
TRADE_CSI: Dict[str, str] = {
    "electrical": "26-00-0000",
    "plumbing": "22-00-0000",
    "framing": "06-00-0000",
    "stucco": "07-24-0000",
    "drywall": "09-29-0000",
    "roofing": "07-00-0000",
    "paint": "09-90-0000",
    "insulation": "07-21-0000",
    "concrete": "03-00-0000",
    "tile": "09-30-0000",
    "masonry": "04-00-0000",
    "caulk": "09-90-0000",
    "doors_windows": "08-00-0000",
}

# 云端 AI 视觉返回的"中文工种"(VISION_PROMPT 的清单) → 内部工种键(对应 TRADE_CSI)。
# owner 拍板: AI 判工种比关键词准 → 优先用 AI 的工种配码; 代码只负责"工种→你字典里的 CSI 码"。
# "五金杂项/非材料/不确定/空" 不在此映射 → 走关键词兜底 或 misc/unmatched(交人工)。
CN_TRADE_TO_INTERNAL: Dict[str, str] = {
    "电气": "electrical",
    "水暖": "plumbing",
    "瓷砖": "tile",
    "油漆涂料": "paint",
    "砌体": "masonry",
    "木作框架": "framing",
    "抹灰": "stucco",
    "屋面": "roofing",
    "保温": "insulation",
    "门窗": "doors_windows",
}

_COMPILED = {t: [re.compile(k, re.I) for k in kws] for t, kws in TRADE_KEYWORDS.items()}

# 非材料(水/扫帚/垃圾袋/工具/耗材) —— 不归任何施工 Cost Code, 单列"非材料"交人工。
MISC_RE = re.compile(
    r"bottle\s*water|case\s*water|water\s*bottle|\bwtr\s*dep|\bbroom\b|trash\s*bag|contractor\s*bag|"
    r"utility\s*knife|\bblade\b|drop\s*cloth|\bsponge\b|shop\s*towel|\bbucket\b|\bglove",
    re.I,
)


def _num(x):
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError, AttributeError):
        return None


# 释义匹配停用词(英文常见 + 单位/颜色/通用施工词, 它们出现在太多释义里没区分度)。
_STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "not",
    "are",
    "including",
    "include",
    "such",
    "other",
    "costs",
    "cost",
    "material",
    "materials",
    "labor",
    "work",
    "works",
    "system",
    "systems",
    "services",
    "service",
    "installation",
    "install",
    "related",
    "associated",
    "project",
    "construction",
    "used",
    "using",
    "per",
    "white",
    "black",
    "gray",
    "grey",
    "brown",
    "clear",
    "each",
    "piece",
    "roll",
    "pack",
    "set",
    "new",
    "standard",
    "type",
    "size",
    "inch",
    "inches",
    "feet",
    "foot",
    "color",
    "colors",
    "finish",
    "finishes",
    "and/or",
    "etc",
}
_WORD_RE = re.compile(r"[a-z]{3,}|[一-鿿]{2,}")


def _is_leaf(code: str) -> bool:
    parts = str(code or "").split("-")
    return len(parts) == 3 and parts[2] != "0000"


def _leaf_kind(entry) -> str:
    """叶子码是 材料/人工/分包/其它 哪种(按字典名字判, 命名一致)。

    采购小票 100% 是材料(owner 2026-06-16) → 配码时只留 material + 父级, 排除 labor/sub。
    """
    name = (
        f"{getattr(entry, 'description', '') or ''} {getattr(entry, 'desc_zh', '') or ''}".lower()
    )
    if "material" in name or "材料" in name:
        return "material"
    if "labor" in name or "人工" in name:
        return "labor"
    if "subcontract" in name or "分包" in name:
        return "sub"
    return "other"


def _strip_zero_tail(code: str) -> str:
    """去掉码尾部"全 0"段, 得到工种大族前缀: 26-00-0000→26, 09-90-0000→09-90, 07-24-0000→07-24。"""
    parts = [p for p in str(code or "").split("-") if p != ""]
    while len(parts) > 1 and set(parts[-1]) <= {"0"}:
        parts.pop()
    return "-".join(parts)


def _family_prefix_for_trade(trade: str) -> str:
    """工种 → 该工种在科目释义里的大族前缀(锁住范围, AI 判电气就只在 26 里配, 不串到别的工种)。"""
    csi = TRADE_CSI.get(trade)
    return _strip_zero_tail(csi) if csi else ""


def _words(text: str) -> set:
    return {w for w in _WORD_RE.findall(str(text or "").lower()) if w not in _STOP}


class ScopeMatcher:
    """据**科目释义**(scope_en/zh + 描述里的材料词)把一行发票明细匹配到 Cost Code。

    owner: 释义里已写明每个码包含哪些材料(如石材饰面释义含 grout/backer mesh/mortar)。用 TF-IDF
    词重叠: 行里材料词命中某码释义越多、越稀有(区分度高)的词 → 越可能是该码; 偏好叶子(更具体)码。
    比嵌入对噪声货号行更稳、且**直接用 owner 现成释义, 不用另建表**。
    """

    def __init__(self, index):
        import math

        self.entries = []
        df: Dict[str, int] = {}
        for e in getattr(index, "ordered", []) or []:
            if not getattr(e, "code", ""):
                continue
            blob = (
                f"{e.description or ''} {getattr(e, 'scope_en', '') or ''} "
                f"{getattr(e, 'desc_zh', '') or ''} {getattr(e, 'scope_zh', '') or ''}"
            )
            words = _words(blob)
            self.entries.append((e, words))
            for w in words:
                df[w] = df.get(w, 0) + 1
        n = len(self.entries) or 1
        self.idf = {w: math.log(1.0 + n / c) for w, c in df.items()}

    def match(self, text: str, *, min_score: float = 2.0, family_prefix=None, materials_only=False):
        """一行明细 → (code, desc, score) 或 None(命中分不够 → 交人工)。

        ``family_prefix``: 只在某工种大族里找(如 ``26`` 只配电气)→ **不串工种**(owner: 油漆别配到钢框架)。
        ``materials_only``: 采购小票 100% 是材料(owner)→ **排除 人工/分包 叶子, 只留材料叶子 + 父级**;
            rough/finish 由"明细比对科目释义解释文本"分(解释里界限写得很清楚, 如 Romex→粗、插座面板→精细)。
        """
        toks = _words(text)
        if not toks:
            return None
        best_code, best_score, best_e = "", 0.0, None
        for e, words in self.entries:
            code = str(e.code)
            if family_prefix and not (
                code == family_prefix or code.startswith(family_prefix + "-")
            ):
                continue
            if materials_only and _is_leaf(code) and _leaf_kind(e) in ("labor", "sub"):
                continue  # 小票不配人工/分包, 跳过
            common = toks & words
            if not common:
                continue
            score = sum(self.idf.get(w, 0.0) for w in common)
            if _is_leaf(code):
                score *= 1.15  # 偏好更具体的叶子码
                if materials_only and _leaf_kind(e) == "material":
                    score *= 1.2  # 小票再偏"材料"叶子
            if score > best_score:
                best_code, best_score, best_e = code, score, e
        if best_code and best_score >= min_score:
            return (best_code, best_e.description or best_e.desc_zh, round(best_score, 2))
        return None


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


@dataclass
class TradeSplit:
    """一张混工种小票的逐行拆分草稿: 各工种 Code → 金额, + 非材料 + 认不出 + 税费差额。

    ★对账铁律(owner): "各个拆分金额求和必须 = 总金额, 否则无法判断对错"。
    所以本结构以**票面总额 total 为锚**, 用一条"税费及差额"平衡行(``residual``)兜底:
        Σ(各工种码) + 非材料 + 认不出 + 税费及差额  ==  总额(锚点)
    这条平衡行 = 销售税 + 运费 + OCR 没读全的行 + 凑整零头。它让"求和=总额"**恒成立**:
    残差小(≈税) → 拆分可信; 残差大 → 一眼看出 OCR 漏读了, 交人工补。
    """

    by_code: Dict[str, float] = field(default_factory=dict)
    code_desc: Dict[str, str] = field(default_factory=dict)
    code_trade: Dict[str, str] = field(default_factory=dict)
    misc_amount: float = 0.0  # 非材料(水/工具/垃圾袋)
    unmatched_amount: float = 0.0  # 认不出工种的行
    lines: List[tuple] = field(
        default_factory=list
    )  # (desc, amount, 工种/'misc'/'unmatched', code)
    total: Optional[float] = None  # 票面总额(对账锚点); None = 票上没读到总额
    total_source: str = "document"  # document=票面读到 / sum=没读到退回各行合计

    @property
    def assigned_total(self) -> float:
        """已分配合计 = Σ各工种码 + 非材料 + 认不出(= OCR 抽到的各行明细之和)。"""
        return round(sum(self.by_code.values()) + self.misc_amount + self.unmatched_amount, 2)

    @property
    def anchor_total(self) -> float:
        """对账锚点总额: 票面读到用票面总额, 否则退回各行合计(此时残差必为 0)。"""
        return self.assigned_total if self.total is None else round(float(self.total), 2)

    @property
    def residual(self) -> float:
        """税费及差额 = 总额 − 已分配。含 销售税/运费/OCR没读全/凑整。有它则显示永远求和=总额。"""
        return round(self.anchor_total - self.assigned_total, 2)

    @property
    def balanced(self) -> bool:
        """各行明细是否已自洽等于总额(残差≈0: 票面无单列税费、且无漏读行)。"""
        return abs(self.residual) <= 0.05

    def allocated_by_code(self) -> Dict[str, float]:
        """把"税费及差额"按各码金额比例摊进每个工种码 → 各码合计 = 总额(税内含口径)。

        owner 要"各码自身求和就=总额、不另列税费行"时用这个。最后一个码吃掉凑整零头,
        保证精确求和。非材料/认不出不参与分摊(它们不是某个工种的成本)。残差≈0 时原样返回。
        """
        base = {c: round(v, 2) for c, v in self.by_code.items()}
        pool = round(sum(base.values()), 2)
        resid = self.residual
        if pool <= 0 or abs(resid) < 0.01:
            return base
        out: Dict[str, float] = {}
        codes = list(base.keys())
        acc = 0.0
        for i, c in enumerate(codes):
            if i < len(codes) - 1:
                share = round(resid * base[c] / pool, 2)
                acc = round(acc + share, 2)
            else:
                share = round(resid - acc, 2)  # 最后一码吃零头, 保证 Σ 精确 = pool+resid
            out[c] = round(base[c] + share, 2)
        return out


def _resolve_trade_codes(mapper) -> Dict[str, tuple]:
    """每个工种 → (code, desc), 算一次。优先取 CSI 标准大类码(字典里就有, 稳); 缺则嵌入兜底。"""
    out: Dict[str, tuple] = {}
    index = getattr(mapper, "index", None)
    for trade in TRADE_QUERY:
        code = desc = ""
        csi = TRADE_CSI.get(trade)
        ent = index.get(csi) if (index is not None and csi) else None
        if ent is not None:
            code, desc = ent.code, (getattr(ent, "desc_zh", "") or getattr(ent, "description", ""))
        else:
            try:
                code, desc, _score, _m = mapper.map_text(TRADE_QUERY[trade])
            except Exception:  # noqa: BLE001
                code, desc = "", ""
        if code:
            out[trade] = (code, desc)
    return out


def split_by_trade(document, mapper) -> TradeSplit:
    """**逐行**判工种 → 配该工种 Cost Code → 按码汇总金额(多 Cost Code 拆分草稿)+ 非材料 + 认不出。

    owner: 一张 Home Depot 票混了瓷砖/水管/涂料/电气面板等多工种, 要拆成多份各算各钱。每行: 非材料
    (水/工具)→misc; 工种关键词判工种 → 配该工种 CSI 大类码; 否则→unmatched(交人工)。
    **末了以票面总额为锚, 用"税费及差额"平衡行保证各拆分求和=总额(owner 铁律)。**
    诚实边界: 各行金额取自 OCR(零售小票常不准), 是草稿交人复核; 残差大 = OCR 漏读, 一眼可辨。
    """
    res = TradeSplit()
    trade_codes = _resolve_trade_codes(mapper)
    index = getattr(mapper, "index", None)
    for it in getattr(document, "line_items", None) or []:
        desc = str(getattr(it, "description", "") or "")
        amt = _num(getattr(it, "amount", None)) or 0.0
        if not desc:
            continue
        ai_trade = str(getattr(it, "trade", "") or "").strip()  # 云端 AI 逐行判的工种(中文)
        # 非材料: AI 标"非材料", 或描述命中 MISC_RE(水/工具/袋)。
        if ai_trade == "非材料" or MISC_RE.search(desc):
            res.misc_amount = round(res.misc_amount + amt, 2)
            res.lines.append((desc, amt, "misc", ""))
            continue
        # ★AI 已按科目释义直接配到码(已核验在字典) → 原样采用, 不再走本地工种映射。
        ai_code = str(getattr(it, "cost_code", "") or "").strip()
        ent = index.get(ai_code) if (ai_code and index is not None) else None
        if ent is not None:
            cd = getattr(ent, "description", "") or getattr(ent, "desc_zh", "")
            res.by_code[ai_code] = round(res.by_code.get(ai_code, 0.0) + amt, 2)
            res.code_desc[ai_code] = cd
            res.code_trade[ai_code] = "ai_dict"
            res.lines.append((desc, amt, "ai_dict", ai_code))
            continue
        code = cdesc = basis = ""
        # ★优先用 AI 判的工种(中文→内部键, 它语义比关键词强); 没有/认不出 → 退回关键词判。
        trade = CN_TRADE_TO_INTERNAL.get(ai_trade, "")
        if not trade:
            kw_trade, hits, _ = detect_trade(desc)
            trade = kw_trade if (kw_trade and hits >= 1) else ""
        tc = trade_codes.get(trade) if trade else None
        if tc:
            code, cdesc = tc
            basis = trade
        if code:
            res.by_code[code] = round(res.by_code.get(code, 0.0) + amt, 2)
            res.code_desc[code] = cdesc
            res.code_trade[code] = basis
            res.lines.append((desc, amt, basis, code))
        else:
            res.unmatched_amount = round(res.unmatched_amount + amt, 2)
            res.lines.append((desc, amt, "unmatched", ""))
    # ★以票面总额为锚, 让"各拆分 + 税费差额 = 总额"恒成立(owner: 求和必须=总额才好核对)。
    doc_total = _num(getattr(document, "total", None))
    if doc_total is not None:
        res.total = round(doc_total, 2)
        res.total_source = "document"
    else:
        res.total = None  # 票上没读到总额 → anchor 退回各行合计, residual=0(并标注来源)
        res.total_source = "sum"
    return res


def split_by_leaf(document, mapper) -> TradeSplit:
    """逐行配到**最细的材料叶子码**(owner 2026-06-16: 科目释义有多细配多细)。

    三步, 全本地(TF-IDF, 零 token):
      ① **AI 工种锁大族** —— 判电气就只在 26 里配, 不串到别工种(治"油漆配到钢框架");
      ② **采购小票只配"材料"叶子** —— 100% 是材料, 排除 人工/分包(治"电线配到分包商");
      ③ **rough/finish 由明细比对科目释义"中英文解释"分** —— 解释里界限写得很清楚
         (Romex/断路器→粗、插座面板/灯具→精细)。
    配不准的留 unmatched **交人工**(不瞎配)。复用 TradeSplit(以票面总额为锚, 各拆分求和=总额)。
    """
    res = TradeSplit()
    index = getattr(mapper, "index", None)
    sm = getattr(mapper, "_scope_matcher", None)
    if sm is None and index is not None:
        sm = ScopeMatcher(index)
        try:
            mapper._scope_matcher = sm  # 缓存: 多文件分析不重复建 idf
        except Exception:  # noqa: BLE001
            pass
    doc_type = str(getattr(document, "doc_type", "") or "").strip()
    materials_only = doc_type in ("", "采购小票")  # 采购小票/未知 → 只配材料叶子
    for it in getattr(document, "line_items", None) or []:
        desc = str(getattr(it, "description", "") or "")
        amt = _num(getattr(it, "amount", None)) or 0.0
        if not desc:
            continue
        ai_trade = str(getattr(it, "trade", "") or "").strip()
        if ai_trade == "非材料" or MISC_RE.search(desc):
            res.misc_amount = round(res.misc_amount + amt, 2)
            res.lines.append((desc, amt, "misc", ""))
            continue
        # ★AI 已按科目释义直接配到码(已核验在字典) → 原样采用, 跳过本地工种锁族 + TF-IDF。
        ai_code = str(getattr(it, "cost_code", "") or "").strip()
        ent = index.get(ai_code) if (ai_code and index is not None) else None
        if ent is not None:
            cd = getattr(ent, "description", "") or getattr(ent, "desc_zh", "")
            res.by_code[ai_code] = round(res.by_code.get(ai_code, 0.0) + amt, 2)
            res.code_desc[ai_code] = cd
            res.code_trade[ai_code] = "ai_dict"
            res.lines.append((desc, amt, "ai_dict", ai_code))
            continue
        internal = CN_TRADE_TO_INTERNAL.get(ai_trade, "")
        if not internal:
            kw, hits, _ = detect_trade(desc)
            internal = kw if (kw and hits >= 1) else ""
        fam = _family_prefix_for_trade(internal) if internal else None
        code = cdesc = ""
        if sm is not None:
            m = sm.match(
                desc, min_score=1.5, family_prefix=fam or None, materials_only=materials_only
            )
            if m:
                code, cdesc = m[0], m[1]
        if code:
            res.by_code[code] = round(res.by_code.get(code, 0.0) + amt, 2)
            res.code_desc[code] = cdesc
            res.code_trade[code] = internal or "leaf"
            res.lines.append((desc, amt, internal or "leaf", code))
        else:
            res.unmatched_amount = round(res.unmatched_amount + amt, 2)
            res.lines.append((desc, amt, "unmatched", ""))
    doc_total = _num(getattr(document, "total", None))
    if doc_total is not None:
        res.total = round(doc_total, 2)
        res.total_source = "document"
    else:
        res.total = None
        res.total_source = "sum"
    return res
