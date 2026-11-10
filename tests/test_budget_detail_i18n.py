from __future__ import annotations

import re

from costflow.services.i18n import set_language
from costflow.views.budget_detail_dialog import BudgetDetailDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_budget_detail_dialog_is_english_in_english_mode(qapp):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    dialogs = []
    try:
        set_language("en")
        dlg = BudgetDetailDialog(
            "03-00-0000",
            "Demo",
            [
                {"item": "Range", "description": "Kitchen range", "unit": "EA", "budget": "100"},
                {"item": "Hood", "description": "Vent hood", "unit": "EA", "budget": "200"},
            ],
        )
        dialogs.append(dlg)
        bcol = dlg._budget_col()
        dlg._table.item(0, bcol).setSelected(True)
        dlg._update_sum()

        texts = [dlg.windowTitle(), dlg._search.placeholderText(), dlg._status.text()]
        texts.extend(
            dlg._table.horizontalHeaderItem(i).text() for i in range(dlg._table.columnCount())
        )
        for row in range(dlg._table.rowCount()):
            for col in range(dlg._table.columnCount()):
                item = dlg._table.item(row, col)
                if item is not None and item.text():
                    texts.append(item.text())
        _assert_no_cjk(texts, where="budget detail dialog")
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
