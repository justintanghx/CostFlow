"""The budget chooser waits for a verified directory without owning its worker."""

import ast
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PyQt6.QtCore import QEventLoop, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication, QDialog, QProgressDialog, QWidget

from costflow.services.budget_import_selection import BudgetProjectCatalogUnavailable

CATALOG = {"project-one": {"project_id": "project-one", "project_name": "Synthetic Project"}}


def _controller_methods():
    path = Path(__file__).parents[1] / "costflow/app/controllers/analysis.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    controller = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "AnalysisMixin")
    names = {"_v2_wait_for_budget_project_catalog", "_v2_choose_budget_import"}
    methods = [node for node in controller.body if isinstance(node, ast.FunctionDef)
               and node.name in names]
    assert {node.name for node in methods} == names
    namespace = {"QApplication": QApplication, "QDialog": QDialog,
                 "QProgressDialog": QProgressDialog, "QEventLoop": QEventLoop,
                 "QTimer": QTimer, "Qt": Qt, "_ui_t": lambda key: key}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), namespace)
    return {name: namespace[name] for name in names}


@pytest.mark.parametrize("import_type,refresh_catalog", [
    ("project_budget", True), ("project_master", True), ("project_area", True),
    ("contract_ledger", False), ("off_process_cost", False),
])
def test_completed_import_refreshes_shared_directory_and_view_only(import_type, refresh_catalog):
    path = Path(__file__).parents[1] / "costflow/app/controllers/analysis.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    controller = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "AnalysisMixin")
    method = next(node for node in controller.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_v2_refresh_after_business_import")
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    calls = []
    owner = SimpleNamespace(
        _v2_cloud_authority_active=lambda: True,
        _v2_request_navigation_project_catalog=lambda **kwargs: calls.append(("directory", kwargs)),
        _v2_request_authoritative_view=lambda: calls.append(("view", {})),
    )
    namespace[method.name](owner, import_type)
    assert calls == ([("directory", {"force": True})] if refresh_catalog else []) + [("view", {})]


class CatalogWorker(QObject):
    loaded = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, object)
    finished = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.running = True
        self.cancel_calls = 0

    def isRunning(self):
        return self.running

    def cancel(self):
        self.cancel_calls += 1


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app):
    class Window(QWidget):
        def __init__(self):
            super().__init__()
            self._nav_cloud_project_catalog = {}
            self._nav_cloud_project_catalog_revision = ""
            self._v2_cloud_account_id = "account-one"
            self._v2_cloud_org_id = "org-one"
            self._v2_cloud_transport_epoch = 7
            self.session_id = "session-one"
            self._costflow_cloud = SimpleNamespace(session_id=lambda: self.session_id)
            self.session = SimpleNamespace(user_id="account-one", org_id="org-one")
            self._v2_navigation_catalog_worker = None
            self.request_calls = 0
            self.workers_created = 0
            self.on_request = None

        def _v2_request_navigation_project_catalog(self):
            self.request_calls += 1
            if self._v2_navigation_catalog_worker is None:
                self._v2_navigation_catalog_worker = CatalogWorker(self)
                self.workers_created += 1
            if self.on_request is not None:
                QTimer.singleShot(0, self.on_request)
            return True

        def accept_catalog(self):
            self._nav_cloud_project_catalog = dict(CATALOG)
            self._nav_cloud_project_catalog_revision = "catalog-r1"

        def emit_loaded(self):
            self._v2_navigation_catalog_worker.loaded.emit(1, (), {})

    for name, method in _controller_methods().items():
        setattr(Window, name, method)
    widget = Window()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("existing_worker", [False, True])
def test_cold_catalog_requests_once_and_waits_for_shared_worker(window, existing_worker):
    if existing_worker:
        window._v2_navigation_catalog_worker = CatalogWorker(window)
    original_worker = window._v2_navigation_catalog_worker

    def ready():
        window.accept_catalog()
        window.emit_loaded()

    window.on_request = ready
    assert window._v2_wait_for_budget_project_catalog(timeout_ms=100)
    assert window.request_calls == 1
    assert window.workers_created == int(not existing_worker)
    worker = window._v2_navigation_catalog_worker
    if existing_worker:
        assert worker is original_worker
    assert worker.cancel_calls == 0
    assert window._nav_cloud_project_catalog == CATALOG


def test_warm_complete_catalog_needs_no_request(window):
    window.accept_catalog()
    assert window._v2_wait_for_budget_project_catalog(timeout_ms=1)
    assert window.request_calls == 0
    assert window._v2_navigation_catalog_worker is None


def _cancel_local_wait():
    dialogs = [widget for widget in QApplication.allWidgets()
               if isinstance(widget, QProgressDialog)]
    assert dialogs, "the cold directory wait must expose its cancel progress dialog"
    for dialog in dialogs:
        dialog.cancel()
        dialog.canceled.emit()


def test_cancel_wait_does_not_cancel_shared_catalog_worker(window):
    window.on_request = _cancel_local_wait
    assert window._v2_wait_for_budget_project_catalog(timeout_ms=100) is False
    assert window.request_calls == 1
    assert window._v2_navigation_catalog_worker.cancel_calls == 0
    assert window._v2_navigation_catalog_worker.running


@pytest.mark.parametrize("terminal", ["failed", "finished_without_catalog", "timeout"])
def test_failed_or_timed_out_catalog_does_not_admit_chooser(window, terminal):
    def finish():
        worker = window._v2_navigation_catalog_worker
        if terminal == "failed":
            worker.failed.emit(1, (), RuntimeError("synthetic directory failure"))
        else:
            worker.running = False
            worker.finished.emit()

    if terminal != "timeout":
        window.on_request = finish
    with pytest.raises(BudgetProjectCatalogUnavailable) as caught:
        window._v2_wait_for_budget_project_catalog(timeout_ms=1 if terminal == "timeout" else 100)
    assert caught.value.code == "budget_project_catalog_unavailable"
    assert window.request_calls == 1
    assert window._v2_navigation_catalog_worker.cancel_calls == 0


@pytest.mark.parametrize("missing", ["catalog", "revision", "both"])
def test_incomplete_or_empty_loaded_catalog_is_not_success(window, missing):
    def incomplete():
        window.accept_catalog()
        if missing in {"catalog", "both"}:
            window._nav_cloud_project_catalog = {}
        if missing in {"revision", "both"}:
            window._nav_cloud_project_catalog_revision = ""
        window.emit_loaded()

    window.on_request = incomplete
    with pytest.raises(BudgetProjectCatalogUnavailable):
        window._v2_wait_for_budget_project_catalog(timeout_ms=100)
    assert window._v2_navigation_catalog_worker.cancel_calls == 0


@pytest.mark.parametrize("changed", ["session", "org", "account", "epoch"])
def test_catalog_loaded_after_identity_change_is_rejected(window, changed):
    def stale():
        window.accept_catalog()
        if changed == "session":
            window.session_id = "session-two"
        elif changed == "org":
            window._v2_cloud_org_id = "org-two"
            window.session.org_id = "org-two"
        elif changed == "account":
            window._v2_cloud_account_id = "account-two"
            window.session.user_id = "account-two"
        else:
            window._v2_cloud_transport_epoch += 1
        window.emit_loaded()

    window.on_request = stale
    with pytest.raises(BudgetProjectCatalogUnavailable):
        window._v2_wait_for_budget_project_catalog(timeout_ms=100)
    assert window._v2_navigation_catalog_worker.cancel_calls == 0


@pytest.fixture
def chooser_dialog(monkeypatch):
    """Only replace the chooser boundary; the directory wait uses real Qt."""
    state = SimpleNamespace(created=[], deleted=0)
    module_name = "costflow.views.budget_import_selection_dialog"
    module = ModuleType(module_name)

    class Dialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, file_path, projects, parent, *, cached=None):
            state.created.append((file_path, projects, parent, cached))
            self.catalog = {"file_sha256": "0" * 64, "sheets": []}

        def exec(self):
            return self.DialogCode.Accepted

        def selection(self):
            return {"synthetic": "explicit selection"}

        def expected_groups(self):
            return []

        def preview_text(self):
            return "synthetic selection explanation"

        def deleteLater(self):
            state.deleted += 1

    module.BudgetWorkbookBatchDialog = Dialog
    monkeypatch.setitem(sys.modules, module_name, module)
    return state


def test_cold_chooser_waits_then_opens_original_selection_boundary(window, chooser_dialog):
    def ready():
        window.accept_catalog()
        window.emit_loaded()

    window.on_request = ready
    choice, explanation, guard, _expected = window._v2_choose_budget_import("synthetic-budget.xlsx")
    assert window.request_calls == 1
    assert choice == {"synthetic": "explicit selection"}
    assert explanation == "synthetic selection explanation"
    assert guard()
    assert len(chooser_dialog.created) == 1 and chooser_dialog.deleted == 1
    assert chooser_dialog.created[0][0] == "synthetic-budget.xlsx"
    assert chooser_dialog.created[0][1] == [CATALOG["project-one"]]


def test_cancel_cold_chooser_returns_none_before_any_selection(window, chooser_dialog):
    # None is the retained import entry's no-lifecycle terminal; the original
    # entry regression separately checks that cancellation creates no adapter.
    window.on_request = _cancel_local_wait
    assert window._v2_choose_budget_import("synthetic-budget.xlsx") is None
    assert chooser_dialog.created == []
    assert window._v2_navigation_catalog_worker.cancel_calls == 0


@pytest.mark.parametrize("terminal", ["failed", "timeout", "empty"])
def test_cold_chooser_never_opens_before_directory_acceptance(
    window, chooser_dialog, monkeypatch, terminal,
):
    actual_wait = window._v2_wait_for_budget_project_catalog
    monkeypatch.setattr(window, "_v2_wait_for_budget_project_catalog",
                        lambda: actual_wait(timeout_ms=1 if terminal == "timeout" else 100))

    def reject():
        worker = window._v2_navigation_catalog_worker
        if terminal == "failed":
            worker.failed.emit(1, (), RuntimeError("synthetic directory failure"))
        else:
            window._nav_cloud_project_catalog_revision = "catalog-r1"
            window.emit_loaded()

    if terminal != "timeout":
        window.on_request = reject
    with pytest.raises(BudgetProjectCatalogUnavailable):
        window._v2_choose_budget_import("synthetic-budget.xlsx")
    assert chooser_dialog.created == []
    assert window._v2_navigation_catalog_worker.cancel_calls == 0


@pytest.mark.parametrize("changed", ["revision", "session", "org"])
def test_original_choice_guard_still_tracks_directory_session_and_org(window, chooser_dialog, changed):
    window.accept_catalog()
    _choice, _explanation, guard, _expected = window._v2_choose_budget_import("synthetic-budget.xlsx")
    assert guard()
    assert window.request_calls == 0
    if changed == "revision":
        window._nav_cloud_project_catalog_revision = "catalog-r2"
    elif changed == "session":
        window.session_id = "session-two"
    else:
        window._v2_cloud_org_id = "org-two"
    assert not guard()
    assert chooser_dialog.deleted == 1


@pytest.mark.parametrize("language", ["zh", "en"])
def test_catalog_failure_uses_its_specific_localized_message(language):
    from costflow.app.controllers.refresh import _render_source_import_failure
    from costflow.services.i18n import current_language, set_language, t

    original = current_language()
    set_language(language)
    try:
        message = _render_source_import_failure({
            "code": "budget_project_catalog_unavailable", "diagnostics_id": "synthetic",
        })
        assert t("import.failed.budget_project_catalog") in message
        assert t("import.failed.lifecycle") not in message
        assert "synthetic" in message
    finally:
        set_language(original)
