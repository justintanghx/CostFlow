"""文档智能 —— 抽取流水线(大改造III F)。

按三类分流取数 → 统一 ``ExtractedDocument`` → ``validate_document`` 代码校验:
  * 结构化(xlsx/csv): 直接读成行, **无需模型**;
  * 数字文档(PDF/Word/txt): 抽文字层(pdfplumber/python-docx 缺则降级), 有本地模型则结构化;
  * 图片/扫描: **必须**本地模型(Phi-4-mm OCR+理解); 无模型 → ``needs_model``, 不崩。

``model_caller`` = ``Callable[[prompt, image_path|None], str]``(返回模型 JSON 文本), 由控制层用
``local_ai.build_local_provider`` 包一层注入; 本模块对它只做调用 + 解析, 便于 mock 单测。
铁律: 模型只产「语言/结构」, 金额算术由 ``schema.validate_document`` 用代码核对。
"""

from __future__ import annotations

import json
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


def extract_document(path: str, *, model_caller: Optional[ModelCaller] = None) -> ExtractionResult:
    """单文件 → ExtractionResult(三类分流)。结构化无需模型; 数字文档可选模型; 图片必须模型。"""
    kind = classify_source(path)
    if kind == SourceKind.STRUCTURED:
        try:
            rows = read_structured(path)
        except Exception as e:  # noqa: BLE001
            return ExtractionResult(kind=kind, error=f"读结构化文件失败: {e}")
        return ExtractionResult(kind=kind, rows=rows)
    if kind == SourceKind.DIGITAL_DOC:
        text = read_digital_text(path)
        if model_caller is None:
            doc = ExtractedDocument(raw_text=text, source_path=path)
            return ExtractionResult(kind=kind, document=doc, needs_model=True)
        doc = extract_with_model(text, model_caller, source_path=path)
        return ExtractionResult(kind=kind, document=doc, validation=validate_document(doc))
    if kind == SourceKind.IMAGE:
        if model_caller is None:
            return ExtractionResult(
                kind=kind, needs_model=True, error="图片/扫描件需本地 AI(Ollama + Phi-4-mm)识别"
            )
        doc = extract_with_model("", model_caller, image_path=path, source_path=path)
        return ExtractionResult(kind=kind, document=doc, validation=validate_document(doc))
    return ExtractionResult(kind=kind, error="未知文件类型, 无法分流")
