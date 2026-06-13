"""文档智能 —— OCR 引擎(大改造III F-M1, 修好"看图")。

owner spike 实测: Phi-4-mm 在本机(GTX1050 4G)跑不动, 但 RapidOCR(纯 CPU PP-OCR, ~15MB)
发票 6 秒、数字 100% 正确。故"看图"改由 RapidOCR 当**眼睛**把图上的字读出来; 模型(若有)
只把读出的**文字**组织成结构 —— 模型不再需要"看图"(本机多模态看不了, 这正是合并进来的
``extract.py`` IMAGE 分支断掉的根因)。

``OcrProvider`` 是 model-agnostic 接口(可注入便于 mock 单测); ``RapidOcrProvider`` 是默认实现
(惰性 + 进程级单例加载 onnx, 因 init 慢需复用)。``rasterize_pdf`` 用 pymupdf 把**无文字层**的
扫描 PDF 渲成图再交 OCR。缺库时 ``get_default_ocr_provider`` 返回 None(优雅降级铁律, 不崩)。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class OcrLine:
    """OCR 出的一行: 文字 + 置信(0..1)。版面 box 暂不用, 故不保留。"""

    text: str = ""
    score: float = 0.0


@dataclass
class OcrResult:
    text: str = ""  # 各行用 \n 连起来的整页文字
    lines: List[OcrLine] = field(default_factory=list)
    engine: str = ""


class OcrProvider:
    """OCR 引擎接口。实现 ``ocr_image(path)->OcrResult`` 即可(便于 mock 注入)。"""

    name = "ocr"

    def ocr_image(self, path: str) -> OcrResult:  # pragma: no cover - 抽象接口
        raise NotImplementedError


class RapidOcrProvider(OcrProvider):
    """RapidOCR(PP-OCR onnx, 纯 CPU)。惰性 + 类级单例加载(init 慢, 整进程复用一份 onnx)。"""

    name = "rapidocr"
    _engine = None

    @classmethod
    def _get_engine(cls):
        if cls._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            cls._engine = RapidOCR()
        return cls._engine

    def ocr_image(self, path: str) -> OcrResult:
        engine = self._get_engine()
        result, _ = engine(str(path))
        lines = [
            OcrLine(
                text=str(item[1]),
                score=float(item[2]) if len(item) > 2 and item[2] is not None else 0.0,
            )
            for item in (result or [])
        ]
        text = "\n".join(ln.text for ln in lines)
        return OcrResult(text=text, lines=lines, engine=self.name)


def rapidocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return True
    except Exception:  # noqa: BLE001 — 缺库/装坏都算不可用
        return False


def get_default_ocr_provider() -> Optional[OcrProvider]:
    """有 rapidocr 就返回 ``RapidOcrProvider``, 否则 None(优雅降级, 上层据此提示安装)。"""
    if rapidocr_available():
        return RapidOcrProvider()
    return None


def pymupdf_available() -> bool:
    try:
        import fitz  # noqa: F401  (pymupdf 的导入名是 fitz)

        return True
    except Exception:  # noqa: BLE001
        return False


def rasterize_pdf(path: str, *, dpi: int = 200, max_pages: int = 10) -> List[str]:
    """把(扫描)PDF 各页渲成临时 PNG 路径列表(pymupdf)。缺库/失败 → []。

    仅当 PDF **无文字层**(extract 的 ``read_digital_text`` 返回空)时才需要走这条。
    临时文件由调用方用完即删(extract._ocr_pdf_text 负责清理)。
    """
    if not pymupdf_available():
        return []
    import tempfile

    import fitz

    out: List[str] = []
    try:
        doc = fitz.open(path)
    except Exception:  # noqa: BLE001 — 打不开就当无法 OCR, 返回空降级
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
