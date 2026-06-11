"""成本报告导出 —— 大改造III D-M3。

单一来源 HTML(决策 7): 预览 = PDF = Word 零差异。
- ``register_data_images``  把报告 HTML 里的 base64 ``data:`` 图注册成 QTextDocument 资源——
  QTextDocument/QTextBrowser **默认不解码 data:URI**, 不注册则预览和 PDF 的图都不显示。
- ``export_pdf``           QTextDocument → QPrinter(PDF), 与预览同一渲染引擎=零差异。
- ``export_word_doc``      写 Word 兼容 HTML 文档(.doc, 决策 30): Word 双击打开, 可另存 .docx。
"""

from __future__ import annotations

import base64
import re

_DATA_IMG_RE = re.compile(r'src="(data:image/png;base64,([^"]+))"')


def register_data_images(doc, html: str) -> int:
    """把 HTML 内嵌 base64 PNG 注册到 QTextDocument(否则不显示); 返回注册图数。"""
    try:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QImage, QTextDocument
    except Exception:  # pragma: no cover - 无 Qt 环境
        return 0
    n = 0
    for full_uri, b64 in _DATA_IMG_RE.findall(html or ""):
        img = QImage()
        try:
            ok = img.loadFromData(base64.b64decode(b64), "PNG")
        except Exception:
            ok = False
        if ok and not img.isNull():
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(full_uri), img)
            n += 1
    return n


def export_pdf(html: str, path: str) -> bool:
    """报告 HTML → PDF(与预览同一 QTextDocument 渲染, 零差异); 成功 True, 缺 Qt/失败 False。"""
    try:
        from PyQt6.QtGui import QTextDocument
        from PyQt6.QtPrintSupport import QPrinter
    except Exception:  # pragma: no cover - 无 Qt/无打印支持
        return False
    try:
        doc = QTextDocument()
        register_data_images(doc, html)
        doc.setHtml(html or "")
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(str(path))
        doc.print(printer)
    except Exception as e:  # noqa: BLE001 — 路径不可写/打印失败 → 返回 False, 调用方提示
        import logging

        logging.getLogger(__name__).info("导出 PDF 失败: %s", e)
        return False
    import os

    return os.path.exists(str(path)) and os.path.getsize(str(path)) > 0


def word_doc_html(html: str) -> str:
    """包成 Word 可识别的 HTML 文档(.doc 内容), 与预览零差异(决策 30)。"""
    return (
        "<html xmlns:o='urn:schemas-microsoft-com:office:office' "
        "xmlns:w='urn:schemas-microsoft-com:office:word' "
        "xmlns='http://www.w3.org/TR/REC-html40'>"
        "<head><meta charset='utf-8'><title>成本报告</title></head>"
        f"<body>{html or ''}</body></html>"
    )


def export_word_doc(html: str, path: str) -> bool:
    """报告 HTML → .doc(Word 兼容 HTML 文档, 决策 30); 成功 True。"""
    try:
        with open(str(path), "w", encoding="utf-8") as f:
            f.write(word_doc_html(html))
        return True
    except OSError:
        return False
