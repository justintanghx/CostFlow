"""文档智能流水线(大改造III F, req#7/8/9) —— 三类分流 → 统一结构化 → 代码做算术。

owner 决策: 纯本地全离线, Phi-4-multimodal(经 Ollama)当唯一大脑; 代码做算术(不信模型), 低置信
人工复核。本包只做**与 Qt/DB 无关**的分流/抽取/校验; 本地模型接入见 ``services.local_ai``,
UI(设置/对话框/复核 dock)在控制层。
"""

from .dispatch import SourceKind, classify_source, needs_model
from .extract import (
    EXTRACTION_PROMPT,
    ExtractionResult,
    extract_document,
    parse_model_json,
    parse_text_document,
    read_digital_text,
    read_structured,
)
from .ocr import (
    OcrLine,
    OcrProvider,
    OcrResult,
    RapidOcrProvider,
    get_default_ocr_provider,
    rapidocr_available,
    rasterize_pdf,
)
from .reconcile import reconcile, reconcile_status
from .semantic_map import (
    DEFAULT_EMBED_MODEL,
    Embedder,
    FastEmbedEmbedder,
    MappedLine,
    MappingResult,
    SemanticMapper,
    fastembed_available,
    get_default_embedder,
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
    "extract_document",
    "parse_model_json",
    "parse_text_document",
    "read_structured",
    "read_digital_text",
    "EXTRACTION_PROMPT",
    "OcrLine",
    "OcrProvider",
    "OcrResult",
    "RapidOcrProvider",
    "get_default_ocr_provider",
    "rapidocr_available",
    "rasterize_pdf",
    "reconcile",
    "reconcile_status",
    "SemanticMapper",
    "MappedLine",
    "MappingResult",
    "Embedder",
    "FastEmbedEmbedder",
    "get_default_embedder",
    "fastembed_available",
    "DEFAULT_EMBED_MODEL",
]
