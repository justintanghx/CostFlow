"""New choice entry only: no real workbook scan, upload, preview or database."""

import ast
import copy
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from costflow.services.budget_import_selection import (
    BudgetImportSelection,
    format_budget_server_preview,
)


@pytest.fixture
def catalog():
    sheet = {
        "sheet_name": "Version A",
        "rows": 8,
        "columns": 3,
        "header": {"header_row_number": 1},
        "source_title_cells": ["Project label"],
        "version_flags": ["initial"],
        "amount_columns": [
            {
                "column": 3,
                "label": "Budget",
                "source_rows": [
                    {"row": 2, "cost_code": "01-00-0000", "amount": "500"},
                    {"row": 3, "cost_code": "01-21-0010", "amount": "80"},
                ],
                "summary_row_candidates": [
                    {"row": 6, "amount": "200", "labels": ["Project total"]},
                    {"row": 7, "amount": "0", "labels": ["Explicit zero"]},
                ],
                "source_total_references": [],
                "heuristic_summary_row": 2,
                "heuristic_summary_amount": "500",
            }
        ],
    }
    other = copy.deepcopy(sheet)
    other["sheet_name"] = "Version B (old)"
    return {"file_sha256": "a" * 64, "sheets": [sheet, other]}


@pytest.fixture
def projects():
    return [
        {"project_id": "p1", "project_name": "Project One"},
        {"project_id": "p2", "project_name": "Project Two"},
    ]


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def test_choice_is_explicit_preserves_source_and_accepts_explicit_zero(catalog, projects):
    before = copy.deepcopy(catalog)
    model = BudgetImportSelection(catalog, projects)
    assert model.chosen == []
    with pytest.raises(ValueError):
        model.selection()
    with pytest.raises(ValueError, match="choose_project"):
        model.add("Version A", "Project One", 3, 6)
    model.add("Version A", "p1", 3, 7)
    assert model.selection()["sheets"][0]["summary_row"] == 7
    assert "0" in model.preview_text()
    assert catalog == before


def test_same_project_never_last_sheet_wins(catalog, projects):
    model = BudgetImportSelection(catalog, projects)
    model.add("Version A", "p1", 3, 6)
    with pytest.raises(ValueError, match="duplicate_project"):
        model.add("Version B (old)", "p1", 3, 6)
    assert model.chosen[0]["sheet_name"] == "Version A"
    model.remove("Version A")
    model.add("Version B (old)", "p1", 3, 6)
    assert model.chosen[0]["sheet_name"] == "Version B (old)"


def test_dialog_requires_all_choices_and_shows_source_and_exclusions(app, catalog, projects):
    from costflow.views.budget_import_selection_dialog import BudgetImportSelectionDialog

    dialog = BudgetImportSelectionDialog("not-read.xlsx", projects, catalog=catalog)
    ok = dialog.buttons.button(QDialogButtonBox.StandardButton.Ok)
    assert not ok.isEnabled() and dialog.worker is None
    QTest.mouseClick(dialog.add, Qt.MouseButton.LeftButton)
    assert not ok.isEnabled()
    dialog.sheet.setCurrentIndex(dialog.sheet.findData("Version A"))
    dialog.set_project("p1")
    dialog.column.setCurrentIndex(dialog.column.findData(3))
    dialog.total.setCurrentIndex(dialog.total.findData(6))
    dialog.version_ok.setChecked(True)
    dialog.total_ok.setChecked(True)
    QTest.mouseClick(dialog.add, Qt.MouseButton.LeftButton)
    assert ok.isEnabled() and dialog.chosen.count() == 1
    assert "200" in dialog.details.toPlainText()
    assert "2–8" in dialog.details.toPlainText()
    assert (
        "不自动去重" in dialog.details.toPlainText()
        or "no automatic deduplication" in dialog.details.toPlainText()
    )
    assert dialog.selection()["sheets"][0]["project_id"] == "p1"
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    dialog.deleteLater()
    app.processEvents()


def test_changing_version_resets_project_and_duplicate_failure_is_visible(app, catalog, projects):
    from costflow.views.budget_import_selection_dialog import BudgetImportSelectionDialog

    dialog = BudgetImportSelectionDialog("not-read.xlsx", projects, catalog=catalog)
    for name in ("Version A", "Version B (old)"):
        dialog.sheet.setCurrentIndex(dialog.sheet.findData(name))
        assert dialog.project_id is None
        dialog.set_project("p1")
        dialog.column.setCurrentIndex(dialog.column.findData(3))
        dialog.total.setCurrentIndex(dialog.total.findData(6))
        dialog.version_ok.setChecked(True)
        dialog.total_ok.setChecked(True)
        QTest.mouseClick(dialog.add, Qt.MouseButton.LeftButton)
    assert len(dialog.model.chosen) == 1
    assert "重复" in dialog.status.text() or "duplicate" in dialog.status.text()
    dialog.reject()
    assert dialog.result() == QDialog.DialogCode.Rejected
    dialog.deleteLater()
    app.processEvents()


def test_worker_reuses_matching_readonly_catalog_without_rescan(tmp_path, monkeypatch, catalog):
    from costflow.workers.budget_import_selection_worker import BudgetImportSelectionWorker

    path = tmp_path / "budget.xlsx"
    path.write_bytes(b"synthetic source")
    catalog["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(
        "costflow.workers.budget_import_selection_worker.scan_budget_workbook",
        lambda *a, **k: pytest.fail("existing scan must be reused"),
    )
    worker = BudgetImportSelectionWorker(str(path), cached=catalog)
    worker.run()
    assert worker.catalog is catalog and worker.error is None


def test_close_during_local_read_cancels_without_request(app, tmp_path, monkeypatch):
    from costflow.services.budget_workbook_reader import BudgetScanCancelled
    from costflow.views.budget_import_selection_dialog import BudgetImportSelectionDialog

    started = threading.Event()

    def scan(_path, *, cancelled):
        started.set()
        while not cancelled():
            time.sleep(0.005)
        raise BudgetScanCancelled()

    monkeypatch.setattr(
        "costflow.workers.budget_import_selection_worker.scan_budget_workbook", scan
    )
    path = tmp_path / "source.xlsx"
    path.write_bytes(b"synthetic")
    dialog = BudgetImportSelectionDialog(str(path), [])
    assert started.wait(2)
    dialog.reject()
    deadline = time.monotonic() + 2
    while dialog.worker.isRunning() and time.monotonic() < deadline:
        QTest.qWait(10)
    app.processEvents()
    assert not dialog.worker.isRunning() and dialog.worker.cancelled
    assert dialog.result() == QDialog.DialogCode.Rejected
    dialog.deleteLater()
    app.processEvents()


def test_cancel_propagates_through_calculator_instead_of_becoming_blank():
    from costflow.services.budget_workbook_reader import BudgetScanCancelled, _BoundedCalc

    raw = {(1, 2): "=SUM(A1:A3000)"}
    calc = _BoundedCalc({}, raw, time.monotonic() + 30, cancelled=lambda: True)
    with pytest.raises(BudgetScanCancelled):
        calc.value(1, 2)


def test_adapter_binds_scope_and_keeps_old_pending_identity(tmp_path, monkeypatch):
    from costflow.services import business_api_source_imports as imports

    path = tmp_path / "budget.xlsx"
    path.write_bytes(b"synthetic")
    adapter = imports.BusinessApiFileImportAdapter(
        object(), SimpleNamespace(session_id=lambda: "session")
    )
    monkeypatch.setattr(adapter, "_import_base_revision", lambda *_: 7)
    monkeypatch.setattr(imports, "build_raw_file_import_client_from_cloud", lambda *_: object())
    old_slot = imports._pending_identity_slot(
        org_id="local", import_type="project_budget", file_path=str(path)
    )
    old = json.dumps({"idempotency_key": "old-key", "base_revision": 3})
    adapter._pending_import_identities[old_slot] = old
    mapping = {
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sheets": [{"sheet_name": "A", "project_id": "p1", "budget_column": 3, "summary_row": 6}],
    }
    lifecycle = adapter.begin_import(
        import_type="project_budget", file_path=str(path), column_mapping=mapping
    )
    assert lifecycle._worker._request.project_ids == ("p1",)
    assert lifecycle._worker._request.idempotency_key != "old-key"
    assert not lifecycle._worker._resume_existing
    assert adapter._pending_import_identities[old_slot] == old
    path.write_bytes(b"changed source")
    monkeypatch.setattr(
        adapter,
        "_import_base_revision",
        lambda *_: pytest.fail("changed file must fail before revision lookup"),
    )
    with pytest.raises(ValueError, match="file_changed"):
        adapter.begin_import(
            import_type="project_budget", file_path=str(path), column_mapping=mapping
        )


def test_original_entry_uses_verified_roster_and_cancellation_creates_no_lifecycle(
    monkeypatch, catalog
):
    from costflow.views import budget_import_selection_dialog as module

    source = Path("costflow/app/controllers/analysis.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    method = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_v2_choose_budget_import"
    )
    namespace = {"_ui_t": lambda key: key}
    exec(
        compile(ast.Module(body=[method], type_ignores=[]), "real-budget-entry", "exec"), namespace
    )
    seen = []

    class Dialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, path, projects, parent, **kwargs):
            self.catalog = catalog
            seen.extend(projects)

        def exec(self):
            return self.DialogCode.Rejected

        def deleteLater(self):
            pass

    monkeypatch.setattr(module, "BudgetWorkbookBatchDialog", Dialog)
    owner = SimpleNamespace(
        _nav_cloud_project_catalog={"stable-p1": {"project_name": "Verified name"}},
        _nav_cloud_project_catalog_revision="r7",
        _costflow_cloud=SimpleNamespace(session_id=lambda: "session"),
        _v2_cloud_org_id="local",
    )
    assert namespace["_v2_choose_budget_import"](owner, "not-read.xlsx") is None
    assert seen[0]["project_id"] == "stable-p1"
    assert owner._v2_budget_import_catalog is catalog


def test_server_preview_explains_source_count_and_kept_duplicates():
    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.services.i18n import t

    preview = {
        "report": {
            "budget": {
                "version_records": 1,
                "source_coded_rows": 5,
                "selected_sheets": [
                    {
                        "sheet_name": "Version A",
                        "selected_summary_row": 6,
                        "selected_summary_amount": "200",
                        "detail_start_row": 2,
                        "detail_end_row": 5,
                        "excluded_project_footer_rows": [4],
                        "repeated_codes": {"01-00-0000": 2},
                    }
                ],
            }
        }
    }
    text = format_budget_server_preview("Budget", preview, True)
    assert "source row 6: 200" in text and "2–5" in text and "retained" in text
    preview["report"]["identity_reconciliation"] = {"confirm_allowed": False}
    assert t("import.preview.blocked") in format_source_import_preview("Budget", preview)


def test_accepted_entry_guard_tracks_catalog_session_and_org(monkeypatch, catalog):
    from costflow.views import budget_import_selection_dialog as module

    source = ast.parse(Path("costflow/app/controllers/analysis.py").read_text(encoding="utf-8"))
    method = next(
        n
        for n in ast.walk(source)
        if isinstance(n, ast.FunctionDef) and n.name == "_v2_choose_budget_import"
    )
    namespace = {"_ui_t": lambda key: key}
    exec(compile(ast.Module(body=[method], type_ignores=[]), "budget-entry", "exec"), namespace)
    mapping = {"file_sha256": catalog["file_sha256"], "sheets": []}

    class Dialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, *args, **kwargs):
            self.catalog = catalog

        def exec(self):
            return self.DialogCode.Accepted

        def selection(self):
            return mapping

        def expected_groups(self):
            return []

        def preview_text(self):
            return "local choices"

        def deleteLater(self):
            pass

    monkeypatch.setattr(module, "BudgetWorkbookBatchDialog", Dialog)
    cloud = SimpleNamespace(value="session")
    cloud.session_id = lambda: cloud.value
    owner = SimpleNamespace(
        _nav_cloud_project_catalog={"stable-p1": {"project_name": "Verified name"}},
        _nav_cloud_project_catalog_revision="r7",
        _costflow_cloud=cloud,
        _v2_cloud_org_id="org",
    )
    selected, detail, current, _expected = namespace[method.name](owner, "not-read.xlsx")
    assert selected is mapping and detail == "local choices" and current()
    for obj, key, value in (
        (owner, "_nav_cloud_project_catalog_revision", "r8"),
        (owner, "_v2_cloud_org_id", "other-org"),
        (cloud, "value", "other-session"),
    ):
        previous = getattr(obj, key)
        setattr(obj, key, value)
        assert not current()
        setattr(obj, key, previous)
        assert current()


def test_server_report_does_not_hide_coded_rows_after_selected_total():
    from costflow.services.budget_workbook_reader import selected_budget_report

    values = [
        ["Cost Code", "Item", "Budget"],
        ["01-00-0000", "Source parent", "100"],
        ["01-21-0010", "Source child", "80"],
        ["", "Interim total", "100"],
        ["", "", ""],
        ["02-00-0000", "Later coded cost", "50"],
    ]
    report = selected_budget_report(
        [
            {
                "grid": {"values": values},
                "column_label_map": {"0": "cost_code", "1": "item", "2": "budget"},
                "header_row_number": 1,
                "validated_summary_row": 3,
                "sheet_name": "Synthetic",
                "project_hint": "p1",
            }
        ]
    )
    row = report["selected_sheets"][0]
    assert row["detail_start_row"] == 2 and row["detail_end_row"] == 6
    assert row["excluded_summary_row"] == 4 and row["source_coded_rows"] == 3
    assert row["budget_column"] == 3 and row["preserved_source_rows"] == 6


@pytest.mark.parametrize("matches", [False, True])
def test_real_controller_worker_chain_passes_mapping_to_synthetic_lifecycle(app, monkeypatch, matches):
    from PyQt6.QtWidgets import QMessageBox, QProgressDialog, QWidget

    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog

    names = {
        "_v2_run_business_import_file_lifecycle",
        "_v2_on_business_import_progress",
        "_v2_cancel_business_import",
        "_v2_close_business_import_progress",
        "_v2_on_business_import_preview",
        "_v2_on_business_import_confirmed",
        "_v2_on_business_import_cancelled",
        "_v2_on_business_import_failed",
        "_v2_on_business_import_worker_finished",
        "_v2_quit_business_import_loop",
    }
    tree = ast.parse(Path("costflow/app/controllers/analysis.py").read_text(encoding="utf-8"))
    methods = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = {
        "os": os,
        "Qt": Qt,
        "QMessageBox": QMessageBox,
        "QProgressDialog": QProgressDialog,
        "_ui_t": lambda key: key,
    }
    exec(compile(ast.Module(body=methods, type_ignores=[]), "controller-chain", "exec"), namespace)
    owner = type("BudgetOwner", (QWidget,), {n: namespace[n] for n in names})()
    mapping = {
        "file_sha256": "a" * 64,
        "sheets": [{"sheet_name": "A", "project_id": "p1", "budget_column": 3, "summary_row": 6}],
    }
    expected = [dict(sheet_name="A", project_hint="p1", budget_column=3,
                     selected_summary_row=6, selected_summary_amount="200")]
    owner._v2_choose_budget_import = lambda _: ([mapping], "local choices", lambda: True, [expected])
    calls, prompts = [], []

    class Lifecycle:
        def preview(self, **kwargs):
            calls.append("synthetic-preview")
            return {
                "status": "awaiting_confirmation",
                "report": {
                    "budget": {"version_records": 1, "source_coded_rows": 3, "selected_sheets": copy.deepcopy(expected) if matches else []}
                },
            }

        def cancel_preview(self):
            calls.append("synthetic-cancel")
            return {"status": "cancelled"}

        def confirm(self):
            assert matches
            calls.append("synthetic-confirm")
            return {"status": "succeeded", "rows_imported": 1}

    def begin_import(**kwargs):
        calls.append(kwargs)
        return Lifecycle()

    def cancel_question(parent, title, prompt):
        prompts.append(prompt)
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(SourceImportPreviewDialog, "question", cancel_question)
    status, payload = owner._v2_run_business_import_file_lifecycle(
        adapter=SimpleNamespace(begin_import=begin_import),
        import_type="project_budget",
        file_path="synthetic-not-read.xlsx",
        title="Budget",
    )
    if matches:
        assert status == "confirmed" and payload["rows_imported"] == 1
        assert calls[1:] == ["synthetic-preview", "synthetic-confirm"]
    else:
        assert status == "failed" and "budget_batch_preview_mismatch" in str(payload)
        assert calls[1:] == ["synthetic-preview", "synthetic-cancel"]
    assert calls[0]["column_mapping"] is mapping
    assert not prompts  # confirmed choices never need a per-group dialog
    owner.deleteLater()
    app.processEvents()


def test_batch_groups_one_hundred_sheets_keep_transport_limits(catalog, projects):
    from costflow.services.budget_import_selection import budget_selection_groups
    sheets, rows = [], []
    for i in range(100):
        sheet = copy.deepcopy(catalog['sheets'][0])
        sheet['sheet_name'] = f'Project {i}'
        sheets.append(sheet)
        rows.append(dict(sheet_name=sheet['sheet_name'], project_id=f'p{i}', budget_column=3, summary_row=6))
    model = BudgetImportSelection(dict(catalog, sheets=sheets), projects)
    groups = budget_selection_groups(model, rows)
    assert len(groups) == 13
    assert [r for g in groups for r in g['sheets']] == rows
    with pytest.raises(ValueError, match='duplicate_project'):
        budget_selection_groups(model, rows + [dict(rows[0], sheet_name='Other')])


def test_batch_dialog_reuses_table_and_suggests_project_total(catalog, projects, app):
    from costflow.views.budget_import_selection_dialog import BudgetWorkbookBatchDialog
    first = catalog['sheets'][0]
    first['sheet_name'] = 'Project One'
    first['version_flags'] = []
    first['header']['column_label_map'] = {'0': 'cost_code', '1': 'description', '2': 'budget'}
    dialog = BudgetWorkbookBatchDialog('budget.xlsx', projects, catalog=catalog)
    assert dialog.match.table.rowCount() == 2
    assert dialog.match._pickers[0].current_pid() == 'p1'
    assert dialog._totals[0].currentData() == 6
    assert dialog.match._checks[0].isChecked()
    assert not dialog.match._checks[1].isChecked()
    assert '3:' in dialog.match.table.item(0, 6).text()
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selection()[0]['sheets'][0]['summary_row'] == 6
    assert dialog.expected_groups()[0][0]['selected_summary_amount'] == '200'
    dialog.deleteLater()


def test_batch_preview_binds_amount_project_and_source_coordinates():
    from costflow.services.budget_import_selection import budget_preview_matches_selection
    expected = [dict(sheet_name='A', project_hint='p1', budget_column=3,
                     selected_summary_row=6, selected_summary_amount='200')]
    preview = {'report': {'budget': {'version_records': 1, 'selected_sheets': copy.deepcopy(expected)}}}
    assert budget_preview_matches_selection(preview, expected)
    for key, value in [('project_hint', 'p2'), ('budget_column', 4),
                       ('selected_summary_row', 7), ('selected_summary_amount', '201')]:
        bad = copy.deepcopy(preview)
        bad['report']['budget']['selected_sheets'][0][key] = value
        assert not budget_preview_matches_selection(bad, expected)
    assert not budget_preview_matches_selection({}, expected)
