"""文档智能 —— 纯函数件(大改造III F; 2026-06-24 瘦身)。

2026-06-24 大改造: 删「本地 OCR(RapidOCR) + 多模态模型 + 小票识别/对账(reconcile)/语义映射
(semantic_map)」整套。本包**只保留与 Qt/DB 无关的纯函数件**, 供新「云端 AI 造价分析」+ 云视觉
适配复用: 文件分流(``dispatch``)、统一结构(``schema``)、文字抽取(``extract`` 纯函数)、AI 配码
核验(``ai_cost_match``)、云视觉眼睛(``vision_eye``)。
"""

from .dispatch import SourceKind, classify_source, needs_model
from .extract import (
    EXTRACTION_PROMPT,
    ExtractionResult,
    parse_model_json,
    parse_text_document,
    read_digital_text,
    read_structured,
)
from .schema import (
    ExtractedDocument,
    LineItem,
    ReconItem,
    ValidationResult,
    line_amount,
    recon_status,
    validate_document,
)

__all__ = [
    "SourceKind",
    "classify_source",
    "needs_model",
    "ExtractedDocument",
    "LineItem",
    "ReconItem",
    "ValidationResult",
    "line_amount",
    "recon_status",
    "validate_document",
    "ExtractionResult",
    "parse_model_json",
    "parse_text_document",
    "read_structured",
    "read_digital_text",
    "EXTRACTION_PROMPT",
]
