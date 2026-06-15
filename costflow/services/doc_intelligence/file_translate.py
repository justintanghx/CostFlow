"""文件翻译(大改造III F-M6, req5 "文件翻译最好有")。

复用三类分流 + RapidOCR 取文件文字 → 逐行调 ``translate_fn`` → 给**双语对照**。
``translate_fn`` 注入(默认接软件既有 ``services.translate.translate_text``, 与单元格翻译同一通道);
图片/扫描件先本机 OCR 再翻译。注意: 翻译本身走既有翻译服务(与单元格翻译相同); OCR/取字纯本机。

纯逻辑(translate_fn + ocr_provider 注入)便于单测; 不依赖 Qt。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Tuple


@dataclass
class FileTranslation:
    kind: str = ""
    pairs: List[Tuple[str, str]] = field(default_factory=list)  # (原文, 译文)
    error: str = ""

    @property
    def original_text(self) -> str:
        return "\n".join(o for o, _ in self.pairs)

    @property
    def translated_text(self) -> str:
        return "\n".join(t for _, t in self.pairs)


def _lines_from_text(text: str, *, max_lines: int) -> List[str]:
    out = [ln.strip() for ln in str(text or "").splitlines()]
    return [ln for ln in out if ln][:max_lines]


def translate_file(
    path: str,
    *,
    translate_fn: Callable[[str], str],
    ocr_provider=None,
    max_lines: int = 400,
) -> FileTranslation:
    """提取文件文字 → 逐行翻译 → ``FileTranslation``(双语对照)。

    结构化(xlsx/csv): 行拼成文本; 数字文档: 文字层; 图片/扫描件: ``ocr_provider`` OCR。
    单行翻译失败不中断, 标 ``[翻译失败: …]``。
    """
    from .extract import extract_document

    res = extract_document(path, ocr_provider=ocr_provider)
    if res.rows is not None:
        text = "\n".join(
            " | ".join("" if c is None else str(c) for c in (row or [])) for row in res.rows
        )
    else:
        text = getattr(res, "ocr_text", "") or ""
        if not text and res.document is not None:
            text = res.document.raw_text or ""
    lines = _lines_from_text(text, max_lines=max_lines)
    kind = getattr(res.kind, "value", str(res.kind))
    if not lines:
        return FileTranslation(kind=kind, error=res.error or "未从文件读到可翻译文字")
    pairs: List[Tuple[str, str]] = []
    for ln in lines:
        try:
            pairs.append((ln, str(translate_fn(ln))))
        except Exception as e:  # noqa: BLE001 — 单行翻译失败不中断, 余下继续
            pairs.append((ln, f"[翻译失败: {e}]"))
    return FileTranslation(kind=kind, pairs=pairs)
