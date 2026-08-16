"""Cost report export helpers for preview/PDF/Word parity."""

from __future__ import annotations

import base64
import os
import re

from costflow.services.i18n import current_language
from costflow.services.i18n import t_for_language as _ui_t_for_language

_DATA_IMG_RE = re.compile(r'src="(data:image/png;base64,([^"]+))"')


def register_data_images(doc, html: str) -> int:
    """Register embedded base64 PNGs on a QTextDocument."""
    try:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QImage, QTextDocument
    except Exception:  # pragma: no cover - Qt unavailable
        return 0
    count = 0
    for full_uri, b64 in _DATA_IMG_RE.findall(html or ""):
        image = QImage()
        try:
            ok = image.loadFromData(base64.b64decode(b64), "PNG")
        except Exception:
            ok = False
        if ok and not image.isNull():
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(full_uri), image)
            count += 1
    return count


def export_pdf(html: str, path: str) -> bool:
    """Render report HTML to a PDF using QTextDocument."""
    try:
        from PyQt6.QtGui import QTextDocument
        from PyQt6.QtPrintSupport import QPrinter
    except Exception:  # pragma: no cover - Qt unavailable
        return False
    try:
        doc = QTextDocument()
        register_data_images(doc, html)
        doc.setHtml(html or "")
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(str(path))
        doc.print(printer)
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).info("export_pdf failed: %s", exc)
        return False
    return os.path.exists(str(path)) and os.path.getsize(str(path)) > 0


def word_doc_html(
    html: str, *, document_title: str | None = None, language: str | None = None
) -> str:
    """Wrap report HTML in Word-compatible HTML."""
    title = document_title or _ui_t_for_language("view.cost_report", language or current_language())
    return (
        "<html xmlns:o='urn:schemas-microsoft-com:office:office' "
        "xmlns:w='urn:schemas-microsoft-com:office:word' "
        "xmlns='http://www.w3.org/TR/REC-html40'>"
        f"<head><meta charset='utf-8'><title>{title}</title></head>"
        f"<body>{html or ''}</body></html>"
    )


def export_word_doc(
    html: str,
    path: str,
    *,
    document_title: str | None = None,
    language: str | None = None,
) -> bool:
    """Write report HTML to a Word-compatible .doc file."""
    try:
        with open(str(path), "w", encoding="utf-8") as handle:
            handle.write(word_doc_html(html, document_title=document_title, language=language))
        return True
    except OSError:
        return False
