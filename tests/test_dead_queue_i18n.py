from __future__ import annotations

import re

from PyQt6.QtWidgets import QLabel, QMessageBox, QPushButton

from costflow.db import SyncQueueDAO, open_db
from costflow.services.i18n import set_language
from costflow.views.dead_queue_dialog import DeadQueueDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _dead(db, etype, key, error="RLS denied"):
    dao = SyncQueueDAO(db)
    qid = dao.enqueue(entity_type=etype, entity_key=key, action="upsert", payload={"x": 1})
    dao.mark_dead(qid, error)
    return qid


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_dead_queue_dialog_is_english_in_english_mode(qapp, tmp_path, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    infos: list[tuple[str, str]] = []
    questions: list[tuple[str, str]] = []

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                questions.append((title, text)) or QMessageBox.StandardButton.Yes
            )
        ),
    )

    db = open_db(str(tmp_path / "dead_queue_i18n.db"))
    dialogs = []
    try:
        _dead(db, "contract_ledger", "c1", error="RLS denied")
        _dead(db, "split_row", "r9-L2-0", error="timeout")

        set_language("en")
        dlg = DeadQueueDialog(db)
        dialogs.append(dlg)

        texts = [dlg.windowTitle(), dlg.lbl_status.text()]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
        for row in range(dlg.table.rowCount()):
            item = dlg.table.item(row, 1)
            if item is not None and item.text():
                texts.append(item.text())
        _assert_no_cjk(texts, where="dead queue dialog")

        dlg._on_retry_all()
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
        db.close()

    _assert_no_cjk(
        [value for pair in infos + questions for value in pair],
        where="dead queue prompts",
    )
