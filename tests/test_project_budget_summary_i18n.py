from __future__ import annotations

import re

from PyQt6.QtWidgets import QLabel, QPushButton

from costflow.services.i18n import set_language
from costflow.views.budget_workbook import BudgetProjectMatchDialog, BudgetSummaryWidget

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_budget_summary_widget_is_english_in_english_mode(qapp):
    widgets = []
    try:
        set_language("en")
        widget = BudgetSummaryWidget(window=None, workbook=None, parent=None)
        widgets.append(widget)
        texts = [
            widget._search.placeholderText(),
            widget._type_label.text(),
            widget._owner_label.text(),
            widget._budget_label.text(),
        ]
        texts.extend(widget._budget_cb.itemText(i) for i in range(widget._budget_cb.count()))
        _assert_no_cjk(texts, where="budget summary widget")
    finally:
        set_language("zh")
        for widget in widgets:
            widget.close()


def test_budget_project_picker_dialog_is_english_in_english_mode(qapp):
    dialogs = []
    try:
        set_language("en")
        dlg = BudgetProjectMatchDialog(
            scans=[
                {
                    "file_name": "budget-a.xlsx",
                    "sheet_name": "Sheet1",
                    "suggested_project_id": "P1",
                },
                {
                    "file_name": "budget-b.xlsx",
                    "sheet_name": "Sheet2",
                    "suggested_project_id": "",
                },
            ],
            projects=[("P1", "Project A"), ("P2", "Project B")],
        )
        dialogs.append(dlg)

        texts = [dlg.windowTitle(), dlg._row_search.placeholderText()]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPushButton)):
            if widget.window() is not dlg:
                continue
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            tip = getattr(widget, "toolTip", lambda: "")()
            if tip:
                texts.append(tip)
        for row in range(dlg.table.rowCount()):
            for col in range(dlg.table.columnCount()):
                item = dlg.table.item(row, col)
                if item is not None:
                    if item.text():
                        texts.append(item.text())
                    if item.toolTip():
                        texts.append(item.toolTip())
        _assert_no_cjk(texts, where="budget project picker dialog")
    finally:
        set_language("zh")
        for dlg in dialogs:
            dlg.close()
