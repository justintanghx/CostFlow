from __future__ import annotations

import re

from PyQt6.QtWidgets import QLabel, QLineEdit, QMessageBox, QPushButton

from costflow.services.i18n import set_language
from costflow.views.account_dialogs import ChangePasswordDialog
from costflow.views.online_sessions_dialog import OnlineSessionsDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


class _PasswordClient:
    def __init__(self, *, result=True):
        self.result = result
        self.calls: list[tuple[str, str]] = []

    def change_password(self, current: str, new: str) -> bool:
        self.calls.append((current, new))
        return self.result


class _SessionsClient:
    def __init__(self):
        self.forced: list[str] = []

    def admin_list_sessions(self):
        return [
            {
                "session_id": "s1",
                "username": "justin",
                "device_name": "PC-1",
                "app_version": "1.0",
                "login_at": "2026-06-14T10:00:00",
                "last_seen_at": "2026-06-14T10:05:00",
                "online": True,
            },
            {
                "session_id": "s2",
                "username": "amy",
                "device_name": "PC-2",
                "app_version": "1.0",
                "login_at": "2026-06-14T09:00:00",
                "last_seen_at": "2026-06-14T09:10:00",
                "online": False,
            },
        ]

    def admin_force_offline(self, session_id: str):
        self.forced.append(session_id)
        return {"ok": True}


def test_change_password_dialog_is_english_in_english_mode(qapp, monkeypatch):
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )

    set_language("en")
    try:
        dlg = ChangePasswordDialog(_PasswordClient())
        texts = [dlg.windowTitle()]
        for widget in dlg.findChildren((QLabel, QLineEdit, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            placeholder = getattr(widget, "placeholderText", lambda: "")()
            if placeholder:
                texts.append(placeholder)
        _assert_no_cjk(texts, where="change password dialog")

        dlg.edt_current.setText("old")
        dlg.edt_new.setText("newpass")
        dlg.edt_confirm.setText("newpass")
        dlg._on_submit()
    finally:
        set_language("zh")
        dlg.deleteLater()

    assert infos == [("Success", "Password changed. Use the new password next time you sign in.")]


def test_online_sessions_dialog_is_english_in_english_mode(qapp, monkeypatch):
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
                questions.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )

    set_language("en")
    try:
        dlg = OnlineSessionsDialog(_SessionsClient())
        texts = [dlg.windowTitle(), dlg.btn_kick.text(), dlg.lbl_status.text()]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for row in range(dlg.table.rowCount()):
            texts.append(dlg.table.item(row, 0).text())
        _assert_no_cjk(texts, where="online sessions dialog")

        dlg._selected()
        dlg.table.selectRow(0)
        dlg._on_force_offline()
    finally:
        set_language("zh")
        dlg.deleteLater()

    _assert_no_cjk(
        [value for pair in infos + questions for value in pair],
        where="online sessions prompts",
    )
