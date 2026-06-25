"""PDF 栅格化 —— 从已删的 doc_intelligence/ocr.py 抢救出的纯 pymupdf 实现。

AI 大清洗时删掉了整套 OCR/小票识别链路, 但 ``rasterize_pdf`` 本身只依赖 pymupdf
(无任何 RapidOCR / 模型依赖), 将来"造价分析"读扫描 PDF 还要用, 故原样保留在这里。

``pymupdf_available`` 在缺库时让上层优雅降级(返回 [], 不崩)。
"""

from __future__ import annotations

import os
from typing import List


def pymupdf_available() -> bool:
    try:
        import fitz  # noqa: F401  (pymupdf 的导入名是 fitz)

        return True
    except Exception:  # noqa: BLE001
        return False


def rasterize_pdf(path: str, *, dpi: int = 200, max_pages: int = 10) -> List[str]:
    """把(扫描)PDF 各页渲成临时 PNG 路径列表(pymupdf)。缺库/失败 → []。

    仅当 PDF **无文字层**时才需要走这条。
    临时文件由调用方用完即删。
    """
    if not pymupdf_available():
        return []
    import tempfile

    import fitz

    out: List[str] = []
    try:
        doc = fitz.open(path)
    except Exception:  # noqa: BLE001 — 打不开就当无法栅格化, 返回空降级
        return []
    try:
        zoom = float(dpi) / 72.0
        mat = fitz.Matrix(zoom, zoom)
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            try:
                pix = page.get_pixmap(matrix=mat)
                fd, tmp = tempfile.mkstemp(suffix=f"_p{i}.png", prefix="costflow_ocr_")
                os.close(fd)
                pix.save(tmp)
                out.append(tmp)
            except Exception:  # noqa: BLE001 — 单页失败跳过, 尽量多渲
                continue
    finally:
        doc.close()
    return out
