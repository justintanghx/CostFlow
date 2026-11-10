from __future__ import annotations

import re

from PyQt6.QtWidgets import QLabel, QMessageBox, QPushButton

from costflow.db import Database
from costflow.services.i18n import set_language
from costflow.services.local_rescue_service import LocalRescueService
from costflow.views.local_rescue_dialog import LocalRescueDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _insert_project(db: Database) -> None:
    db.execute(
        """
        INSERT INTO cloud_project_master(
            org_id, project_id, project_name, created_at, updated_at, revision, is_deleted
        ) VALUES('local','P-1','One Main','1','2',1,0)
        """
    )
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner,
            created_at, updated_at, revision, is_deleted
        ) VALUES('local','P-1','SFH','Alice','1','3',2,0)
        """
    )
    db.execute(
        """
        INSERT INTO split_rows(
            org_id, row_id, record_id, level, sort_order, project_name,
            cost_code, split_amount, is_user_modified, updated_at,
            recognized_project_id, revision, is_deleted
        ) VALUES('local','row-1',1,0,0,'One Main','03-00-0000',125.0,1,4,'P-1',1,0)
        """
    )
    db.execute(
        """
        INSERT INTO cloud_cost_code_overrides(
            org_id, project_id, cost_code, field_key, override_value,
            created_at, updated_at, revision, is_deleted
        ) VALUES('local','P-1','03-00-0000','unincurred','','1','5',1,0)
        """
    )


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def test_local_rescue_dialog_is_english_in_english_mode(qapp, tmp_path):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    db = Database(str(tmp_path / "rescue_i18n.db"))
    dialogs = []
    try:
        _insert_project(db)
        LocalRescueService(db).create_project_request(
            "P-1", requester_user_id="u-1", requester_label="User One"
        )

        set_language("en")
        dlg = LocalRescueDialog(db, current_user="user1", is_admin=False)
        dialogs.append(dlg)

        texts = [dlg.windowTitle(), dlg.lbl_admin.text()]
        texts.extend(
            dlg.tbl_projects.horizontalHeaderItem(i).text()
            for i in range(dlg.tbl_projects.columnCount())
        )
        texts.extend(
            dlg.tbl_requests.horizontalHeaderItem(i).text()
            for i in range(dlg.tbl_requests.columnCount())
        )
        texts.extend(dlg._tabs.tabText(i) for i in range(dlg._tabs.count()))
        for widget in dlg.findChildren((QLabel, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
        for row in range(dlg.tbl_requests.rowCount()):
            item = dlg.tbl_requests.item(row, 4)
            if item is not None and item.text():
                texts.append(item.text())
        _assert_no_cjk(texts, where="local rescue dialog")
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
        db.close()


def test_local_rescue_dialog_prompts_are_english_in_english_mode(qapp, tmp_path, monkeypatch):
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

    db = Database(str(tmp_path / "rescue_i18n_prompts.db"))
    dialogs = []
    try:
        _insert_project(db)
        LocalRescueService(db).create_project_request(
            "P-1", requester_user_id="u-1", requester_label="User One"
        )

        set_language("en")

        dlg = LocalRescueDialog(db, current_user="user1", is_admin=False)
        dialogs.append(dlg)
        dlg._submit_selected()
        dlg._approve_selected()
        dlg._reject_selected()
        dlg.tbl_projects.selectRow(0)
        dlg._submit_selected()

        admin_dlg = LocalRescueDialog(db, current_user="admin", is_admin=True)
        dialogs.append(admin_dlg)
        admin_dlg._approve_selected()
        admin_dlg._reject_selected()
        admin_dlg.tbl_requests.selectRow(0)
        admin_dlg._approve_selected()
        admin_dlg._reject_selected()
    finally:
        set_language(previous_language)
        for dlg in dialogs:
            dlg.close()
        db.close()

    _assert_no_cjk(
        [value for pair in infos + warnings + questions for value in pair],
        where="local rescue prompts",
    )
