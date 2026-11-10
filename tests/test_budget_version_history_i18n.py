from __future__ import annotations

import re

import pytest
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton

from costflow.db import Database, ProjectBudgetVersionDAO
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.i18n import set_language
from costflow.views.budget_sheet import parse_version_row
from costflow.views.budget_workbook import BudgetVersionHistoryDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "budget_history_i18n.db"))
    yield d
    d.close()


def _sample_grid():
    return {
        "values": [
            ["Cost Code", "Item", "Qty", "Amount"],
            ["04-42-0010", "conc", "10", "1000"],
            ["06-11-0000", "wood", "5", "2000"],
            ["", "TOTAL", "", "3000"],
        ],
        "styles": {"0,0": {"b": 1}},
        "merges": [],
        "col_widths": [12.0, 20.0, 8.0, 12.0],
        "freeze_row": 1,
        "freeze_col": 0,
        "outline": [0, 0, 0, 0],
        "n_rows": 4,
        "n_cols": 4,
    }


def _sample_version(vid="v1", amount=3000.0, summary_idx=3):
    return {
        "version_id": vid,
        "imported_at": "100",
        "imported_by": "t",
        "budget_amount": amount,
        "source_file_name": "b.xlsx",
        "source_sheet_name": "A",
        "header_row_number": 1,
        "summary_row_index": summary_idx,
        "original_columns": ["Cost Code", "Item", "Qty", "Amount"],
        "snapshot": _sample_grid(),
        "column_label_map": {"0": "cost_code", "1": "item", "2": "quantity", "3": "budget"},
        "recognized": {
            "1": {"cost_code": "04-42-0010 Concrete", "desc_zh": "混凝土人工"},
            "2": {"cost_code": "06-11-0000 Wood", "desc_zh": "木结构框架"},
        },
        "tab_alias": "Proj A",
    }


def test_budget_version_history_dialog_is_english_in_english_mode(qapp, db, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v1", 3000.0))
    dao.add_version(LOCAL_ORG_ID, "P1", _sample_version("v2", 5000.0))
    parsed = [parse_version_row(r) for r in dao.history_for_project(LOCAL_ORG_ID, "P1")]

    opened_titles: list[str] = []
    original_exec = QDialog.exec

    def _capture_exec(dialog: QDialog):
        opened_titles.append(dialog.windowTitle())
        return 0

    dialogs = []
    try:
        set_language("en")
        monkeypatch.setattr(QDialog, "exec", _capture_exec)
        dlg = BudgetVersionHistoryDialog(parsed, "Proj A", parent=None)
        dialogs.append(dlg)
        dlg._open_version(0, 0)

        texts = [dlg.windowTitle()]
        texts.extend(opened_titles)
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPushButton)):
            if widget.window() is not dlg:
                continue
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
        for row in range(dlg.table.rowCount()):
            for col in range(dlg.table.columnCount()):
                item = dlg.table.item(row, col)
                if item is not None and item.text():
                    texts.append(item.text())
        _assert_no_cjk(texts, where="budget version history dialog")
    finally:
        monkeypatch.setattr(QDialog, "exec", original_exec)
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
