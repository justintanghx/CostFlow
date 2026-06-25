"""文档智能 —— 文字抽取纯函数(大改造III F; 2026-06-24 瘦身)。

2026-06-24 大改造: 删「图片/扫描 OCR 分流 + 多模态模型 + ``extract_document`` 总入口」(本地 OCR
整套已退役)。**本模块只保留与 Qt/DB 无关的纯函数**: 文字层抽取(``read_digital_text``)、结构化
读取(``read_structured``)、规则解析(``parse_text_document``)、模型 JSON 解析(``parse_model_json``/
``_extract_json_object``)与噪声正则(``_NOISE_RE``, 被 ``cloud_ai`` 复用)。新「云端 AI 造价分析」
读附件见 ``services.ai_cost_analysis``。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, List, Optional

from .dispatch import SourceKind
from .schema import ExtractedDocument, LineItem, ValidationResult

# 约束模型输出的固定 JSON schema 提示(减幻觉; 只要语言/结构, 不要它算总额——代码会重算)。
EXTRACTION_PROMPT = (
    "你是财务文档信息抽取器。只输出一个 JSON 对象, 不要解释、不要 markdown 代码块。"
    "字段: doc_type(invoice/receipt/contract/statement/other), vendor(字符串), date(YYYY-MM-DD), "
    "currency(如 USD/CNY), line_items(数组, 每项 {description, quantity, unit_price, amount}), "
    "total(数字)。缺失字段给空字符串或 null。金额只抄原值、不要自己计算。\n\n文档内容:\n"
)

ModelCaller = Callable[[str, Optional[str]], str]


@dataclass
class ExtractionResult:
    kind: SourceKind
    document: Optional[ExtractedDocument] = None
    rows: Optional[list] = None  # 结构化文件的行(list[list])
    validation: Optional[ValidationResult] = None
    needs_model: bool = False  # 该文件需本地模型但未提供 → 提示装 Ollama
    error: str = ""
    ocr_text: str = ""  # 图片/扫描件 OCR 出的整页文字(供缓存 + 全文搜索 M5)


def _to_num(x):
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def _extract_json_object(text: str) -> dict:
    """从模型输出里抠出第一个平衡的 ``{...}`` 并解析; 失败返回 {}(模型加了前后缀也能容)。"""
    s = str(text or "")
    # 去掉 ```json ... ``` 包裹。
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.DOTALL)
    if fence:
        s = fence.group(1)
    start = s.find("{")
    if start < 0:
        return {}
    depth = 0
    for i in range(start, len(s)):
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start : i + 1])
                except (ValueError, TypeError):
                    return {}
    return {}


def parse_model_json(text: str, *, source_path: str = "", raw_text: str = "") -> ExtractedDocument:
    """把模型 JSON 文本映射成 ``ExtractedDocument``(健壮于多余文字/缺字段/格式抖动)。"""
    obj = _extract_json_object(text)
    items: List[LineItem] = []
    for li in obj.get("line_items") or []:
        if not isinstance(li, dict):
            continue
        items.append(
            LineItem(
                description=str(li.get("description") or ""),
                quantity=_to_num(li.get("quantity")),
                unit_price=_to_num(li.get("unit_price")),
                amount=_to_num(li.get("amount")),
            )
        )
    return ExtractedDocument(
        doc_type=str(obj.get("doc_type") or ""),
        vendor=str(obj.get("vendor") or ""),
        date=str(obj.get("date") or ""),
        currency=str(obj.get("currency") or ""),
        line_items=items,
        total=_to_num(obj.get("total")),
        raw_text=raw_text,
        source_path=source_path,
    )


# --- 规则抽取(无模型时的纯代码兜底, F-M1) ---
# "像钱"的数额: $前缀整数 / 带千分位 / 两位小数(不匹配裸整数, 避开数量/年份等噪声)。
_MONEY_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+\.\d{2}")
_DATE_RE = re.compile(r"\b(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})\b")
_TOTAL_HINT = re.compile(
    r"(grand total|total due|balance due|amount due|total|balance|合\s*计|总\s*计|总\s*额|应\s*付)",
    re.I,
)
_SUBTOTAL_RE = re.compile(r"sub\s*total|小\s*计", re.I)
# 付款/找零行(不是采购明细, 不计入 line_items, 否则与合计重复双计)。
_PAYMENT_RE = re.compile(
    r"credit|debit|\bcash\b|\bchange\b|tender|visa|master|amex|\bpaid\b|payment|找零|实付|现金|刷卡",
    re.I,
)
# total 关键词行里这些不是真合计(节省/折扣/税/找零/件数), 排除以免把合计取成 0 或错值。
_TOTAL_EXCLUDE = re.compile(
    r"saving|discount|\btax\b|change|tender|item|qty|quantity|节省|折扣|找零", re.I
)
# 噪声行(零售小票常见): 退款额追踪/会员优惠/单价标/门店信息 —— 不是采购明细, 不计入 line_items。
_NOISE_RE = re.compile(
    r"max\s*refund|refund\s*value|pro\s*xtra|preferred\s*pric|instant\s*(vol\s*)?sav|"
    r"member\s*statement|returns?\s*(require|reguire)|sales\s*receipt|store\s*#|salesperson|"
    r"terminal|cashier|loyalty|rewards?\b|^\s*/\s*(each|piece|roll|ea|bag|box|ft|lb|gal)\b|"
    r"\bsavings\b|节省|优惠|折扣",
    re.I,
)


def _money_in(text: str) -> List[float]:
    out: List[float] = []
    for m in _MONEY_RE.finditer(str(text or "")):
        v = _to_num(m.group(0))
        if v is not None:
            out.append(v)
    return out


def parse_text_document(text: str, *, source_path: str = "") -> ExtractedDocument:
    """无模型时的规则抽取: 从 OCR/文字层文本启发式抽 vendor/date/currency/total/line_items。

    诚实边界(回应 owner "一口价小票怎么拆"): 规则抽取是"够用的第一遍"; 金额仍由
    ``validate_document`` 代码核对, 抽不准/一口价无明细的项在对账阶段会标⚠️交人确认。"""
    raw = str(text or "")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    # vendor: 前几行里第一条"像名字"(字母为主、非纯数字/日期)的行。
    vendor = ""
    for ln in lines[:6]:
        if _DATE_RE.search(ln):
            continue
        letters = sum(c.isalpha() for c in ln)
        if letters >= 3 and letters >= len(ln) * 0.4:
            vendor = ln
            break
    # date: 全文第一个日期样式。
    date = ""
    for ln in lines:
        m = _DATE_RE.search(ln)
        if m:
            date = m.group(1)
            break
    # currency
    if "$" in raw or re.search(r"\bUSD\b", raw, re.I):
        currency = "USD"
    elif "¥" in raw or "￥" in raw or re.search(r"\b(CNY|RMB)\b", raw, re.I):
        currency = "CNY"
    else:
        currency = ""
    # total: 取"合计/total"关键词行(排除 subtotal/小计)的金额; 关键词行本身无金额则看下一行
    # (竖排小票 "Total\n$33.23")。**找不到明确合计就留空, 绝不拿全文最大额瞎猜**(否则会抓到
    # 订单号/电话号里的大数字, 真实票据实测教训)。
    labeled: List[float] = []
    for i, ln in enumerate(lines):
        if not _TOTAL_HINT.search(ln) or _SUBTOTAL_RE.search(ln) or _TOTAL_EXCLUDE.search(ln):
            continue
        amts = _money_in(ln)
        if not amts and i + 1 < len(lines):
            amts = _money_in(lines[i + 1])
        amts = [a for a in amts if a > 0]
        if amts:
            labeled.append(max(amts))
    total = max(labeled) if labeled else None
    # line_items: 行内既有描述又有金额 → 末尾金额当行额; 描述行(有字无钱)后紧跟纯金额行 → 配对
    # (竖排小票 "Pacifico 18\n28.99")。合计/小计行不当明细。
    items: List[LineItem] = []
    n = len(lines)
    i = 0
    while i < n:
        ln = lines[i]
        if (
            _TOTAL_HINT.search(ln)
            or _SUBTOTAL_RE.search(ln)
            or _PAYMENT_RE.search(ln)
            or _NOISE_RE.search(ln)
        ):
            i += 1
            continue
        amts = _money_in(ln)
        desc = _MONEY_RE.sub("", ln).strip(" .:-\t|")
        desc_letters = sum(c.isalpha() for c in desc)
        if amts and desc_letters >= 2:
            items.append(LineItem(description=desc, amount=amts[-1]))
            i += 1
            continue
        if not amts and desc_letters >= 2 and i + 1 < n:
            nxt = lines[i + 1]
            nxt_amts = _money_in(nxt)
            nxt_desc = _MONEY_RE.sub("", nxt).strip(" .:-\t|")
            if nxt_amts and sum(c.isalpha() for c in nxt_desc) <= 1 and not _TOTAL_HINT.search(nxt):
                items.append(LineItem(description=desc, amount=nxt_amts[-1]))
                i += 2
                continue
        i += 1
    return ExtractedDocument(
        doc_type="receipt",
        vendor=vendor,
        date=date,
        currency=currency,
        line_items=items,
        total=total,
        raw_text=raw,
        source_path=source_path,
    )


def read_structured(path: str) -> list:
    """读 xlsx/csv 成行(list[list])。openpyxl/内置 csv; 缺库或读失败抛给上层。"""
    p = str(path or "")
    low = p.lower()
    if low.endswith((".csv", ".tsv")):
        import csv

        delim = "\t" if low.endswith(".tsv") else ","
        with open(p, newline="", encoding="utf-8-sig") as f:
            return [list(r) for r in csv.reader(f, delimiter=delim)]
    from openpyxl import load_workbook

    wb = load_workbook(p, data_only=True, read_only=True)
    ws = wb[wb.sheetnames[0]]
    return [[c for c in row] for row in ws.iter_rows(values_only=True)]


def read_digital_text(path: str) -> str:
    """抽数字文档文字层(PDF→pymupdf优先/pdfplumber补充, docx→python-docx, 否则纯文本)。

    ★owner 真机报障(2026-06-26)根因: ``pdfplumber`` **未随软件打包**(计划要求但实际未装), 原来
    PDF 一律抽空 → 有文字层的小票(如 Home Depot 收据)被 ``read_attachment_payload`` 误判成扫描件
    转图片走视觉, 视觉硬限 1024 token 易截断 → 识别返回空。修: PDF **优先用已打包的 pymupdf(fitz)**
    抽文字层(``rasterize_pdf`` 也用它, 必在), pdfplumber 仅作可选补充。无文字层(真扫描件)→ 空串,
    上层再转图片视觉。缺库/失败 → 空串(降级)。
    """
    p = str(path or "")
    low = p.lower()
    try:
        if low.endswith(".pdf"):
            return _read_pdf_text_layer(p)
        if low.endswith(".docx"):
            import docx

            return "\n".join(par.text for par in docx.Document(p).paragraphs)
        if low.endswith((".txt", ".md", ".rtf")):
            with open(p, encoding="utf-8", errors="replace") as f:
                return f.read()
    except Exception:  # noqa: BLE001 — 抽文字失败按空串降级, 上层可转图片 OCR 或提示
        return ""
    return ""


def _read_pdf_text_layer(p: str) -> str:
    """PDF 文字层: 先 pymupdf(fitz, 随包必有), 再 pdfplumber(开发环境可选补充)。都取不到 → 空串。"""
    # 1) pymupdf(fitz) —— 软件已打包(rasterize_pdf 依赖它), 抽文字层稳定。
    try:
        import fitz  # PyMuPDF

        doc = fitz.open(p)
        try:
            text = "\n".join((doc[i].get_text("text") or "") for i in range(doc.page_count))
        finally:
            doc.close()
        if text.strip():
            return text
    except Exception:  # noqa: BLE001 — 缺库/读失败 → 试下一个
        pass
    # 2) pdfplumber —— 若环境装了(表格类 PDF 抽得更整齐), 作补充; 没装就跳过(不再因此抽空)。
    try:
        import pdfplumber

        with pdfplumber.open(p) as pdf:
            text = "\n".join((page.extract_text() or "") for page in pdf.pages)
        if text.strip():
            return text
    except Exception:  # noqa: BLE001
        pass
    return ""
