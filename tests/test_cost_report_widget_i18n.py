from __future__ import annotations

import re

from costflow.services.i18n import set_language
from costflow.views.cost_report_widget import CostReportWidget

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def _snaps():
    return [
        {
            "id": "S2",
            "label": "Midterm",
            "created_at": "1700000000",
            "author": "alice",
            "total_dynamic": 200000.0,
            "project_name": "560 Madrone",
        },
        {
            "id": "S1",
            "label": "",
            "created_at": "1699000000",
            "author": "bob",
            "total_dynamic": 100000.0,
            "project_name": "560 Madrone",
        },
    ]


def test_cost_report_widget_is_english_in_english_mode(qapp):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    widgets = []
    try:
        set_language("en")
        widget = CostReportWidget()
        widgets.append(widget)
        widget.load_snapshots(_snaps())

        texts = [
            widget._btn_capture.text(),
            widget._btn_report.text(),
            widget._btn_history.text(),
            widget._btn_history.toolTip(),
            widget._btn_pdf.text(),
            widget._btn_word.text(),
            widget._search.placeholderText(),
            widget._sort_label.text(),
            widget._filter_project_label.text(),
            widget._filter_author_label.text(),
            widget._hint.text(),
            widget._report_dynamic.toPlainText(),
            widget._report_post.toPlainText(),
        ]
        texts.extend(widget._tabs.tabText(i) for i in range(widget._tabs.count()))
        texts.extend(widget._sort.itemText(i) for i in range(widget._sort.count()))
        texts.extend(
            widget._filter_project.itemText(i) for i in range(widget._filter_project.count())
        )
        texts.extend(
            widget._filter_author.itemText(i) for i in range(widget._filter_author.count())
        )
        texts.extend(widget._snap_list.item(i).text() for i in range(widget._snap_list.count()))
        _assert_no_cjk(texts, where="cost report widget")
    finally:
        set_language(previous_language)
        for widget in widgets:
            widget.close()
