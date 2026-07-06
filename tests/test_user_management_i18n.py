from __future__ import annotations

import re

from PyQt6.QtWidgets import QCheckBox, QGroupBox, QLabel, QLineEdit, QMessageBox, QPushButton

from costflow.db import open_db
from costflow.services.i18n import set_language
from costflow.views.user_management_dialog import (
    AccountRequestsDialog,
    PermissionCustomizeDialog,
    UserManagementDialog,
    _ApproveRequestDialog,
    _CreateUserDialog,
    _EditUserDialog,
    _PasswordDialog,
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def _dialog_texts(dialog) -> list[str]:
    texts = [dialog.windowTitle()]
    for widget in dialog.findChildren((QLabel, QLineEdit, QPushButton, QCheckBox, QGroupBox)):
        text = getattr(widget, "text", lambda: "")()
        if text:
            texts.append(text)
        title = getattr(widget, "title", lambda: "")()
        if title:
            texts.append(title)
        placeholder = getattr(widget, "placeholderText", lambda: "")()
        if placeholder:
            texts.append(placeholder)
    return texts


def test_user_management_subdialogs_are_english_in_english_mode(qapp, tmp_path):
    db = open_db(str(tmp_path / "perm.db"))
    dialogs = []
    try:
        set_language("en")
        dialogs = [
            _CreateUserDialog(),
            _EditUserDialog(
                {
                    "username": "justin",
                    "display_name": "",
                    "department": "Finance",
                    "role": "super_admin",
                }
            ),
            _PasswordDialog("justin"),
            _ApproveRequestDialog("amy"),
            PermissionCustomizeDialog("u1", "justin", db),
        ]
        for dialog in dialogs:
            _assert_no_cjk(_dialog_texts(dialog), where=type(dialog).__name__)
    finally:
        set_language("zh")
        for dialog in dialogs:
            dialog.close()
        db.close()


def test_account_requests_dialog_is_english_in_english_mode(qapp, monkeypatch):
    infos: list[tuple[str, str]] = []

    class _FakeClient:
        def admin_list_account_requests(self):
            return [
                {
                    "id": "r1",
                    "username": "amy",
                    "display_name": "Amy",
                    "department": "Finance",
                    "note": "new hire",
                    "created_at": "2026-06-14T10:00:00",
                },
            ]

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )

    dlg = None
    try:
        set_language("en")
        dlg = AccountRequestsDialog(_FakeClient())
        texts = _dialog_texts(dlg) + [
            dlg.lbl_status.text(),
            *(dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())),
        ]
        _assert_no_cjk(texts, where="account requests dialog")

        dlg.table.clearSelection()
        dlg._selected()
    finally:
        set_language("zh")
        if dlg is not None:
            dlg.close()

    _assert_no_cjk(
        [value for pair in infos for value in pair],
        where="account requests prompts",
    )


def test_user_management_dialog_is_english_in_english_mode(qapp, monkeypatch):
    infos: list[tuple[str, str]] = []
    questions: list[tuple[str, str]] = []

    class _FakeClient:
        def admin_list_users(self):
            return [
                {
                    "user_id": "u1",
                    "username": "amy",
                    "display_name": "Amy",
                    "department": "Finance",
                    "role": "editor",
                    "active": False,
                },
                {
                    "user_id": "u2",
                    "username": "bob",
                    "display_name": "Bob",
                    "department": "Ops",
                    "role": "super_admin",
                    "active": True,
                },
            ]

        def admin_set_active(self, user_id, active):
            return {"ok": True, "user_id": user_id, "active": active}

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
                questions.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )

    dlg = None
    try:
        set_language("en")
        dlg = UserManagementDialog(_FakeClient())
        texts = _dialog_texts(dlg) + [
            dlg.lbl_status.text(),
            *(dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())),
        ]
        for row in range(dlg.table.rowCount()):
            texts.append(dlg.table.item(row, 3).text())
            texts.append(dlg.table.item(row, 4).text())
        _assert_no_cjk(texts, where="user management dialog")

        dlg.table.clearSelection()
        dlg._selected()
        dlg.table.selectRow(0)
        dlg._on_toggle_active()
    finally:
        set_language("zh")
        if dlg is not None:
            dlg.close()

    _assert_no_cjk(
        [value for pair in infos + questions for value in pair],
        where="user management prompts",
    )
