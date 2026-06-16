"""大改造III F(小票工种分类): detect_trade / classify_receipt + 弹窗主码选择(逐行 vs 整票工种)。"""

from __future__ import annotations

from costflow.services.doc_intelligence.receipt_classify import (
    TradeResult,
    classify_receipt,
    detect_trade,
    split_by_leaf,
    split_by_trade,
)
from costflow.services.doc_intelligence.review import build_record_review
from costflow.services.doc_intelligence.schema import ExtractedDocument, LineItem
from costflow.services.doc_intelligence.semantic_map import MappedLine, MappingResult


class FakeMapper:
    """map_text 据 query 工种词返回码; map_document 返回注入的 MappingResult。"""

    def __init__(self, result=None):
        self._r = result

    def map_text(self, text):
        t = str(text).lower()
        if "electrical" in t or "电气" in t:
            return ("26-00-0000", "电气工程", 0.8, "literal")
        if "plumbing" in t or "水暖" in t:
            return ("22-00-0000", "给排水", 0.8, "literal")
        if "stucco" in t or "抹灰" in t:
            return ("07-24-0000", "抹灰工程", 0.8, "literal")
        return ("", "", 0.0, "unmatched")

    def map_document(self, document):
        return self._r


def test_detect_trade_electrical():
    trade, hits, _ = detect_trade("SIEMENS breaker 20A GFCI outlet decora switch")
    assert trade == "electrical" and hits >= 3


def test_detect_trade_plumbing_even_concatenated():
    # OCR 把字粘一起也能认(pvc/coupling 子串)。
    trade, hits, _ = detect_trade("NDSCouplingWhitePVC8in.HubxHub")
    assert trade == "plumbing" and hits >= 2


def test_detect_trade_none_for_non_construction():
    trade, hits, _ = detect_trade("Pacifico beer Atm fee State tax CRV")
    assert trade == "" and hits == 0


def test_classify_receipt_maps_to_code():
    r = classify_receipt("breaker outlet GFCI siemens switch wire conduit", FakeMapper())
    assert r is not None and r.trade == "electrical" and r.code == "26-00-0000"


def test_classify_receipt_below_min_hits_returns_none():
    assert classify_receipt("one paint can only", FakeMapper(), min_hits=2) is None


def test_review_low_coverage_uses_trade():
    # 逐行覆盖低(一条侥幸命中)+ 有整票工种 → 用工种码, 不用侥幸的逐行码。
    doc = ExtractedDocument(raw_text="breaker outlet gfci")
    mapping = MappingResult(
        lines=[MappedLine("Charged", 219.0, "11-11-0036", "充电桩", 0.8, "literal")],
        by_code={"11-11-0036": 219.0},
        unmatched_amount=12000.0,
        total=12219.0,
        receipt_trade=TradeResult(
            trade="electrical", code="26-00-0000", desc="电气工程", hits=3, score=0.8
        ),
    )
    rv = build_record_review(5, {"cost_code": ""}, doc, FakeMapper(mapping))
    cc = next(it for it in rv.items if it.field == "sw_cost_code")
    assert cc.ai_value.startswith("26-00-0000")


def test_review_high_coverage_uses_per_line():
    # 覆盖 100%(干净明细票) → 用逐行主码, 即便整票工种判成别的。
    doc = ExtractedDocument(raw_text="stucco materials")
    mapping = MappingResult(
        lines=[MappedLine("Stucco", 18015.0, "07-24-0000", "抹灰工程", 0.8, "literal")],
        by_code={"07-24-0000": 18015.0},
        unmatched_amount=0.0,
        total=18015.0,
        receipt_trade=TradeResult(
            trade="electrical", code="26-00-0000", desc="电气", hits=2, score=0.8
        ),
    )
    rv = build_record_review(5, {"cost_code": ""}, doc, FakeMapper(mapping))
    cc = next(it for it in rv.items if it.field == "sw_cost_code")
    assert cc.ai_value.startswith("07-24-0000")


def test_review_low_coverage_no_trade_gives_no_proposal():
    # 覆盖低又判不出工种(杂乱小票) → 不瞎报, 无 Cost Code 建议(交人工)。
    doc = ExtractedDocument(raw_text="misc hardware screws")
    mapping = MappingResult(
        lines=[MappedLine("Charged", 219.0, "11-11-0036", "充电桩", 0.8, "literal")],
        by_code={"11-11-0036": 219.0},
        unmatched_amount=12000.0,
        total=12219.0,
        receipt_trade=None,
    )
    rv = build_record_review(5, {"cost_code": "X"}, doc, FakeMapper(mapping))
    assert not any(it.field == "sw_cost_code" for it in rv.items)


# --------------------------------------------------------------------------- #
# 多工种拆分 + ★对账铁律(各拆分求和必 = 总额)
# --------------------------------------------------------------------------- #
def _mixed_doc(total):
    """混工种票: 电气100 + 水暖200 + 非材料10 + 认不出5(各行合计=315)。"""
    return ExtractedDocument(
        total=total,
        line_items=[
            LineItem(description="SIEMENS BREAKER OUTLET 20A", amount=100.0),
            LineItem(description="PVC PIPE COUPLING 2IN", amount=200.0),
            LineItem(description="BOTTLE WATER 24PK", amount=10.0),
            LineItem(description="VARA REPAIR MARKER KIT", amount=5.0),
        ],
    )


def test_split_by_trade_multi_code():
    # 一张票拆成多个 Cost Code, 各算各钱 + 非材料 + 认不出 各归各桶。
    split = split_by_trade(_mixed_doc(350.0), FakeMapper())
    assert split.by_code == {"26-00-0000": 100.0, "22-00-0000": 200.0}
    assert split.misc_amount == 10.0
    assert split.unmatched_amount == 5.0


def test_split_by_trade_balances_to_total():
    # ★铁律: 各码 + 非材料 + 认不出 + 税费差额 == 票面总额(恒成立)。
    split = split_by_trade(_mixed_doc(350.0), FakeMapper())
    assert split.assigned_total == 315.0  # 各行合计(税前)
    assert split.anchor_total == 350.0  # 票面总额(锚)
    assert split.residual == 35.0  # 税费及差额 = 350 - 315
    checksum = round(
        sum(split.by_code.values()) + split.misc_amount + split.unmatched_amount + split.residual, 2
    )
    assert checksum == split.anchor_total  # 求和 == 总额
    assert not split.balanced  # 票面含税 → 有残差


def test_split_by_trade_no_total_falls_back_to_sum():
    # 票上没读到总额 → 锚点退回各行合计, 残差=0, 标注来源=sum(提示可能漏税/漏行)。
    split = split_by_trade(_mixed_doc(None), FakeMapper())
    assert split.total is None and split.total_source == "sum"
    assert split.anchor_total == 315.0
    assert split.residual == 0.0 and split.balanced


def test_allocated_by_code_sums_to_total_exactly():
    # 备选口径: 税费按比例摊进各码 → 各码 + 非材料 + 认不出 精确 == 总额(最后一码吃零头)。
    split = split_by_trade(_mixed_doc(350.0), FakeMapper())
    alloc = split.allocated_by_code()
    full = round(sum(alloc.values()) + split.misc_amount + split.unmatched_amount, 2)
    assert full == 350.0
    assert set(alloc) == {"26-00-0000", "22-00-0000"}  # 只摊到工种码


def test_split_by_trade_zero_total_no_crash():
    # 边角: 全空票不崩, 残差=0。
    split = split_by_trade(ExtractedDocument(line_items=[]), FakeMapper())
    assert split.by_code == {} and split.residual == 0.0 and split.allocated_by_code() == {}


def test_review_section_shows_allocated_trade_split():
    # ★复核弹窗 section② 显示多工种拆分(税费摊入各码), 文字含"票面总额"且实际求和=总额。
    doc = _mixed_doc(350.0)
    ts = split_by_trade(doc, FakeMapper())
    mapping = MappingResult(by_code=dict(ts.by_code), total=350.0, trade_split=ts)
    rv = build_record_review(7, {"cost_code": ""}, doc, FakeMapper(mapping))
    cc = rv.sections["cost_code"]
    assert "多工种拆分" in cc and "票面总额" in cc
    assert "26-00-0000" in cc and "22-00-0000" in cc
    alloc = ts.allocated_by_code()
    full = round(sum(alloc.values()) + ts.misc_amount + ts.unmatched_amount, 2)
    assert full == 350.0  # 各码(含税) + 非材料 + 认不出 = 票面总额


# ---- AI-trade 升级: 优先用云端 AI 逐行判的工种(中文)配码, 关键词兜底 ----
def test_split_prefers_ai_trade_over_keyword():
    # 描述里**没有**电气关键词, 但 AI 判"电气" → 仍配到电气码(AI 工种优先, 关键词漏的它补上)。
    doc = ExtractedDocument(
        total=100.0,
        line_items=[LineItem(description="MAESTRO VAC SEN SWITCH EM", amount=100.0, trade="电气")],
    )
    split = split_by_trade(doc, FakeMapper())
    assert split.by_code.get("26-00-0000") == 100.0
    assert split.unmatched_amount == 0.0


def test_split_ai_trade_feihecailiao_to_misc():
    doc = ExtractedDocument(
        total=10.0, line_items=[LineItem(description="SOMETHING", amount=10.0, trade="非材料")]
    )
    split = split_by_trade(doc, FakeMapper())
    assert split.misc_amount == 10.0
    assert not split.by_code


def test_split_keyword_fallback_when_no_ai_trade():
    # 没有 AI 工种(trade 空)→ 退回关键词: breaker/outlet → electrical(老行为保持)。
    doc = ExtractedDocument(
        total=50.0, line_items=[LineItem(description="SIEMENS breaker outlet gfci", amount=50.0)]
    )
    split = split_by_trade(doc, FakeMapper())
    assert split.by_code.get("26-00-0000") == 50.0


def test_split_unmapped_ai_trade_no_keyword_is_unmatched():
    # AI 判"五金杂项"(不在 CN→CSI 映射)+ 描述无关键词 → 交人工(unmatched), 不瞎配。
    doc = ExtractedDocument(
        total=20.0,
        line_items=[LineItem(description="GENERIC THING", amount=20.0, trade="五金杂项")],
    )
    split = split_by_trade(doc, FakeMapper())
    assert split.unmatched_amount == 20.0
    assert not split.by_code


# --- split_by_leaf: 配到叶子码(限族 + 只材料 + 解释分 rough/finish), owner 2026-06-16 ---


class _LeafEnt:
    def __init__(self, code, en, zh, scope_en="", scope_zh=""):
        self.code = code
        self.description = en
        self.desc_zh = zh
        self.scope_en = scope_en
        self.scope_zh = scope_zh


class _LeafIndex:
    def __init__(self, ents):
        self.ordered = ents

    def get(self, code):
        return next((e for e in self.ordered if e.code == str(code)), None)


class _LeafMapper:
    def __init__(self, index):
        self.index = index


def _elec_index():
    """假科目释义: 电气 rough/finish 的 材料/人工/分包 叶子 + 解释文本(分 rough/finish 的关键词)。"""
    return _LeafIndex(
        [
            _LeafEnt("26-00-0000", "Electrical", "电气工程"),
            _LeafEnt("26-05-0000", "Rough Electrical", "粗电气工程", "wiring conduit cable romex"),
            _LeafEnt(
                "26-05-0010",
                "Rough Electrical Labor",
                "粗电气人工",
                "labor installing romex conduit cable",
            ),
            _LeafEnt(
                "26-05-0020",
                "Rough Electrical Materials",
                "粗电气材料",
                "cables romex conduit junction boxes panels breakers wire connectors",
            ),
            _LeafEnt(
                "26-05-0030",
                "Rough Electrical Subcontractors",
                "粗电气分包",
                "subcontractor rough electrical romex conduit",
            ),
            _LeafEnt(
                "26-08-0020",
                "Finish Electrical Materials",
                "精细电气材料",
                "light fixtures switches outlet plates ceiling fans decorative panel covers",
            ),
            _LeafEnt(
                "22-05-0020",
                "Rough Plumbing Materials",
                "粗管道材料",
                "pvc pipe fittings copper supply",
            ),
        ]
    )


def test_leaf_romex_to_rough_material_not_labor_or_sub():
    # ROMEX/conduit 解释命中 rough; 采购小票 → 只配"材料"叶子, 排除 人工(-0010)/分包(-0030)。
    doc = ExtractedDocument(
        doc_type="采购小票",
        total=100.0,
        line_items=[LineItem(description="12-2 ROMEX WIRE CONDUIT", amount=100.0, trade="电气")],
    )
    split = split_by_leaf(doc, _LeafMapper(_elec_index()))
    assert split.by_code == {"26-05-0020": 100.0}


def test_leaf_outlet_to_finish_by_scope():
    # 插座/开关/面板 在"精细电气"解释里 → 配到 finish 材料叶子(靠解释文本分 rough/finish)。
    doc = ExtractedDocument(
        doc_type="采购小票",
        total=80.0,
        line_items=[
            LineItem(description="DECORA OUTLET PLATES SWITCHES", amount=80.0, trade="电气")
        ],
    )
    split = split_by_leaf(doc, _LeafMapper(_elec_index()))
    assert split.by_code == {"26-08-0020": 80.0}


def test_leaf_family_lock_no_cross_trade():
    # AI 判电气 → 只在 26 族配; 给个像水暖的明细但标电气 → 绝不串到 22(配不上 → 交人工)。
    doc = ExtractedDocument(
        doc_type="采购小票",
        total=50.0,
        line_items=[LineItem(description="PVC PIPE FITTING COPPER", amount=50.0, trade="电气")],
    )
    split = split_by_leaf(doc, _LeafMapper(_elec_index()))
    assert "22-05-0020" not in split.by_code
    assert split.unmatched_amount == 50.0


def test_leaf_balances_to_total():
    # 各拆分 + 税费差额 求和必须 = 总额(owner 铁律)。
    doc = ExtractedDocument(
        doc_type="采购小票",
        total=200.0,
        line_items=[
            LineItem(description="ROMEX WIRE CONDUIT", amount=120.0, trade="电气"),
            LineItem(description="DECORA OUTLET PLATES", amount=60.0, trade="电气"),
        ],
    )
    split = split_by_leaf(doc, _LeafMapper(_elec_index()))
    alloc = split.allocated_by_code()
    assert round(sum(alloc.values()), 2) == 200.0
