from __future__ import annotations

import re

from PyQt6.QtWidgets import QLabel, QMessageBox, QPushButton

from costflow.db import ConflictLogDAO, open_db
from costflow.services.i18n import set_language
from costflow.views.conflict_inbox_dialog import ConflictInboxDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _append(db, etype, key, **kw):
    ConflictLogDAO(db).append(
        entity_type=etype,
        entity_key=key,
        field_key=kw.get("field_key", ""),
        local_value=kw.get("local_value", "L"),
        remote_value=kw.get("remote_value", "R"),
        payload=kw.get("payload"),
    )


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_conflict_inbox_dialog_is_english_in_english_mode(qapp, tmp_path):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    db = open_db(str(tmp_path / "conflict_i18n.db"))
    dialogs = []
    try:
        db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, updated_at, revision, is_deleted
            ) VALUES(?,?,?,?,?,0)
            """,
            ("local", "S0042", "560 Madrone Ave, Sunnyvale, CA 94085", "1.0", 1),
        )
        _append(
            db,
            "split_row",
            "1377319732579977065-L3-3",
            payload={
                "local_row": {
                    "row_id": "1377319732579977065-L3-3",
                    "recognized_project_id": "S0042",
                    "recognized_project_name": "560 Madrone Ave, Sunnyvale, CA 94085",
                    "recognized_cost_code": "04-1400 Material",
                    "split_amount": 100,
                    "split_basis": "old local",
                },
                "server_row": {
                    "row_id": "1377319732579977065-L3-3",
                    "recognized_project_id": "S0042",
                    "recognized_project_name": "560 Madrone Ave, Sunnyvale, CA 94085",
                    "recognized_cost_code": "04-1400 Material",
                    "split_amount": 200,
                    "split_basis": "cloud current",
                },
            },
        )
        _append(
            db,
            "flow_transaction",
            "speed_lark:request:REQ-2",
            field_key="sw_cost_code",
            payload={
                "reimport_kind": "interp",
                "changed": {"sw_cost_code": {"old": "03-12", "new": "05-00"}},
            },
        )

        set_language("en")
        dlg = ConflictInboxDialog(db, resolved_by="me", can_force_local=False)
        dialogs.append(dlg)

        texts = [dlg.windowTitle(), dlg.lbl_status.text()]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            tip = getattr(widget, "toolTip", lambda: "")()
            if tip:
                texts.append(tip)
        for row in range(dlg.table.rowCount()):
            for col in range(dlg.table.columnCount()):
                item = dlg.table.item(row, col)
                if item is not None and item.text():
                    texts.append(item.text())
        _assert_no_cjk(texts, where="conflict inbox dialog")
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
        db.close()


def test_conflict_inbox_prompts_are_english_in_english_mode(qapp, tmp_path, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    infos: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    questions: list[tuple[str, str]] = []

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, text: warnings.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                questions.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )

    db = open_db(str(tmp_path / "conflict_prompt_i18n.db"))
    dialogs = []
    try:
        _append(
            db, "cell_state", "42:amount", field_key="amount", local_value="100", remote_value="200"
        )
        _append(
            db,
            "flow_transaction",
            "speed_lark:request:REQ-9",
            field_key="amount",
            payload={"reimport_kind": "fact", "changed": {"amount": {"old": 1000, "new": 1500}}},
        )

        set_language("en")

        dlg = ConflictInboxDialog(db, resolved_by="me", can_force_local=True)
        dialogs.append(dlg)
        dlg._on_resolve_selected()
        dlg._on_adopt_cloud()
        dlg._on_copy_local()
        dlg._on_adopt_source()
        dlg._on_keep_local()
        dlg._on_resolve_all()
        dlg.table.selectRow(0)
        dlg._on_force_local()

        dlg_no_permission = ConflictInboxDialog(db, resolved_by="viewer", can_force_local=False)
        dialogs.append(dlg_no_permission)
        dlg_no_permission._on_force_local()
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
        db.close()

    _assert_no_cjk(
        [value for pair in infos + warnings + questions for value in pair],
        where="conflict inbox prompts",
    )
