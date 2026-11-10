from __future__ import annotations

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QMessageBox

from costflow.services.business_api_source_imports import (
    BUSINESS_FILE_IMPORT_TYPES,
    SOURCE_FILE_IMPORT_TYPES,
)
from costflow.services.i18n import set_language, t
from costflow.views.import_help_dialog import IMPORT_HELP_TYPES, ImportHelpDialog

EXPECTED_IMPORT_TYPES = (
    "source_speed_lark",
    "source_payment_lark",
    "source_ramp",
    "project_master",
    "vendor_master",
    "off_process_cost",
    "project_area",
    "project_budget",
    "contract_ledger",
    "cost_code_dict",
)


@pytest.fixture(autouse=True)
def _restore_language():
    from costflow.services.i18n import current_language

    previous_language = current_language()
    yield
    set_language(previous_language)


def test_help_types_match_formal_cloud_import_contract() -> None:
    formal_types = set(SOURCE_FILE_IMPORT_TYPES.values()) | BUSINESS_FILE_IMPORT_TYPES
    assert set(IMPORT_HELP_TYPES) == formal_types
    assert len(IMPORT_HELP_TYPES) == len(formal_types) == 10


def _help_action(window):
    top_bar = window.menuWidget()
    data_menu = top_bar._menu_buttons[0].menu()
    for action in data_menu.actions():
        if action.property("costflow_action_id") == "manual_import.format_help":
            return action
    raise AssertionError("Data menu has no manual_import.format_help action")


def _dialog_text_by_type(dialog: ImportHelpDialog) -> dict[str, str]:
    output: dict[str, str] = {}
    for row in range(dialog.list.count()):
        item = dialog.list.item(row)
        dialog.list.setCurrentRow(row)
        output[str(item.data(Qt.ItemDataRole.UserRole))] = dialog.viewer.toPlainText()
    return output


@pytest.mark.parametrize(
    ("language", "menu_label", "title", "required_terms"),
    (
        (
            "zh",
            "导入格式说明…",
            "云端导入格式说明",
            (
                "预览",
                "确认",
                "完整表单",
                "重复",
                "人工修改",
                "Vendor Scope",
                "Contract Scope",
            ),
        ),
        (
            "en",
            "Import format help…",
            "Cloud import format help",
            (
                "preview",
                "confirm",
                "complete form",
                "duplicate",
                "manual edits",
                "Vendor Scope",
                "Contract Scope",
            ),
        ),
    ),
)
def test_data_menu_help_action_opens_real_bilingual_dialog(
    main_window,
    monkeypatch,
    language,
    menu_label,
    title,
    required_terms,
) -> None:
    opened: list[ImportHelpDialog] = []
    set_language(language)
    main_window.menuWidget().retranslate()
    monkeypatch.setattr(
        ImportHelpDialog,
        "exec",
        lambda self: opened.append(self) or QDialog.DialogCode.Rejected,
    )

    action = _help_action(main_window)
    assert action.text() == menu_label
    action.trigger()

    assert len(opened) == 1
    dialog = opened[0]
    assert dialog.windowTitle() == title
    assert IMPORT_HELP_TYPES == EXPECTED_IMPORT_TYPES
    assert (
        tuple(
            dialog.list.item(row).data(Qt.ItemDataRole.UserRole)
            for row in range(dialog.list.count())
        )
        == EXPECTED_IMPORT_TYPES
    )
    content = _dialog_text_by_type(dialog)
    assert set(content) == set(EXPECTED_IMPORT_TYPES)
    all_text = "\n".join(content.values())
    for term in required_terms:
        assert term.casefold() in all_text.casefold()
    assert "other_ramp" in content["source_ramp"]
    assert "construction_ramp" in content["source_ramp"]
    assert "Receipts Link" in content["source_ramp"]
    assert "Transaction Link" in content["source_ramp"]
    dialog.deleteLater()


@pytest.mark.parametrize(
    ("language", "required", "forbidden"),
    (
        (
            "zh",
            "项目编号只用于显示，不参与识别、匹配或勾稽",
            "项目编号仅用于显示和辅助匹配",
        ),
        (
            "en",
            "Project numbers are display-only and never participate",
            "optional matching",
        ),
    ),
)
def test_project_import_help_uses_project_name_as_business_identity(
    qapp, language, required, forbidden
) -> None:
    set_language(language)
    dialog = ImportHelpDialog()
    content = _dialog_text_by_type(dialog)["project_master"]

    assert required in content
    assert forbidden not in content
    dialog.deleteLater()


def test_data_menu_help_failure_is_visible(main_window, monkeypatch) -> None:
    import costflow.views.import_help_dialog as help_module

    messages: list[tuple[str, str]] = []

    class BrokenDialog:
        def __init__(self, _parent=None):
            raise RuntimeError("help-render-failed")

    set_language("en")
    main_window.menuWidget().retranslate()
    monkeypatch.setattr(help_module, "ImportHelpDialog", BrokenDialog)
    monkeypatch.setattr(
        "costflow.services.error_guard.record_error_diagnostic",
        lambda *_args, **_kwargs: "diag-help-1",
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda _parent, title, message, *args, **kwargs: (
                messages.append((str(title), str(message))) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    _help_action(main_window).trigger()

    assert messages
    assert messages[0][0] == t("dlg.import_help.open_failed_title")
    assert messages[0][1] == t("dlg.import_help.open_failed").format(
        error=t("error.detail.diagnostics_reference").format(diagnostics_id="diag-help-1")
    )
    assert "help-render-failed" not in messages[0][1]
