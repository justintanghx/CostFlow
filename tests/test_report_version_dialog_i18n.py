from __future__ import annotations

import re

from PyQt6.QtWidgets import QComboBox, QGroupBox, QLabel, QPushButton

from costflow.services.i18n import set_language
from costflow.views.report_version_dialog import ReportVersionDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_report_version_dialog_is_english_in_english_mode(qapp):
    dialogs = []
    try:
        set_language("en")
        dlg = ReportVersionDialog(
            [
                {
                    "pid": "P1",
                    "name": "Project A",
                    "snapshots": [
                        {"id": "A2", "label": "Latest"},
                        {"id": "A1", "label": "Previous"},
                    ],
                    "budget_versions": [
                        {"id": "BV2", "label": "Budget Latest"},
                        {"id": "BV1", "label": "Budget Previous"},
                    ],
                }
            ]
        )
        dialogs.append(dlg)

        texts = [dlg.windowTitle()]
        for widget in dlg.findChildren((QLabel, QPushButton, QGroupBox, QComboBox)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            current = getattr(widget, "currentText", lambda: "")()
            if current:
                texts.append(current)
            for index in range(getattr(widget, "count", lambda: 0)()):
                item_text = widget.itemText(index)
                if item_text:
                    texts.append(item_text)
        _assert_no_cjk(texts, where="report version dialog")
        assert "OK" in texts
        assert "Cancel" in texts
        assert not any(text.startswith("dlg.") for text in texts)
    finally:
        set_language("zh")
        for dlg in dialogs:
            dlg.close()
