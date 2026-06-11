"""文档智能 —— 三类分流(大改造III F, owner 流水线图)。

owner 的图: 输入按「结构化数据 / 数字文档 / 图片扫描件」三类分流 → 各自解析 → 统一结构化 → 代码计算。
本模块只按**文件类型**判分流类别(纯函数, 可单测), 真正解析在 ``extract``。
"""

from __future__ import annotations

import os
from enum import Enum


class SourceKind(str, Enum):
    STRUCTURED = "structured"  # xlsx/xls/csv → 直接读, 无需模型
    DIGITAL_DOC = "digital_doc"  # 有文字层的 PDF/Word → pdfplumber/python-docx 抽 + 可选模型结构化
    IMAGE = "image"  # 图片/扫描件/小票 → 必须 OCR+VLM(本地 Phi-4-mm)
    UNKNOWN = "unknown"


_STRUCTURED_EXT = {".xlsx", ".xlsm", ".xls", ".csv", ".tsv"}
_DIGITAL_EXT = {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf"}
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif", ".webp", ".heic"}


def classify_source(path: str) -> SourceKind:
    """按扩展名判该文件走哪条分流支路。未知扩展 → UNKNOWN(上层可提示或当图片试 OCR)。"""
    ext = os.path.splitext(str(path or ""))[1].lower()
    if ext in _STRUCTURED_EXT:
        return SourceKind.STRUCTURED
    if ext in _DIGITAL_EXT:
        return SourceKind.DIGITAL_DOC
    if ext in _IMAGE_EXT:
        return SourceKind.IMAGE
    return SourceKind.UNKNOWN


def needs_model(kind: SourceKind) -> bool:
    """该分流是否必须本地模型才能产出结构化结果(结构化数据不需要; 图片必须; 数字文档可选)。"""
    return kind == SourceKind.IMAGE
