from __future__ import annotations

import re

from PyQt6.QtWidgets import QDialog, QFileDialog, QLabel, QListWidget, QMessageBox, QPushButton

from costflow.db import CostSnapshotDAO, ProjectBudgetVersionDAO, ReportVersionDAO
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.i18n import set_language

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def _sample_budget_version(version_id: str = "BV1") -> dict:
    return {
        "version_id": version_id,
        "imported_at": "100",
        "imported_by": "alice",
        "budget_amount": 3000.0,
        "source_file_name": "budget.xlsx",
        "source_sheet_name": "Sheet1",
        "header_row_number": 1,
        "summary_row_index": 2,
        "original_columns": ["Cost Code", "Amount"],
        "snapshot": {
            "values": [["Cost Code", "Amount"], ["01-11-0010", "3000"], ["", "3000"]],
            "styles": {},
            "merges": [],
            "col_widths": [12.0, 12.0],
            "freeze_row": 1,
            "freeze_col": 0,
            "outline": [0, 0, 0],
            "n_rows": 3,
            "n_cols": 2,
        },
        "column_label_map": {"0": "cost_code", "1": "budget"},
        "recognized": {},
        "tab_alias": "Project A",
    }


def _create_snapshot(win, *, project_id: str = "P1", label: str = "Latest") -> str:
    return CostSnapshotDAO(win._costflow_db).create_snapshot(
        "local",
        project_id=project_id,
        snapshot_json="{}",
        label=label,
        author="alice",
        total_budget=1000.0,
        total_dynamic=1234.0,
        created_at="100",
    )


def test_cost_report_titles_are_english_in_english_mode(main_window):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    set_language("en")
    try:
        texts = [
            main_window._v2_build_cost_report([])["title"],
            main_window._v2_build_cost_report([], for_post_eval=True)["title"],
            main_window._v2_report_title(["Project A"], "dynamic"),
            main_window._v2_report_title(["Project A"], "post_eval"),
            main_window._v2_report_title(["Project A", "Project B"], "dynamic"),
        ]
        _assert_no_cjk(texts, where="cost report titles")
    finally:
        set_language(previous_language)


def test_cost_report_capture_picker_and_prompt_are_english(main_window, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    import costflow.views.project_picker_dialog as project_picker_dialog

    seen: dict[str, object] = {}
    prompts: list[tuple[str, str]] = []

    class _FakePicker:
        def __init__(self, projects, multi, title, parent=None):
            seen["title"] = title
            seen["projects"] = projects

        def exec(self):
            return QDialog.DialogCode.Accepted

        def selected_ids(self):
            return []

    monkeypatch.setattr(
        main_window,
        "_v2_metrics_areas_and_names",
        lambda: ({}, {"P1": "Project A"}),
    )
    monkeypatch.setattr(project_picker_dialog, "ProjectPickerDialog", _FakePicker)
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(
            lambda _parent, title, text: (
                prompts.append((title, text)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    set_language("en")
    try:
        main_window._v2_on_cost_report_capture()
        texts = [str(seen["title"])]
        texts.extend(text for pair in prompts for text in pair)
        _assert_no_cjk(texts, where="cost report capture picker/prompt")
    finally:
        set_language(previous_language)


def test_cost_report_generate_picker_is_english(main_window, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    _create_snapshot(main_window)
    captured: dict[str, QDialog] = {}

    def _fake_exec(self, *args, **kwargs):
        captured["dialog"] = self
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _fake_exec)

    set_language("en")
    try:
        main_window._v2_on_cost_report_generate()
        dialog = captured["dialog"]
        texts = [dialog.windowTitle()]
        for widget in dialog.findChildren((QLabel, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
        _assert_no_cjk(texts, where="cost report generate picker")
    finally:
        set_language(previous_language)


def test_cost_report_version_choice_labels_are_english(main_window, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    import costflow.views.report_version_dialog as report_version_dialog

    snapshot_id = _create_snapshot(main_window)
    budget_version_id = ProjectBudgetVersionDAO(main_window._costflow_db).add_version(
        LOCAL_ORG_ID,
        "P1",
        _sample_budget_version(),
    )
    seen: dict[str, object] = {}

    class _FakeDialog:
        def __init__(self, projects, parent=None):
            seen["projects"] = projects

        def exec(self):
            return QDialog.DialogCode.Accepted

        def selections(self):
            return {
                "P1": {
                    "current": snapshot_id,
                    "previous": "",
                    "budget_version_id": budget_version_id,
                }
            }

    monkeypatch.setattr(report_version_dialog, "ReportVersionDialog", _FakeDialog)

    set_language("en")
    try:
        result = main_window._v2_pick_report_versions(["P1"], {"P1": "Project A"})
        assert result["P1"]["current"] == snapshot_id
        project = seen["projects"][0]
        texts = [snap["label"] for snap in project["snapshots"]]
        texts.extend(budget["label"] for budget in project["budget_versions"])
        _assert_no_cjk(texts, where="cost report version labels")
    finally:
        set_language(previous_language)


def test_cost_report_delete_prompt_is_english(main_window, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    snapshot_id = _create_snapshot(main_window, label="Latest")
    prompts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                prompts.append((title, text)) or QMessageBox.StandardButton.No
            )
        ),
    )

    set_language("en")
    try:
        main_window._v2_on_cost_report_delete_snapshot(snapshot_id)
        _assert_no_cjk([text for pair in prompts for text in pair], where="delete snapshot prompt")
    finally:
        set_language(previous_language)


def test_cost_report_export_dialogs_are_english(main_window, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    dialogs: list[tuple[str, str, str]] = []
    infos: list[tuple[str, str]] = []

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(
            lambda _parent, title, text: (
                infos.append((title, text)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(
            lambda _parent, title, name, file_filter: (
                dialogs.append((title, name, file_filter)) or ("", "")
            )
        ),
    )

    set_language("en")
    try:
        main_window._v2_on_cost_report_export("pdf")
        main_window._v2_cost_report_widget.set_report_html(dynamic_html="<h1>Report</h1>")
        main_window._v2_on_cost_report_export("word")
        main_window._v2_on_cost_report_export("pdf")

        texts = [text for pair in infos for text in pair]
        for title, name, file_filter in dialogs:
            texts.extend([title, name, file_filter])
        _assert_no_cjk(texts, where="cost report export dialogs")
    finally:
        set_language(previous_language)


def test_cost_report_history_dialog_is_english(main_window, monkeypatch):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    from costflow.db import SettingsDAO

    SettingsDAO(main_window._costflow_db).set("cloud.business_api_read_models", "0")
    dao = ReportVersionDAO(main_window._costflow_db)
    dao.create_version(
        "local",
        report_type="dynamic",
        title="Weekly Report",
        html="<p>ok</p>",
        generated_by="alice",
    )
    captured: dict[str, QDialog] = {}

    def _fake_exec(self, *args, **kwargs):
        captured["dialog"] = self
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", _fake_exec)

    set_language("en")
    try:
        main_window._v2_on_cost_report_history()
        dialog = captured["dialog"]
        texts = [dialog.windowTitle()]
        for widget in dialog.findChildren(QLabel):
            if widget.text():
                texts.append(widget.text())
        lst = dialog.findChild(QListWidget)
        for row in range(lst.count()):
            texts.append(lst.item(row).text())
        _assert_no_cjk(texts, where="cost report history dialog")
    finally:
        set_language(previous_language)
