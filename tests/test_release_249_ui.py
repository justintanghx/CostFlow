"""Next-release device language policy and export-menu user entry points."""

from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QWidget

from costflow.db import Database, SettingsDAO
from costflow.services.i18n import current_language, set_language, t
from costflow.services.ui_language_preferences import apply_saved_language, save_language


@pytest.fixture
def device_db(tmp_path):
    previous = current_language()
    db = Database(str(tmp_path / "device.sqlite"), device_settings_only=True)
    db._ensure_device_settings_schema()
    try:
        yield db
    finally:
        db.close()
        set_language(previous)


@pytest.mark.parametrize("old_language", [None, "zh", "en"])
def test_new_and_upgraded_devices_default_to_english_only_once(device_db, old_language):
    if old_language is not None:
        SettingsDAO(device_db).set("ui_language", old_language)
    device_db.enable_cloud_authority_write_guard()
    assert apply_saved_language(device_db) == "en" and current_language() == "en"
    save_language(device_db, "zh")
    assert apply_saved_language(device_db) == "zh"
    counters = device_db.cloud_authority_runtime_counters()
    assert counters["forbidden_setting_writes"] == counters["shared_business_writes"] == 0


def test_explicit_language_choice_survives_reopen(device_db):
    apply_saved_language(device_db)
    save_language(device_db, "zh")
    reopened = Database(device_db.path, device_settings_only=True)
    try:
        assert apply_saved_language(reopened) == "zh"
    finally:
        reopened.close()


def test_login_toggle_keeps_inputs_and_is_inherited_after_login(qtbot, device_db, loaded_window, monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.views.cloud_login_dialog import LoginForm

    client = SimpleNamespace(db=device_db, remembered_user=lambda: None, remembered_password=lambda: None)
    form = LoginForm(client)
    qtbot.addWidget(form)
    assert current_language() == "en" and form.btn_login.text() == t("login.submit")
    form.edt_username.setText("synthetic-user")
    form.edt_password.setText("synthetic-input-not-a-real-password")
    form.btn_language.click()
    assert current_language() == "zh" and form.lbl_heading.text() == t("ui.chrome.log_in")
    assert form.edt_username.text() == "synthetic-user"
    assert form.edt_password.text() == "synthetic-input-not-a-real-password"
    form.update_panel._checked_update(SimpleNamespace(available=False, supported=True, latest_version="2.4.9"))
    form.btn_language.click()
    assert current_language() == "en"
    assert form.update_panel.status.text() == t("login.update.current").format(version="2.4.9")
    form.btn_language.click()
    window = loaded_window
    monkeypatch.setattr(window, "_costflow_db", device_db)
    AnalysisMixin._v2_apply_saved_language(window)
    window._v2_retranslate_ui()
    assert current_language() == "zh"
    assert window._v2_top_toolbar.btn_export.text() == t("tb.export")
    window._v2_toggle_language()
    assert current_language() == "en"
    assert apply_saved_language(device_db) == "en"


@pytest.mark.parametrize("language", ["zh", "en"])
def test_export_all_entry_points_are_absent_but_other_exports_still_dispatch(qtbot, language):
    from costflow.views.shell.top_menu_bar import build_menus
    from costflow.views.toolbar import TopToolbar

    previous = current_language()
    set_language(language)
    toolbar, parent = TopToolbar(), QWidget()
    qtbot.addWidget(toolbar)
    qtbot.addWidget(parent)
    calls = []
    toolbar.triggered.connect(lambda action, context: calls.append(action))
    window = SimpleNamespace(_v2_on_toolbar_action=lambda action, context: calls.append(action))
    try:
        toolbar_actions = [action for action in toolbar.btn_export.menu().actions() if not action.isSeparator()]
        expected = ["export.current.xlsx", "export.current.csv", "export.selected.xlsx", "export.selected.csv"]
        for action in toolbar_actions:
            action.trigger()
        assert calls == expected
        calls.clear()
        export_menu = next(menu for _title, name, menu in build_menus(window, parent) if name == "export")
        menu_actions = [action for action in export_menu.actions() if not action.isSeparator()]
        assert [action.property("costflow_action_id") for action in menu_actions] == expected
        for action in menu_actions:
            action.trigger()
        assert calls == expected
    finally:
        set_language(previous)
