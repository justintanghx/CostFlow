from __future__ import annotations

import re

import pytest
from PyQt6.QtWidgets import QLabel, QLineEdit, QMessageBox, QPushButton

from costflow.services.cloud import CloudPasswordChangeError
from costflow.services.i18n import set_language
from costflow.views.account_dialogs import AdminMfaEnrollmentDialog, ChangePasswordDialog
from costflow.views.online_sessions_dialog import OnlineSessionsDialog

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


class _PasswordClient:
    def __init__(self, *, result=True, factor_id: str = ""):
        self.result = result
        self.factor_id = factor_id
        self.calls: list[tuple[str, str, str]] = []

    def current_username(self) -> str:
        return "justin"

    def mfa_verified_totp_factor_id(self) -> str:
        return self.factor_id

    def change_password(self, current: str, new: str, *, mfa_totp_code: str = "") -> bool:
        self.calls.append((current, new, mfa_totp_code))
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


class _MfaClient:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def device_name() -> str:
        return "PC-1"

    def mfa_prepare_totp_enrollment(self):
        return {
            "factor_id": "factor-1",
            "friendly_name": "CostFlow PC-1",
            "qr_code": "data:image/svg+xml;utf-8,<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>",
            "secret": "ABC123",
            "uri": "otpauth://totp/CostFlow",
        }

    def mfa_verify_totp_code(self, factor_id: str, code: str):
        self.calls.append((factor_id, code))
        return {"ok": True}


def test_change_password_dialog_is_english_in_english_mode(qapp, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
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
        dlg.edt_new.setText("NewPass1!")
        dlg.edt_confirm.setText("NewPass1!")
        dlg._on_submit()
    finally:
        set_language(previous_language)
        dlg.deleteLater()

    assert infos == [("Success", "Password changed. Use the new password next time you sign in.")]


def test_change_password_dialog_passes_totp_for_mfa_account(qapp, monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *_a, **_k: None))
    client = _PasswordClient(factor_id="factor-1")
    dlg = ChangePasswordDialog(client)
    try:
        assert dlg.edt_mfa.isVisibleTo(dlg)
        dlg.edt_current.setText("Current1!")
        dlg.edt_new.setText("NewPass1!")
        dlg.edt_confirm.setText("NewPass1!")
        dlg.edt_mfa.setText("123456")
        dlg._on_submit()
    finally:
        dlg.deleteLater()

    assert client.calls == [("Current1!", "NewPass1!", "123456")]


@pytest.mark.parametrize(
    ("language", "code", "expected"),
    (
        (
            "zh",
            "password_change_outcome_unknown",
            "密码服务未能确认本次修改结果",
        ),
        (
            "en",
            "password_changed_security_pending",
            "account security finalization is still pending",
        ),
    ),
)
def test_change_password_dialog_localizes_pending_security_outcomes(
    qapp, language, code, expected
):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    class _FailingPasswordClient(_PasswordClient):
        def change_password(self, current, new, *, mfa_totp_code=""):
            del current, new, mfa_totp_code
            raise CloudPasswordChangeError(code, diagnostics_id="diag-password-1")

    set_language(language)
    try:
        dlg = ChangePasswordDialog(_FailingPasswordClient())
        dlg.edt_current.setText("Current1!")
        dlg.edt_new.setText("NewPass1!")
        dlg.edt_confirm.setText("NewPass1!")
        dlg._on_submit()
        message = dlg.lbl_error.text()
    finally:
        set_language(previous_language)
        dlg.deleteLater()

    assert expected in message
    assert "diag-password-1" in message
    assert "provider detail" not in message


def test_online_sessions_dialog_is_english_in_english_mode(qapp, monkeypatch):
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
        set_language(previous_language)
        dlg.deleteLater()

    _assert_no_cjk(
        [value for pair in infos + questions for value in pair],
        where="online sessions prompts",
    )


def test_admin_mfa_dialog_is_english_in_english_mode(qapp, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )

    client = _MfaClient()
    set_language("en")
    try:
        dlg = AdminMfaEnrollmentDialog(client)
        texts = [
            dlg.windowTitle(),
            dlg.lbl_device.text(),
            dlg.lbl_secret.text(),
            dlg.lbl_uri.text(),
        ]
        for widget in dlg.findChildren((QLabel, QLineEdit, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
            placeholder = getattr(widget, "placeholderText", lambda: "")()
            if placeholder:
                texts.append(placeholder)
        _assert_no_cjk(texts, where="admin mfa dialog")

        dlg.edt_code.setText("123456")
        dlg._on_submit()
    finally:
        set_language(previous_language)
        dlg.deleteLater()

    assert client.calls == [("factor-1", "123456")]
    assert infos == [
        ("Success", "Admin TOTP setup is complete and the current session is now secured.")
    ]
