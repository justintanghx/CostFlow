"""Offline Qt regression for the real permission controller and delete entry.

Only the network worker is controlled. No database, credentials or real contract
is opened. The delete dispatcher is loaded from its source AST to avoid booting
the unrelated application; its terminal is an in-memory spy.
"""
from __future__ import annotations

import ast
import importlib.util
import inspect
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QLineEdit, QWidget

from costflow.services.i18n import t
from costflow.services.permission_contract import (
    ACTION_EDIT_BUSINESS,
    ACTION_IMPORT_CONTRACT_LEDGER,
)
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode

_controller_path = Path(__file__).parents[1] / "costflow/app/controllers/authority_access.py"
_spec = importlib.util.spec_from_file_location("permission_controller_under_test", _controller_path)
authority_access = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(authority_access)
AuthorityAccessMixin = authority_access.AuthorityAccessMixin
_qt_single_shot = QTimer.singleShot


class Signal:
    def connect(self, callback):
        self.callback = callback


class Guard:
    def __init__(self):
        self.generation = 0

    def begin(self):
        self.generation += 1
        return self.generation

    def is_current(self, generation):
        return generation == self.generation


class Worker:
    def __init__(self, *, generation, guard, load, parent):
        self.generation = generation
        self.loaded, self.failed = Signal(), Signal()
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


class Window(AuthorityAccessMixin, QWidget):
    def __init__(self):
        super().__init__()
        self.user = "synthetic-editor"
        self.session_id = "synthetic-session"
        self._costflow_db = object()
        self.status = ""
        self.deleted = 0
        self.uploads = []

    def _current_user_id(self):
        return self.user

    def _v2_business_api_mode(self):
        return True

    def _v2_scoped_cloud_session_id(self):
        return self.session_id

    def _v2_publish_permission_status(self, text, *, error):
        self.status = text

    def _v2_master_view_kind(self):
        return "contract_ledger"

    def _v2_ledger_delete_selected(self):
        self.deleted += 1

    def _v2_upload_import_file_to_cloud(self, **options):
        self.uploads.append(options)

    def _v2_scoped_auth_failure(self, error):
        return isinstance(error, PermissionError)

    def _v2_on_cloud_session_lost(self, reason):
        self._costflow_session_readonly_reason = reason
        self._v2_clear_permission_snapshot()


tree = ast.parse((Path(__file__).parents[1] / "costflow/app/controllers/analysis.py").read_text(encoding="utf-8"))
delete_entry = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_v2_master_delete_selected")
entry_globals = {}
exec(compile(ast.Module(body=[delete_entry], type_ignores=[]), "analysis.py", "exec"), entry_globals)
Window._v2_master_delete_selected = entry_globals["_v2_master_delete_selected"]
entry_globals["inspect"] = inspect
for name in ("_v2_run_guarded_cloud_file_import", "_v2_import_contract_ledger"):
    entry = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[entry], type_ignores=[]), "analysis.py", "exec"), entry_globals)
    setattr(Window, name, entry_globals[name])


class PermissionRefreshLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clock = 100.0
        self.timers = []
        self.warnings = []
        read_models = ModuleType("costflow.services.business_api_read_models")
        read_models.load_business_permission_snapshot_for_desktop = lambda *a, **k: None
        worker_module = ModuleType("costflow.workers.business_api_read_worker")
        worker_module.FlowProjectionReadWorker = Worker
        worker_module.ReadGenerationGuard = Guard
        patches = [
            patch.dict(sys.modules, {read_models.__name__: read_models, worker_module.__name__: worker_module}),
            patch.object(authority_access.time, "monotonic", lambda: self.clock),
            patch.object(QTimer, "singleShot", lambda delay, callback: self.timers.append((delay, callback))),
            patch.object(authority_access.QMessageBox, "warning", lambda *args: self.warnings.append(args[1:])),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.window = Window()
        self.addCleanup(self.window.close)

    def complete(self, allowed=True, projects=(), revision="revision-1", generation=None):
        w = self.window
        result = SimpleNamespace(
            user_id=w.user, project_uids=projects, source="api_live",
            decisions={(p, action): SimpleNamespace(allowed=allowed, reason="server decision")
                       for p in ("", *projects)
                       for action in (ACTION_EDIT_BUSINESS, ACTION_IMPORT_CONTRACT_LEDGER)},
            snapshot_versions={p: revision for p in ("", *projects)},
        )
        w._v2_on_permission_snapshot_loaded(
            w._v2_permission_snapshot_guard.generation if generation is None else generation, result,
        )

    def login(self):
        self.window._v2_prefetch_business_permissions()
        self.complete()

    def test_valid_login_delete_dispatches_without_warning(self):
        self.login()
        self.window._v2_master_delete_selected()
        self.assertEqual(self.window.deleted, 1)
        self.assertEqual(self.warnings, [])

    def test_background_refresh_keeps_valid_delete_permission(self):
        self.login()
        self.clock += 5
        self.window._v2_prefetch_business_permissions(force=True)
        self.window._v2_master_delete_selected()
        self.assertEqual(self.window.deleted, 1, self.warnings)
        self.assertEqual(self.warnings, [])

    def test_background_permission_refresh_does_not_reset_selected_contract(self):
        self.login()
        grid = Grid()
        self.addCleanup(grid.close)
        grid.set_view_mode(ViewMode.CONTRACT_LEDGER)
        row = GridRow(
            row_id="contract-1", record_id=-1, level=0, is_group=False,
            cells={"contract_name": "Test contract"},
            raw_cells={"id": "contract-1", "row_kind": "contract"},
        )
        grid.set_rows([row])
        self.window._v2_dyn_grid = grid
        grid.selectRow(0)
        self.assertTrue(grid.selectionModel().selectedIndexes())
        self.window._v2_repaint_current_authoritative_view = lambda: (grid.set_rows([row]), True)[1]

        self.window._v2_prefetch_business_permissions(force=True)
        self.complete(revision="revision-1")

        selected = grid.selectionModel().selectedIndexes()
        self.assertTrue(selected, "An unchanged lease refresh must not cancel the user's selection")
        self.assertEqual(grid.grid_model().rows()[selected[0].row()].row_id, "contract-1")

    def test_initial_permission_completion_resumes_selected_delete_after_repaint(self):
        grid = Grid()
        self.addCleanup(grid.close)
        grid.set_view_mode(ViewMode.CONTRACT_LEDGER)
        row = GridRow(
            row_id="contract-1", record_id=-1, level=0, is_group=False,
            cells={"contract_name": "Test contract"},
            raw_cells={"id": "contract-1", "row_kind": "contract"},
        )
        grid.set_rows([row])
        self.window._v2_dyn_grid = grid
        grid.selectRow(0)
        self.window._v2_repaint_current_authoritative_view = lambda: (grid.set_rows([row]), True)[1]
        self.window._v2_master_delete_selected()
        self.assertEqual(self.window.deleted, 0)
        binding = self.window._v2_edit_intent_binding()

        self.complete()
        self.assertTrue(grid.selectionModel().selectedIndexes())
        self.assertEqual(binding, self.window._v2_edit_intent_binding())
        for delay, callback in tuple(self.timers):
            if delay == 0:
                callback()

        self.assertEqual(self.window.deleted, 1)
        self.assertTrue(grid.selectionModel().selectedIndexes())

    def test_expired_same_permission_renewal_does_not_reset_grid(self):
        grid = Grid()
        self.addCleanup(grid.close)
        grid.set_view_mode(ViewMode.CONTRACT_LEDGER)
        row = GridRow(
            row_id="contract-1", record_id=-1, level=0, is_group=False,
            cells={"contract_name": "Test contract"},
            raw_cells={"id": "contract-1", "row_kind": "contract"},
        )
        self.window._v2_dyn_grid = grid
        self.window._v2_repaint_current_authoritative_view = lambda: (grid.set_rows([row]), True)[1]
        self.login()
        grid.selectRow(0)
        resets = []
        grid.grid_model().modelReset.connect(lambda: resets.append(True))
        self.clock += 31
        self.window._v2_prefetch_business_permissions(force=True)
        self.assertIsNone(self.window._v2_permission_snapshot)
        self.assertFalse(self.window._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)

        self.complete()

        self.assertEqual(resets, [], "An unchanged expired lease must not reinstall all rows")
        self.assertTrue(grid.selectionModel().selectedIndexes())
        self.assertTrue(self.window._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)

    def test_same_permission_renewal_finishes_installed_ledger_without_repaint(self):
        self._assert_permission_renewal_finishes_ledger(5)

    def test_expired_permission_renewal_finishes_installed_ledger_without_repaint(self):
        self._assert_permission_renewal_finishes_ledger(31)

    def _assert_permission_renewal_finishes_ledger(self, elapsed):
        from costflow.app.controllers.financial_ledger import FinancialLedgerMixin

        w = self.window
        w._v2_cloud_org_id, w._v2_cloud_account_id, w._v2_cloud_project_id = "local", w.user, "p1"
        w._v2_view_mode = ViewMode.COST_CODE
        saved = {"phase": "committed", "published_revision": 1, "published_event_sequence": 20}
        store = SimpleNamespace(load=lambda **kwargs: dict(saved), save=lambda **kwargs: saved.update(kwargs["draft"]))
        w._v2_financial_ledger_store = lambda: store
        for name in ("_v2_financial_ledger_identity", "_v2_save_ledger_draft", "_v2_ledger_authority_displayed"):
            setattr(w, name, getattr(FinancialLedgerMixin, name).__get__(w, type(w)))
        repaints = []
        w._v2_repaint_current_authoritative_view = lambda: (repaints.append(True), True)[1]
        w._v2_prefetch_business_permissions(("p1",))
        self.complete(projects=("p1",))
        repaints.clear()
        self.clock += elapsed
        w._v2_prefetch_business_permissions(force=True)
        generation = w._v2_permission_snapshot_guard.generation
        snapshot = SimpleNamespace(
            scope=SimpleNamespace(view_key="cost_code", project_id="p1", org_id="local", account_id=w.user),
            state="ready", content_hash="verified-grid", revision=4, event_sequence=25,
            presentation={"metadata": {"component_revisions": {"financial_ledger": 1}}})
        # This is the real installed-grid terminal hook. A load during renewal
        # cannot finish yet; only the actual permission callback may resume it.
        w._v2_cloud_snapshot = snapshot
        w._v2_ledger_authority_displayed(snapshot)
        self.assertEqual(saved["phase"], "committed")
        self.complete(projects=("p1",), generation=generation - 1)
        self.assertEqual(saved["phase"], "committed", "A stale response cannot finish the ledger")
        for flag, value in (
            ("_v2_cloud_showing_last_known", True),
            ("_v2_cloud_loading_scope", snapshot.scope),
            ("_v2_cloud_page_unavailable_reason", {"message_key": "unavailable"}),
            ("_v2_cloud_publication_error", "publication failed"),
            ("_v2_view_mode", ViewMode.PROJECT_INFO),
        ):
            previous = w.__dict__.get(flag)
            setattr(w, flag, value)
            self.complete(projects=("p1",), generation=generation)
            self.assertEqual(saved["phase"], "committed", flag)
            setattr(w, flag, previous)
            w._v2_prefetch_business_permissions(force=True)
            generation = w._v2_permission_snapshot_guard.generation
        snapshot.presentation["metadata"]["component_revisions"]["financial_ledger"] = 0
        self.complete(projects=("p1",), generation=generation)
        self.assertEqual(saved["phase"], "committed", "An older ledger revision cannot finish the receipt")
        snapshot.presentation["metadata"]["component_revisions"]["financial_ledger"] = 1
        w._v2_prefetch_business_permissions(force=True)
        generation = w._v2_permission_snapshot_guard.generation
        self.complete(projects=("p1",), generation=generation)
        self.assertEqual(saved["phase"], "saved")
        self.assertEqual(saved["displayed_content_hash"], "verified-grid")
        self.assertEqual(repaints, [], "Receipt completion must not rebuild the unchanged grid")

    def test_repeated_expired_renewals_preserve_active_editor_and_draft(self):
        grid = Grid()
        self.addCleanup(grid.close)
        grid.set_view_mode(ViewMode.FLOW)
        row = GridRow(
            row_id="flow-1", record_id=1, level=0, is_group=False,
            cells={"remark": "Saved remark"}, raw_cells={},
        )
        self.window._v2_dyn_grid = grid
        self.window._v2_repaint_current_authoritative_view = lambda: (grid.set_rows([row]), True)[1]
        self.login()
        model = grid.grid_model()
        column = next(i for i, col in enumerate(model.columns()) if col.key == "remark")
        index = model.index(0, column)
        grid.setCurrentIndex(index)
        grid.edit(index)
        editor = grid.findChild(QLineEdit)
        self.assertIsNotNone(editor)
        self.assertEqual(grid.state(), QAbstractItemView.State.EditingState)
        editor.setText("Uncommitted draft")
        resets = []
        model.modelReset.connect(lambda: resets.append(True))

        for _ in range(12):
            self.clock += 31
            self.window._v2_prefetch_business_permissions(force=True)
            self.assertFalse(self.window._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
            self.complete()
            self.assertEqual(grid.state(), QAbstractItemView.State.EditingState)
            self.assertEqual(editor.text(), "Uncommitted draft")
            self.assertEqual(grid.currentIndex(), index)
            self.assertTrue(grid.selectionModel().isSelected(index))
        self.assertEqual(resets, [])
        self.assertIs(model.rows()[0], row)
        self.assertEqual(row.cells["remark"], "Saved remark")

    def test_expired_revocation_with_unchanged_version_repaints_and_blocks(self):
        w = self.window
        repaints = []
        w._v2_repaint_current_authoritative_view = lambda: (repaints.append(True), True)[1]
        self.login()
        repaints.clear()
        self.clock += 31
        w._v2_prefetch_business_permissions(force=True)
        self.complete(allowed=False)
        self.assertEqual(repaints, [True])
        self.assertFalse(w._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
        w._v2_master_delete_selected()
        self.assertEqual(w.deleted, 0)

    def test_expired_changed_version_identity_or_scope_repaints(self):
        w = self.window
        repaints = []
        w._v2_repaint_current_authoritative_view = lambda: (repaints.append(True), True)[1]
        self.login()
        changes = (
            ("revision", "revision-2"), ("session_id", "replacement-session"),
            ("user", "replacement-user"), ("_v2_cloud_transport_epoch", 2),
            ("projects", ("new-project",)),
        )
        revision, projects = "revision-1", ()
        for field, value in changes:
            with self.subTest(change=field):
                self.clock += 31
                repaints.clear()
                if field == "revision":
                    revision = value
                elif field == "projects":
                    projects = value
                else:
                    setattr(w, field, value)
                w._v2_prefetch_business_permissions(projects, force=True)
                self.assertFalse(w._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
                self.complete(revision=revision, projects=projects)
                self.assertEqual(repaints, [True])

    def test_expired_timeout_late_allow_cannot_restore_or_skip_recovery_repaint(self):
        w = self.window
        repaints = []
        w._v2_repaint_current_authoritative_view = lambda: (repaints.append(True), True)[1]
        self.login()
        self.clock += 31
        w._v2_prefetch_business_permissions(force=True)
        generation = w._v2_permission_snapshot_guard.generation
        w._v2_permission_snapshot_timeout(generation)
        self.assertEqual(w._v2_permission_snapshot_state, "unavailable")
        repaints.clear()
        self.complete(generation=generation)
        self.assertEqual(repaints, [])
        self.assertFalse(w._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
        w._v2_prefetch_business_permissions(force=True)
        self.complete()
        self.assertEqual(repaints, [True])
        self.assertTrue(w._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)

    def test_restricted_project_rows_regain_flags_after_expiry_and_failure(self):
        w = self.window
        grid = Grid()
        self.addCleanup(grid.close)
        grid.set_view_mode(ViewMode.PROJECT_INFO)
        w._v2_dyn_grid = grid
        def repaint():
            row = GridRow(
                row_id="project-1", record_id=-1, level=0, is_group=False,
                cells={"project_info_project_type": "Residential"},
                raw_cells={"project_id": "project-1"},
                editable_override={"project_info_project_type"},
            )
            w._v2_apply_project_info_ui_permissions([row])
            grid.set_rows([row])
            return True
        w._v2_repaint_current_authoritative_view = repaint
        w._v2_prefetch_business_permissions(("project-1",))
        self.complete(projects=("project-1",))
        model = grid.grid_model()
        column = next(i for i, col in enumerate(model.columns()) if col.key == "project_info_project_type")
        self.assertTrue(model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)
        self.clock += 31
        w._v2_prefetch_business_permissions(force=True)
        with patch.object(authority_access, "record_error_diagnostic", return_value="synthetic-diagnostic"):
            repaint()
        self.assertFalse(model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)
        self.complete(projects=("project-1",))
        self.assertTrue(model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)
        w._v2_refresh_grid = repaint
        w._v2_prefetch_business_permissions(force=True)
        generation = w._v2_permission_snapshot_guard.generation
        with patch.object(authority_access, "record_error_diagnostic", return_value="synthetic-diagnostic"):
            w._v2_on_permission_snapshot_failed(generation, RuntimeError("synthetic offline"))
        self.assertFalse(model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)
        self.complete(projects=("project-1",), generation=generation)
        self.assertFalse(model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)
        w._v2_prefetch_business_permissions(force=True)
        self.complete(projects=("project-1",))
        self.assertTrue(model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)

    def test_failed_repaint_is_not_cached_as_current_presentation(self):
        w = self.window
        self.login()
        w._v2_prefetch_business_permissions(force=True)
        with patch.object(w, "_v2_repaint_permission_view_preserving_selection", side_effect=RuntimeError("synthetic repaint error")):
            with self.assertRaises(RuntimeError):
                self.complete(revision="revision-2")
        w._v2_prefetch_business_permissions(force=True)
        with patch.object(w, "_v2_repaint_permission_view_preserving_selection") as repaint:
            self.complete(revision="revision-2")
        repaint.assert_called_once()

    def test_inflight_response_after_identity_change_is_rejected_before_repaint(self):
        w = self.window
        self.login()
        original = w._v2_permission_snapshot
        for field, value in (("user", "replacement-user"), ("session_id", "replacement-session"), ("_v2_cloud_transport_epoch", 1)):
            with self.subTest(change=field):
                w.user, w.session_id, w._v2_cloud_transport_epoch = "synthetic-editor", "synthetic-session", 0
                w._v2_prefetch_business_permissions(force=True)
                generation = w._v2_permission_snapshot_guard.generation
                setattr(w, field, value)
                with patch.object(w, "_v2_repaint_permission_view_preserving_selection") as repaint:
                    w._v2_on_permission_snapshot_loaded(generation, original)
                self.assertEqual(w._v2_permission_snapshot_state, "unavailable")
                self.assertIsNone(w._v2_permission_snapshot)
                repaint.assert_not_called()

    def test_initial_delete_waits_without_modal_then_resumes_same_selection(self):
        self.window._v2_master_delete_selected()
        self.assertEqual(self.warnings, [])
        self.assertEqual(self.window.deleted, 0)
        self.complete()
        for delay, callback in tuple(self.timers):
            if delay == 0:
                callback()
        self.assertEqual(self.window.deleted, 1)

    def test_pending_delete_does_not_follow_changed_selection(self):
        self.window._v2_master_delete_selected()
        self.assertEqual(self.warnings, [])
        self.window._v2_edit_selection_changed()
        self.complete()
        for delay, callback in tuple(self.timers):
            if delay == 0:
                callback()
        self.assertEqual(self.window.deleted, 0)

    def test_repeated_refresh_does_not_cancel_inflight_request(self):
        self.login()
        w = self.window
        w._v2_prefetch_business_permissions(force=True)
        first = w._v2_permission_snapshot_worker
        w._v2_prefetch_business_permissions(force=True)
        self.assertIs(w._v2_permission_snapshot_worker, first)
        self.assertFalse(first.cancelled)

    def test_ready_snapshot_refreshes_before_lease_expiry(self):
        self.login()
        self.timers = [item for item in self.timers if 10000 < item[0] < 30000]
        self.assertTrue(self.timers, "No background renewal scheduled before the 30s lease")
        self.clock += self.timers[0][0] / 1000
        self.timers[0][1]()
        self.assertEqual(self.window._v2_permission_snapshot_state, "loading")
        self.window._v2_master_delete_selected()
        self.assertEqual(self.window.deleted, 1)

    def test_expired_snapshot_is_not_trusted_during_slow_refresh(self):
        self.login()
        self.window._v2_prefetch_business_permissions(force=True)
        self.clock += 31
        self.assertFalse(self.window._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)

    def test_slow_initial_request_reaches_unavailable_and_ignores_late_allow(self):
        w = self.window
        w._v2_prefetch_business_permissions()
        generation = w._v2_permission_snapshot_guard.generation
        deadlines = [callback for delay, callback in self.timers if delay <= 10000]
        self.assertTrue(deadlines, "No bounded timeout for pending permission request")
        self.clock += 11
        deadlines[0]()
        self.assertEqual(w._v2_permission_snapshot_state, "unavailable")
        self.assertFalse(w._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
        self.assertFalse(w._v2_permission_snapshot_guard.is_current(generation))
        self.complete(generation=generation)
        self.assertEqual(w._v2_permission_snapshot_state, "unavailable")
        self.assertIsNone(w._v2_permission_snapshot)

    def test_failed_permission_read_recovers_without_replaying_import(self):
        w = self.window
        w._v2_import_contract_ledger()
        w._v2_set_permission_snapshot_unavailable("synthetic network timeout")
        retries = [callback for delay, callback in self.timers if delay == 15000]
        self.assertTrue(retries, "Failed permission reads need a bound recovery read")
        retries[-1]()
        self.assertEqual(w._v2_permission_snapshot_state, "loading")
        self.complete()
        self.assertEqual(w._v2_permission_snapshot_state, "ready")
        self.assertEqual(w.uploads, [])
        self.assertEqual(w.deleted, 0)

    def test_failed_permission_retry_retires_after_session_change(self):
        w = self.window
        w._v2_prefetch_business_permissions()
        w._v2_set_permission_snapshot_unavailable("synthetic timeout")
        retries = [callback for delay, callback in self.timers if delay == 15000]
        self.assertTrue(retries)
        worker = w._v2_permission_snapshot_worker
        w.session_id = "different-session"
        retries[-1]()
        self.assertIs(w._v2_permission_snapshot_worker, worker)
        self.assertEqual(w._v2_permission_snapshot_state, "unavailable")

    def test_failed_permission_retry_retires_after_window_destruction(self):
        from PyQt6 import sip

        w = Window()
        w._v2_prefetch_business_permissions()
        w._v2_set_permission_snapshot_unavailable("synthetic timeout")
        retries = [callback for delay, callback in self.timers if delay == 15000]
        self.assertTrue(retries)
        worker = w._v2_permission_snapshot_worker
        sip.delete(w)
        self.assertTrue(sip.isdeleted(w))
        with patch.object(w, "_v2_prefetch_business_permissions") as prefetch:
            retries[-1]()
            prefetch.assert_not_called()
        self.assertIs(w._v2_permission_snapshot_worker, worker)

    def test_existing_scope_stays_usable_while_new_scope_is_verified(self):
        self.login()
        w = self.window
        w._v2_prefetch_business_permissions(("new-project",))
        self.assertTrue(w._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
        self.assertFalse(w._v2_permission_decision(ACTION_EDIT_BUSINESS, scope={"project_id": "new-project"}).allowed)

    def test_revocation_replaces_allow_and_blocks_delete(self):
        self.login()
        self.window._v2_prefetch_business_permissions(force=True)
        self.complete(allowed=False, revision="revoked-2")
        self.window._v2_master_delete_selected()
        self.assertEqual(self.window.deleted, 0)
        self.assertEqual(self.warnings[-1][1], t("permission.denied"))

    def test_new_scope_does_not_borrow_global_allow(self):
        self.login()
        decision = self.window._v2_permission_decision(ACTION_EDIT_BUSINESS, scope={"project_id": "unverified-project"})
        self.assertFalse(decision.allowed)

    def test_identity_and_transport_changes_reject_old_snapshot(self):
        self.login()
        self.window.session_id = "replacement-session"
        self.assertFalse(self.window._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)
        self.window._v2_clear_permission_snapshot()
        self.login()
        self.window._v2_cloud_transport_epoch = 7
        self.assertFalse(self.window._v2_permission_decision(ACTION_EDIT_BUSINESS).allowed)

    def test_network_failure_is_terminal_and_auth_expiry_clears_snapshot(self):
        self.login()
        w = self.window
        w._v2_prefetch_business_permissions(force=True)
        w._v2_on_permission_snapshot_failed(w._v2_permission_snapshot_guard.generation, RuntimeError("offline"))
        self.assertEqual(w._v2_permission_snapshot_state, "unavailable")
        self.assertFalse(w._v2_guard_edit("delete"))
        w._v2_prefetch_business_permissions(force=True)
        w._v2_on_permission_snapshot_failed(w._v2_permission_snapshot_guard.generation, PermissionError("expired"))
        self.assertIsNone(w._v2_permission_snapshot)
        self.assertFalse(w._v2_guard_edit("delete"))

    def test_contract_import_after_failed_verification_is_not_reported_as_denied(self):
        for error in (RuntimeError("offline"), TimeoutError("permission request timed out")):
            with self.subTest(error=type(error).__name__):
                w = self.window
                w._v2_prefetch_business_permissions(force=True)
                w._v2_on_permission_snapshot_failed(w._v2_permission_snapshot_guard.generation, error)
                self.assertEqual(w._v2_permission_snapshot_state, "unavailable")
                w._v2_import_contract_ledger()
                self.assertEqual(self.warnings[-1][1], t("permission.check_failed.message"))
                self.assertEqual(w.uploads, [])

    def test_contract_import_queued_verification_failure_does_not_upload(self):
        w = self.window
        w._v2_import_contract_ledger()
        self.assertEqual(self.warnings, [])
        self.assertEqual(w.uploads, [])
        w._v2_on_permission_snapshot_failed(
            w._v2_permission_snapshot_guard.generation, TimeoutError("offline"),
        )
        self.assertEqual(self.warnings[-1][1], t("permission.check_failed.message"))
        self.assertEqual(w.uploads, [])

    def test_contract_import_explicit_deny_keeps_denial_and_never_uploads(self):
        self.window._v2_prefetch_business_permissions()
        self.complete(allowed=False)
        with patch.object(authority_access, "_ui_permission_detail", return_value="explicit server denial") as detail:
            self.window._v2_import_contract_ledger()
        detail.assert_called_once_with("server decision", context="authority_access._v2_guard_import")
        self.assertEqual(self.warnings[-1][1], "explicit server denial")
        self.assertEqual(self.window.uploads, [])

    def test_contract_import_verified_allow_still_uploads_once(self):
        self.login()
        self.window._v2_import_contract_ledger()
        self.assertEqual(self.warnings, [])
        self.assertEqual(len(self.window.uploads), 1)
        self.assertEqual(self.window.uploads[0]["import_type"], "contract_ledger")

    def test_old_client_version_still_blocks_an_allowed_session(self):
        self.login()
        self.window._costflow_readonly_reason = "upgrade required"
        self.window._v2_master_delete_selected()
        self.assertEqual(self.window.deleted, 0)
        self.assertEqual(self.warnings[-1][1], t("permission.version_readonly"))

    def test_native_qt_timeout_reaches_terminal_state(self):
        from PyQt6.QtCore import QCoreApplication

        self.window._V2_PERMISSION_SNAPSHOT_TIMEOUT_SECONDS = 0.001
        with patch.object(QTimer, "singleShot", _qt_single_shot):
            self.assertTrue(self.window._v2_prefetch_business_permissions())
            QTest.qWait(30)
            # Under parallel load qWait may return after its deadline before
            # dispatching an already due timer. Deliver that event turn without
            # extending either the controller timeout or the original wait.
            QCoreApplication.processEvents()
        self.assertEqual(self.window._v2_permission_snapshot_state, "unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
