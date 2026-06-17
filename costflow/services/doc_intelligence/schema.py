"""文档智能 —— 统一结构化 schema + **代码做算术**校验(大改造III F)。

owner 铁律(回应「小模型会不会识别错」): 抽取约束成**固定 JSON schema**(减幻觉); 金额/合计/单方
一律**代码核对**, 不信模型算术; 对不上 → 低置信, 标人工复核。本模块定义结构 + 校验, 纯函数可单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

# 单项金额校验容差(绝对额或相对额, 取大者), 容浮点/四舍五入零头。
_ABS_TOL = 0.05
_REL_TOL = 0.005


@dataclass
class LineItem:
    description: str = ""
    quantity: Optional[float] = None
    unit_price: Optional[float] = None
    amount: Optional[float] = None
    trade: str = ""  # 云端 AI 逐行判的工种(中文, 如"电气"); 下游优先用它配码, 缺则关键词兜底
    # ★AI 按「科目释义」直接配到的 Cost Code(owner 2026-06-18: 字典就 277 码, 整本交 AI 对号)。
    # 已经过**代码核验**(必在科目释义字典里, 否则丢弃留空); 下游 split 优先用它, 缺/断网退本地匹配。
    cost_code: str = ""
    code_source: str = ""  # 配码来源: ai_dict(AI对释义) / 空(待下游本地匹配)


@dataclass
class ExtractedDocument:
    """模型/解析抽出的统一文档结构(发票/小票/合同等)。金额字段都是数值或 None。"""

    doc_type: str = ""  # 采购小票/发票/合同/报价单/其他(中文, AI 直接给; 旧: invoice/receipt/…)
    vendor: str = ""
    project: str = ""  # 文件里读到的项目名称(看到才有, 没有留空)
    date: str = ""
    currency: str = ""
    line_items: List[LineItem] = field(default_factory=list)
    total: Optional[float] = None
    # ★(7) 识别小票数量(照妖镜): 图中小票/发票张数 + 每张总金额。数量/金额不对 → 结果大概率不可信。
    receipt_count: Optional[int] = None
    receipts: List[float] = field(default_factory=list)
    raw_text: str = ""
    source_path: str = ""
    # 本次"读取方式"(给用户看的铁证): 「云端 AI 视觉」/「本地 OCR(云端未启用)」/「本地 OCR(云端失败:…)」
    # /「本地文字层」/「结构化直读」。owner 屡问"到底走没走云端" → 让结果弹窗直接写明, 不再靠猜。
    read_source: str = ""


@dataclass
class ValidationResult:
    ok: bool
    confidence: float  # 0..1, 1=代码核对全过
    issues: List[str] = field(default_factory=list)
    computed_total: Optional[float] = None


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(_ABS_TOL, _REL_TOL * max(abs(a), abs(b)))


def _num(x) -> Optional[float]:
    if x is None:
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip() or 0.0)
    except (TypeError, ValueError):
        return None


def line_amount(item: LineItem) -> Optional[float]:
    """该行的权威金额: 有 amount 用 amount; 否则 quantity×unit_price; 都缺 → None。"""
    amt = _num(item.amount)
    if amt is not None:
        return amt
    q, p = _num(item.quantity), _num(item.unit_price)
    if q is not None and p is not None:
        return round(q * p, 2)
    return None


def validate_document(doc: ExtractedDocument) -> ValidationResult:
    """**代码做算术**校验抽取结果: ① 每行 quantity×unit_price ?= amount ② 各行金额之和 ?= total。

    每发现一处对不上记一条 issue 并降置信; 无可校验项(缺金额)→ 置信 0.5(需人工看)。
    """
    issues: List[str] = []
    items = doc.line_items or []
    checkable = 0
    # ① 行内 数量×单价 vs 金额。
    for i, it in enumerate(items):
        q, p, a = _num(it.quantity), _num(it.unit_price), _num(it.amount)
        if q is not None and p is not None and a is not None:
            checkable += 1
            if not _close(q * p, a):
                issues.append(f"第{i + 1}行 数量×单价={q * p:,.2f} 与金额={a:,.2f} 不符")
    # ② 各行金额之和 vs total。
    amounts = [line_amount(it) for it in items]
    have = [a for a in amounts if a is not None]
    computed_total = round(sum(have), 2) if have else None
    total = _num(doc.total)
    if computed_total is not None and total is not None:
        checkable += 1
        if not _close(computed_total, total):
            issues.append(f"各行合计={computed_total:,.2f} 与文档总额={total:,.2f} 不符")

    if checkable == 0:
        # 没有可代码核对的算术项(模型只给了文字) → 中等置信, 提示人工复核。
        return ValidationResult(
            ok=False,
            confidence=0.5,
            issues=["无可代码校验的金额项，建议人工复核"],
            computed_total=computed_total,
        )
    confidence = max(0.0, 1.0 - 0.34 * len(issues))
    return ValidationResult(
        ok=not issues,
        confidence=round(confidence, 2),
        issues=issues,
        computed_total=computed_total,
    )


# ---------------------------------------------------------------------------
# 对账判定(F-M2/M4) —— 系统识别值 vs 文件/AI 推断值 的逐字段比对结果。
# ---------------------------------------------------------------------------

VERDICT_OK = "ok"  # ✅ 系统值与 AI 值一致
VERDICT_WARN = "warn"  # ⚠️ 存疑/低置信, 需人看(不默认勾)
VERDICT_MISMATCH = "mismatch"  # ❌ 明确不一致, AI 提议改(默认勾)
VERDICT_MISSING = "missing"  # ▫ 系统没值而 AI 有提议(默认勾)


@dataclass
class ReconItem:
    """一行某字段的对账结果(供 req1 审阅弹窗: 左=系统值 / 中=AI提议值 / 右=勾选)。

    ``field`` = 内部列键(如 sw_cost_code/sw_project_addr/sw_split_amount/payee);
    ``label`` = 给人看的中文名; ``system_value`` = 系统当前识别值; ``ai_value`` = 文件/嵌入/模型
    推断的建议值; ``verdict`` ∈ {ok,warn,mismatch,missing}; ``confidence`` 0..1;
    ``writable`` = 是否允许勾选写回(白名单内才 True); ``checked`` = 默认是否勾上。
    铁律: 写回只在 owner 勾选后发生; 金额等仍以代码/人工为准。"""

    field: str = ""
    label: str = ""
    system_value: str = ""
    ai_value: str = ""
    verdict: str = VERDICT_OK
    confidence: float = 1.0
    reason: str = ""
    writable: bool = False
    checked: bool = False


def recon_status(items: List["ReconItem"]) -> str:
    """汇总一组 ReconItem 的总体状态: 有 mismatch→mismatch; 有 warn/missing→warn; 否则 ok。"""
    its = list(items or [])
    if any(it.verdict == VERDICT_MISMATCH for it in its):
        return VERDICT_MISMATCH
    if any(it.verdict in (VERDICT_WARN, VERDICT_MISSING) for it in its):
        return VERDICT_WARN
    return VERDICT_OK
