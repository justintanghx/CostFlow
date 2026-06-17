"""文档智能 —— 抽取流水线(大改造III F)。

按三类分流取数 → 统一 ``ExtractedDocument`` → ``validate_document`` 代码校验:
  * 结构化(xlsx/csv): 直接读成行, **无需模型**;
  * 数字文档(PDF/Word/txt): 抽文字层(pdfplumber/python-docx 缺则降级), 有模型则结构化, 无则规则抽取;
  * 图片/扫描: **OCR(RapidOCR)当眼睛读字**(F-M1 修复, 本机多模态跑不动) → 模型(若有)或规则
    抽取结构; 无文字层扫描 PDF 经 pymupdf 栅格化后 OCR; 既无 OCR 又无模型 → ``needs_model``, 不崩。

``model_caller`` = ``Callable[[prompt, image_path|None], str]``(返回模型 JSON 文本), 由控制层用
``local_ai.build_local_provider`` 包一层注入; 本模块对它只做调用 + 解析, 便于 mock 单测。
``ocr_provider`` = ``OcrProvider``(见 ``ocr.py``); 图片/扫描件先 OCR 出文字再交模型/规则。
铁律: 模型只产「语言/结构」, OCR 只产「文字」, 金额算术由 ``schema.validate_document`` 用代码核对。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .dispatch import SourceKind, classify_source
from .schema import ExtractedDocument, LineItem, ValidationResult, validate_document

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
    """抽数字文档文字层(pdfplumber→pdf, python-docx→docx, 否则纯文本)。缺库/失败 → 空串(降级)。"""
    p = str(path or "")
    low = p.lower()
    try:
        if low.endswith(".pdf"):
            import pdfplumber

            with pdfplumber.open(p) as pdf:
                return "\n".join((page.extract_text() or "") for page in pdf.pages)
        if low.endswith(".docx"):
            import docx

            return "\n".join(par.text for par in docx.Document(p).paragraphs)
        if low.endswith((".txt", ".md", ".rtf")):
            with open(p, encoding="utf-8", errors="replace") as f:
                return f.read()
    except Exception:  # noqa: BLE001 — 抽文字失败按空串降级, 上层可转图片 OCR 或提示
        return ""
    return ""


def extract_with_model(
    text: str, model_caller: ModelCaller, *, image_path: Optional[str] = None, source_path: str = ""
) -> ExtractedDocument:
    prompt = EXTRACTION_PROMPT + (text or "")
    raw = model_caller(prompt, image_path)
    return parse_model_json(raw, source_path=source_path, raw_text=text)


def _structure_text(
    text: str,
    model_caller: Optional[ModelCaller],
    *,
    source_path: str = "",
) -> ExtractedDocument:
    """文字 → ExtractedDocument: 有模型走模型结构化(更准), 失败/无模型走规则抽取(纯代码)。"""
    if model_caller is not None and str(text or "").strip():
        try:
            return extract_with_model(text, model_caller, source_path=source_path)
        except Exception:  # noqa: BLE001 — 模型失败(没起/超时/乱答)降级到规则, 不让识别整体崩
            pass
    return parse_text_document(text, source_path=source_path)


def _ocr_pdf_text(path: str, ocr_provider) -> str:
    """无文字层扫描 PDF → pymupdf 栅格化各页 → OCR 拼成整篇文字(临时图用完即删)。"""
    from .ocr import rasterize_pdf

    texts: List[str] = []
    for img in rasterize_pdf(path):
        try:
            texts.append(ocr_provider.ocr_image(img).text)
        except Exception:  # noqa: BLE001 — 单页 OCR 失败跳过
            pass
        finally:
            try:
                os.remove(img)
            except OSError:
                pass
    return "\n".join(texts)


def _merge_vision_pages(docs) -> Optional[ExtractedDocument]:
    """多页 PDF 逐页云视觉结果 → 合并成一个 ``ExtractedDocument``: 明细跨页拼接; 合计取最大(多页小票
    合计常在末页、也是最大那个); 头部字段(供应商/项目/日期/币种/类型)首页优先、空则后页补。单页直返。"""
    docs = [d for d in docs if d is not None]
    if not docs:
        return None
    base = docs[0]
    if len(docs) == 1:
        return base
    items: list = []
    for d in docs:
        items.extend(getattr(d, "line_items", []) or [])
    base.line_items = items
    totals = [getattr(d, "total", None) for d in docs if getattr(d, "total", None) is not None]
    if totals:
        base.total = max(totals)
    for attr in ("vendor", "project", "date", "currency", "doc_type"):
        if not getattr(base, attr, ""):
            for d in docs[1:]:
                v = getattr(d, attr, "")
                if v:
                    setattr(base, attr, v)
                    break
    base.raw_text = "\n".join(str(getattr(d, "raw_text", "") or "") for d in docs)
    return base


def _vision_read_pdf(path: str, vision_eye) -> Optional[ExtractedDocument]:
    """PDF → 栅格化各页 → **逐页交云视觉**读 → 合并。临时图用完即删; 失败/无结果 → None(上层落回本地)。"""
    from .ocr import rasterize_pdf

    imgs = list(rasterize_pdf(path))
    docs = []
    try:
        for img in imgs:
            try:
                docs.append(vision_eye.read_document(img))
            except Exception as e:  # noqa: BLE001 — 单页云视觉失败跳过, 其它页照读
                print(f"cloud vision page failed: {e}")
    finally:
        for img in imgs:
            try:
                os.remove(img)
            except OSError:
                pass
    return _merge_vision_pages(docs)


def extract_document(
    path: str,
    *,
    model_caller: Optional[ModelCaller] = None,
    ocr_provider=None,
    vision_eye=None,
) -> ExtractionResult:
    """单文件 → ExtractionResult(三类分流)。

    F-M1 修复: 图片/扫描件改由 ``ocr_provider``(RapidOCR)当**眼睛**读出文字, 再交模型(若有)
    或规则抽取结构 —— 模型不再需要"看图"(本机多模态看不了)。结构化文件无需任何模型/OCR;
    数字文档优先抽文字层, 无文字层(扫描 PDF)再走 OCR。``ocr_provider`` 缺省 None(优雅降级)。

    ``vision_eye``(可选, 见 ``vision_eye.py``): owner 选了"云视觉读小票"时, **图片**优先交云端 AI
    视觉读(卷边照片比本地 OCR 准); 云视觉失败 → 自动退回本地 OCR, **绝不中断**。
    """
    kind = classify_source(path)
    if kind == SourceKind.STRUCTURED:
        try:
            rows = read_structured(path)
        except Exception as e:  # noqa: BLE001
            return ExtractionResult(kind=kind, error=f"读结构化文件失败: {e}")
        return ExtractionResult(kind=kind, rows=rows)
    if kind == SourceKind.DIGITAL_DOC:
        # owner 决策(2026-06-17): 小票/发票"读取"优先走云端 AI 视觉 —— 本地规则解析对真实小票太脆,
        # 会把干净文字也解析成一锅粥(把 "/ each $12.76" 单价行当商品、供应商取成 "Customer Receipt"、
        # 合计抓不到)。PDF 先栅格化再**逐页**交云视觉; 失败/没配/没登录 → 自动落回原文字层/OCR/规则,
        # 绝不中断。docx/txt 非视觉文档仍走文字层。
        vis_note = ""
        is_pdf = str(path).lower().endswith(".pdf")
        if vision_eye is not None and is_pdf and vision_eye.is_available():
            try:
                doc = _vision_read_pdf(path, vision_eye)
                if doc is not None:
                    doc.read_source = "云端 AI 视觉"
                    return ExtractionResult(
                        kind=kind,
                        document=doc,
                        validation=validate_document(doc),
                        ocr_text=str(getattr(doc, "raw_text", "") or ""),
                    )
                vis_note = "云端无结果"
            except Exception as e:  # noqa: BLE001 — 云视觉整体失败 → 落回本地文字层/OCR
                vis_note = f"云端失败:{e}"
                print(f"cloud vision (pdf) failed, fallback to local: {e}")
        elif is_pdf:
            vis_note = "云端未启用(未登录或未配置云视觉)"
        text = read_digital_text(path)
        if not str(text).strip() and ocr_provider is not None:
            # 无文字层(扫描 PDF) → 栅格化后 OCR。
            text = _ocr_pdf_text(path, ocr_provider)
        if not str(text).strip() and model_caller is None:
            doc = ExtractedDocument(raw_text=text, source_path=path)
            doc.read_source = f"读不到内容（{vis_note}）" if vis_note else "读不到内容"
            return ExtractionResult(kind=kind, document=doc, needs_model=True, ocr_text=text)
        doc = _structure_text(text, model_caller, source_path=path)
        doc.read_source = f"本地文字层/OCR（{vis_note}）" if vis_note else "本地文字层"
        return ExtractionResult(
            kind=kind, document=doc, validation=validate_document(doc), ocr_text=text
        )
    if kind == SourceKind.IMAGE:
        # owner 选了云视觉 → 图片优先交云端 AI 读(卷边照片更准); 失败则落回本地 OCR。
        vis_note = ""  # 没走云端的原因 → 写进 read_source 给用户看, 不再让人猜
        if vision_eye is not None and vision_eye.is_available():
            try:
                doc = vision_eye.read_document(path)
                doc.read_source = "云端 AI 视觉"
                return ExtractionResult(
                    kind=kind,
                    document=doc,
                    validation=validate_document(doc),
                    ocr_text=str(getattr(doc, "raw_text", "") or ""),
                )
            except Exception as e:  # noqa: BLE001 — 云视觉失败 → 退回本地 OCR, 不中断
                vis_note = f"云端失败:{e}"
                print(f"cloud vision failed, fallback to local OCR: {e}")
        else:
            vis_note = "云端未启用(未登录或未配置云视觉)"
        if ocr_provider is not None:
            ocr = ocr_provider.ocr_image(path)
            doc = _structure_text(ocr.text, model_caller, source_path=path)
            doc.read_source = f"本地 OCR（{vis_note}）" if vis_note else "本地 OCR"
            return ExtractionResult(
                kind=kind, document=doc, validation=validate_document(doc), ocr_text=ocr.text
            )
        if model_caller is not None:
            # 退路: 没装 OCR 但有(真)多模态模型 → 老路让模型看图(本机 phi4 看不了, 接口保留)。
            doc = extract_with_model("", model_caller, image_path=path, source_path=path)
            doc.read_source = "本地模型看图"
            return ExtractionResult(kind=kind, document=doc, validation=validate_document(doc))
        return ExtractionResult(
            kind=kind,
            needs_model=True,
            error="图片/扫描件需本地 OCR(RapidOCR)或多模态模型；请安装 rapidocr-onnxruntime 或启用本地 AI",
        )
    return ExtractionResult(kind=kind, error="未知文件类型, 无法分流")
