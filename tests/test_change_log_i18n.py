from __future__ import annotations

import re

from PyQt6.QtWidgets import QLabel, QPlainTextEdit, QPushButton

from costflow.services.i18n import set_language, t
from costflow.views.cell_history_dialog import CellHistoryDialog
from costflow.views.change_log_dialog import ChangeLogDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_change_log_dialog_is_english_in_english_mode(qapp):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    records = [
        {
            "id": 1,
            "action": "delete",
            "entity_type": "project",
            "created_at": "1",
            "created_by": "",
            "project_id": "P1",
            "project_name": "Proj",
            "field_key": "cost_owner",
            "old_value": "Alice",
            "new_value": "Bob",
            "payload": {"label": "Sample Row"},
            "source_window": "cost_summary",
        }
    ]
    dialogs = []
    try:
        set_language("en")
        dlg = ChangeLogDialog(
            records,
            title=t("dlg.change_log.title"),
            on_restore=lambda _audit_id: None,
            on_reload=lambda _pid: records,
            initial_project_id="P1",
            initial_project_name="Proj",
        )
        dialogs.append(dlg)
        texts = [dlg.windowTitle(), dlg._heading.text()]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            tooltip = getattr(widget, "toolTip", lambda: "")()
            if tooltip:
                texts.append(tooltip)
        for row in range(dlg.table.rowCount()):
            for col in range(dlg.table.columnCount()):
                item = dlg.table.item(row, col)
                if item is not None and item.text():
                    texts.append(item.text())
        _assert_no_cjk(texts, where="change log dialog")
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()


def test_cell_history_dialog_is_english_in_english_mode(qapp):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    dialogs = []
    try:
        set_language("en")
        dlg = CellHistoryDialog(
            [
                {
                    "adjusted_date": "2026-01-01",
                    "user_name": "",
                    "original_value": "a",
                    "new_value": "b",
                }
            ],
            column_key="split_amount",
            column_label="金额",
            details_text="Formula source / override / conflict:",
        )
        dialogs.append(dlg)
        texts = [dlg.windowTitle()]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPlainTextEdit)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            plain = getattr(widget, "plainText", lambda: "")()
            if plain:
                texts.append(plain)
        for row in range(dlg.table.rowCount()):
            for col in range(dlg.table.columnCount()):
                item = dlg.table.item(row, col)
                if item is not None and item.text():
                    texts.append(item.text())
        _assert_no_cjk(texts, where="cell history dialog")
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
