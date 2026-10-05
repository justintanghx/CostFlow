import json
import threading
from copy import deepcopy
from dataclasses import asdict

import pytest
from openpyxl import Workbook
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox, QWidget

from costflow.app.controllers.financial_ledger import FinancialLedgerMixin
from costflow.services.business_api_client import BusinessApiUnavailable
from costflow.services.financial_ledger import RULE_VERSION, PaymentLine, group_flow_leaves
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.services.i18n import set_language
from costflow.views.financial_ledger_dialog import LedgerAnalysisDialog, LedgerMappingDialog
from costflow.views.grid_columns import ViewMode
from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog


def test_currency_confirmation_is_explicit_persisted_and_required_before_accounting(qtbot):
    draft = _draft()
    draft.pop("currency_confirmed")
    dialog = LedgerAnalysisDialog(draft)
    qtbot.addWidget(dialog)
    requests, saved = [], []
    dialog.accountingRequested.connect(requests.append)
    dialog.draftChanged.connect(saved.append)
    assert not dialog.next_button.isEnabled()
    dialog.next_button.click()
    assert not requests
    dialog.currency_confirm.setChecked(True)
    assert saved[-1]["currency"] == "USD" and saved[-1]["currency_confirmed"] is True
    dialog.next_button.click()
    assert requests[-1]["currency_confirmed"] is True
    dialog.currency_confirm.setChecked(False)
    assert not dialog.next_button.isEnabled() and saved[-1]["currency_confirmed"] is False


@pytest.mark.parametrize("change", ["old_revision", "missing_metadata", "old_event", "wrong_project", "wrong_org", "wrong_user", "no_content", "loading", "permission_refresh", "disconnected", "valid"])
def test_ledger_completion_requires_matching_installed_authority(qtbot, tmp_path, change):
    from types import SimpleNamespace

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user", "p1"
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_financial_ledger_store(self):
            return self.store

    window = Window()
    qtbot.addWidget(window)
    draft = {**_draft(), "phase": "committed", "published_revision": 12, "published_event_sequence": 30}
    window.store.save(org_id="local", user_id="user", project_id="p1", draft=draft)
    snapshot = SimpleNamespace(scope=SimpleNamespace(view_key="cost_code", project_id="p1", org_id="local", account_id="user"),
        state="ready", content_hash="verified-content", revision=50, event_sequence=30,
        presentation={"metadata": {"component_revisions": {"financial_ledger": 12}}})
    if change == "old_revision":
        snapshot.presentation["metadata"]["component_revisions"]["financial_ledger"] = 11
    elif change == "missing_metadata":
        snapshot.presentation = {}
    elif change == "old_event":
        snapshot.event_sequence = 29
    elif change in {"wrong_project", "wrong_org", "wrong_user"}:
        setattr(snapshot.scope, {"wrong_project": "project_id", "wrong_org": "org_id", "wrong_user": "account_id"}[change], "another")
    elif change == "no_content":
        snapshot.content_hash = ""
    elif change == "loading":
        snapshot.state = "loading"
    elif change in {"permission_refresh", "disconnected"}:
        window._v2_permission_snapshot_state = "loading" if change == "permission_refresh" else "unavailable"
    window._v2_ledger_authority_displayed(snapshot)
    saved = window.store.load(org_id="local", user_id="user", project_id="p1")
    assert saved["phase"] == ("saved" if change == "valid" else "committed")
    assert ("displayed_content_hash" in saved) == (change == "valid")


def test_rejected_candidate_command_requires_fresh_read_before_reactivation(qtbot, tmp_path, monkeypatch):
    from costflow.services.business_api_client import BusinessApiError

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(True))

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user", "p1"
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_financial_ledger_store(self):
            return self.store

    window = Window()
    qtbot.addWidget(window)
    draft = {**_draft(), "candidate_revision": "old", "accounting_command": {"old": True},
             "accounting_mutation_id": "old-command"}
    window.store.save(org_id="local", user_id="user", project_id="p1", draft=draft)
    # The registered parent owns the child; do not schedule both for teardown.
    dialog = window._v2_financial_ledger_dialog = LedgerAnalysisDialog(draft, window)
    assert dialog.next_button.isEnabled()
    window._v2_ledger_failed(window._v2_financial_ledger_identity(),
        BusinessApiError("Candidates changed", code="ledger_candidates_changed"))
    assert warnings and not dialog.next_button.isEnabled()
    saved = window.store.load(org_id="local", user_id="user", project_id="p1")
    assert not saved["complete"] and "accounting_command" not in saved
    assert saved["lines"] == json.loads(json.dumps(draft["lines"]))


def test_uncertain_command_reopen_revalidates_candidates_without_changing_retry(qtbot, tmp_path, monkeypatch):
    calls = []
    command = {"idempotency_key": "exact-retry", "payload": {"candidate_revision": "old"}}

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user", "p1"
            self._v2_view_mode = ViewMode.COST_CODE
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_financial_ledger_store(self):
            return self.store

        def _v2_financial_ledger_client(self):
            return object()

        def _v2_retain_cloud_worker(self, _worker):
            pass

        def _v2_read_ledger_candidates(self, client, identity, draft, cancelled):
            calls.append(deepcopy(draft["accounting_command"]))
            return {**draft, "candidate_revision": "fresh", "complete": True}

    window = Window()
    qtbot.addWidget(window)
    draft = {**_draft(), "candidate_revision": "old", "accounting_command": command}
    window.store.save(org_id="local", user_id="user", project_id="p1", draft=draft)
    window._v2_reopen_financial_ledger()
    qtbot.waitUntil(lambda: hasattr(window, "_v2_financial_ledger_dialog"), timeout=5000)
    assert calls == [command]
    saved = window.store.load(org_id="local", user_id="user", project_id="p1")
    assert saved["candidate_revision"] == "fresh" and saved["accounting_command"] == command
    window._v2_financial_ledger_dialog.close()


@pytest.mark.parametrize("change", ["cancel", "project", "session", "permissions", "source"])
def test_candidate_worker_never_activates_cancelled_or_obsolete_response(qtbot, tmp_path, monkeypatch, change):
    entered, release = threading.Event(), threading.Event()
    delivered, warnings = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(True))

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user", "p1"
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_retain_cloud_worker(self, _worker):
            pass

    window = Window()
    qtbot.addWidget(window)
    original = _draft()
    window.store.save(org_id="local", user_id="user", project_id="p1", draft=original)

    def read(_cancelled):
        entered.set()
        assert release.wait(5)
        return {"complete": True}

    window._v2_run_ledger_worker(window._v2_financial_ledger_identity(), read, lambda *args: delivered.append(args))
    try:
        qtbot.waitUntil(entered.is_set, timeout=5000)
        if change == "cancel":
            window._v2_financial_ledger_worker.cancel()
        elif change == "project":
            window._v2_cloud_project_id = "p2"
        elif change == "session":
            window._v2_cloud_transport_epoch = 1
        elif change == "permissions":
            window._v2_permission_snapshot_binding = {"permission_revision": (("p1", "revoked"),)}
        else:
            window._v2_invalidate_financial_ledger_candidates()
    finally:
        release.set()
    qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
    assert not delivered
    assert bool(warnings) is (change == "source")
    assert window.store.load(org_id="local", user_id="user", project_id="p1") == json.loads(json.dumps(original))


def test_candidate_failure_is_visible_and_does_not_replace_private_draft(qtbot, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(True))

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user", "p1"
            self._v2_view_mode = ViewMode.COST_CODE
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_financial_ledger_store(self):
            return self.store

        def _v2_financial_ledger_client(self):
            return self

        def read_financial_ledger_candidates(self, _request):
            raise BusinessApiUnavailable("Candidate service unavailable")

        def _v2_retain_cloud_worker(self, _worker):
            pass

    window = Window()
    qtbot.addWidget(window)
    draft = _draft()
    window.store.save(org_id="local", user_id="user", project_id="p1", draft=draft)
    window._v2_reopen_financial_ledger()
    qtbot.waitUntil(lambda: bool(warnings), timeout=5000)
    assert not hasattr(window, "_v2_financial_ledger_dialog")
    assert window.store.load(org_id="local", user_id="user", project_id="p1") == json.loads(json.dumps(draft))


def test_real_scope_notification_invalidates_open_candidate_dialog(main_window, monkeypatch):
    from types import SimpleNamespace

    from costflow.services.cloud_runtime import CloudScope

    scope = CloudScope("user", "local", "p1", "cost_code")
    main_window._v2_view_mode = ViewMode.COST_CODE
    main_window._v2_cloud_change_generation = 4
    main_window._v2_cloud_change_scope = scope
    main_window._v2_cloud_authority_state = None
    monkeypatch.setattr(main_window, "_v2_cloud_scope_for_mode", lambda _mode: scope)
    dialog = LedgerAnalysisDialog({**_draft(), "candidate_revision": "verified-generation"}, main_window)
    main_window._v2_financial_ledger_dialog = dialog
    assert dialog.next_button.isEnabled()
    event = SimpleNamespace(scope=scope, event_type="snapshot_reloaded", project_delta_applied=False)
    main_window._v2_on_cloud_scope_changed(3, scope, event)
    assert dialog.draft["complete"]
    main_window._v2_on_cloud_scope_changed(4, scope, event)
    assert dialog.draft["complete"] is False and not dialog.next_button.isEnabled()
    main_window._v2_reset_financial_ledger()


@pytest.mark.parametrize("refresh", ["reconnect", "scope_expansion"])
@pytest.mark.parametrize("action", ["edit", "delete"])
@pytest.mark.parametrize("retiring_worker", [False, True])
@pytest.mark.parametrize("outcome", ["same_permissions", "permission_changed", "revoked", "session_changed",
                                    "account_changed", "org_changed", "projects_changed", "project_changed", "closing", "unavailable"])
def test_flow_return_survives_revalidation_only_with_matching_fresh_permission_receipt(
    qtbot, qapp, monkeypatch, request, refresh, action, outcome, retiring_worker,
):
    import time
    from types import SimpleNamespace

    from PyQt6 import sip
    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    from PyQt6.QtWidgets import QTableView

    from tests.test_financial_ledger_payment_dialog import _dispose_permission_window
    from tests.test_qt_authority_lifecycle import (
        _bind_permission_snapshot,
        _permission_snapshot,
        _PermissionHarness,
    )

    class Window(_PermissionHarness, FinancialLedgerMixin, QWidget):
        def __init__(self):
            QWidget.__init__(self)
            _PermissionHarness.__init__(self)
            self._costflow_db = object()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user-7", "project-7"
            self._v2_cloud_authorized_project_ids = {"project-7", "peer"}
            self._v2_view_mode = ViewMode.COST_CODE
            self.permission_workers, self.navigations, self.reopens, self.saved = [], [], [], []
            self.rows = {"leaf": {"split_amount": "80.00"}}
            self._v2_dyn_grid = QTableView(self)
            model = QStandardItemModel(self)
            model.appendRow(QStandardItem("80.00"))
            self._v2_dyn_grid.setModel(model)
            self._v2_dyn_grid.setCurrentIndex(model.index(0, 0))
            self._v2_cloud_row_metadata = {"leaf": {"field_mutations": {
                "split_amount": {"entity_type": "split_row", "entity_id": "leaf"}}}}
            self._v2_cloud_snapshot = self.snapshot("flow", 25)
            self._v2_undo_stack = SimpleNamespace(identity="current", _scope=lambda: "current",
                locator=SimpleNamespace(locate=self.locate))

        @staticmethod
        def snapshot(view, sequence):
            return SimpleNamespace(state="ready", event_sequence=sequence, scope=SimpleNamespace(
                view_key=view, project_id="project-7", org_id="local", account_id="user-7"))

        def locate(self, _location, *, on_located):
            self._v2_view_mode = ViewMode.FLOW
            on_located()

        def _v2_cloud_row_payload(self, leaf):
            return self.rows.get(leaf, {})

        def _v2_delete_split_row(self, leaf):
            assert leaf == "leaf"  # The ordinary delete terminal is supplied after revalidation.

        def _v2_retain_cloud_worker(self, worker):
            self.permission_workers.append(worker)

        def _v2_resume_pending_edit_authorization(self):
            pass

        def _v2_repaint_current_authoritative_view(self):
            self._v2_ledger_authority_displayed(self._v2_cloud_snapshot)
            return True

        def _nav_apply_scoped(self, scope, view):
            assert scope.scope_type == "project_id"
            self.navigations.append((scope.scope_key, view))
            self._v2_view_mode = ViewMode.COST_CODE
            self._v2_cloud_snapshot = self.snapshot("cost_code", 31)
            self._v2_ledger_authority_displayed(self._v2_cloud_snapshot)

        def _v2_reopen_financial_ledger(self):
            identity = self._v2_financial_ledger_project()
            assert identity is not None
            self.reopens.append(identity)
            fresh = {**_draft(), "project_id": "project-7", "candidate_rows": [
                {"row_id": "leaf", "recognized_project_id": "project-7", "split_amount": "90.00"}]
                if action == "edit" else []}
            self._v2_run_ledger_worker(identity, lambda _cancelled: fresh, self._v2_ledger_local_loaded)

        def _v2_save_ledger_draft(self, identity, draft):
            assert identity == self._v2_financial_ledger_identity()
            self.saved.append(deepcopy(draft))
            return True

        def _v2_financial_ledger_store(self):
            return SimpleNamespace(load=lambda **_kwargs: {})

    window = Window()
    permission = _permission_snapshot()
    from costflow.services.permission_contract import ACTION_EDIT_BUSINESS
    permission.decisions[("project-7", ACTION_EDIT_BUSINESS)] = permission.decisions[("project-7", "edit_business")]
    _bind_permission_snapshot(window, permission, expires_at=time.monotonic() + 30)
    draft = {**_draft(), "project_id": "project-7", "candidate_rows": [
        {"row_id": "leaf", "recognized_project_id": "project-7", "split_amount": "80.00"}]}
    old = LedgerAnalysisDialog(draft, window)
    window._v2_financial_ledger_dialog = old
    old.flowActionRequested.connect(lambda leaf, value: window._v2_ledger_flow_action(window._v2_financial_ledger_identity(), leaf, value))
    old.right.selectRow(0)
    getattr(old, "edit_flow" if action == "edit" else "delete_flow").click()
    returning = window.__dict__.get("_v2_ledger_flow_return")
    assert returning and returning["event_sequence"] == 25 and not old.isVisible()
    retiring_entered, retiring_release = threading.Event(), threading.Event()
    previous_worker = None
    if retiring_worker:
        def obsolete(_cancelled):
            retiring_entered.set()
            assert retiring_release.wait(5)
            return {"obsolete": True}
        window._v2_run_ledger_worker(window._v2_financial_ledger_identity(), obsolete,
            lambda *_args: pytest.fail("Cancelled candidate installed obsolete data"))
        previous_worker = window._v2_financial_ledger_worker
        qtbot.waitUntil(retiring_entered.is_set, timeout=5000)
    old.destroyed.connect(lambda: window.navigations.append(("old-dialog-destroyed", "")))
    if action == "edit":
        window.rows["leaf"]["split_amount"] = "90.00"
    else:
        window.rows.clear()
    window._v2_cloud_snapshot = window.snapshot("flow", 31)
    if refresh == "reconnect":
        # Exact permission boundary used by _v2_on_cloud_transport_disconnected.
        window._v2_cloud_transport_epoch += 1
        window._v2_clear_permission_snapshot()
    else:
        permission.project_uids = ("peer", "project-7")
        permission.snapshot_versions = {**permission.snapshot_versions, "peer": "permission_self:peer:1"}
    if outcome in {"permission_changed", "revoked"}:
        permission.snapshot_versions = {**permission.snapshot_versions, "project-7": "permission_self:project-7:2"}
        if outcome == "revoked":
            permission.decisions[("project-7", "edit_business")].allowed = False
    elif outcome == "session_changed":
        window._costflow_cloud.session_id = lambda: "different-session"
    elif outcome == "account_changed":
        window._v2_cloud_account_id = "other-user"
    elif outcome == "org_changed":
        window._v2_cloud_org_id = "other-org"
    elif outcome == "projects_changed":
        window._v2_cloud_authorized_project_ids = {"project-7"}
    elif outcome == "project_changed":
        window._v2_cloud_project_id = "peer"
    elif outcome == "closing":
        window._v2_close_requested = True
    entered, release = threading.Event(), threading.Event()

    def load(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        if outcome == "unavailable":
            raise RuntimeError("fixture permission unavailable")
        return permission

    monkeypatch.setattr("costflow.services.business_api_read_models.load_business_permission_snapshot_for_desktop", load)
    try:
        assert window._v2_prefetch_business_permissions(("project-7", "peer") if refresh == "scope_expansion" else ("project-7",), force=True)
        qtbot.waitUntil(entered.is_set, timeout=5000)
        assert window.__dict__.get("_v2_financial_ledger_dialog") is None
        assert not window._v2_permission_decision("edit_business", scope={"project_id": "project-7"}).allowed
        window._v2_ledger_authority_displayed(window._v2_cloud_snapshot)
        assert not window.reopens and not any(v == "cost_code" for _, v in window.navigations)
        if outcome in {"same_permissions", "permission_changed", "revoked", "unavailable"}:
            assert window.__dict__.get("_v2_ledger_flow_return") is returning
        else:
            assert "_v2_ledger_flow_return" not in window.__dict__
        release.set()
        qtbot.waitUntil(lambda: window._v2_permission_snapshot_state != "loading", timeout=5000)
        if outcome == "same_permissions":
            if retiring_worker:
                assert previous_worker.isRunning() and previous_worker.cancelled.is_set()
                assert window._v2_ledger_flow_return["phase"] == "returning" and not window.reopens
            retiring_release.set()
            qtbot.waitUntil(lambda: bool(window.saved) and window._v2_financial_ledger_worker is None, timeout=5000)
            assert len(window.reopens) == 1
            assert [(p, v) for p, v in window.navigations if v] == [("project-7", "cost_code")]
            dialog = window._v2_financial_ledger_dialog
            assert dialog is not old and dialog.isVisible()
            assert dialog.draft["candidate_rows"] == ([
                {"row_id": "leaf", "recognized_project_id": "project-7", "split_amount": "90.00"}]
                if action == "edit" else [])
        else:
            assert not window.reopens and not window.saved
            retiring_release.set()
            if retiring_worker:
                qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
        assert "_v2_ledger_flow_return" not in window.__dict__
    finally:
        workers = tuple(window.permission_workers)
        proof = _dispose_permission_window(window, qapp, release, retiring_release)
        assert proof["worker_count"] == len(workers) and all(sip.isdeleted(worker) for worker in workers)
        assert sip.isdeleted(old)
        request.node.user_properties.append(("ledger_flow_return_cleanup", json.dumps(proof, sort_keys=True)))


@pytest.mark.parametrize("gate", ["expired_lease", "loading", "unavailable", "old_event", "wrong_project",
                                 "wrong_org", "wrong_user", "unchanged", "loading_snapshot"])
def test_flow_return_never_uses_stale_permissions_or_unverified_business_terminal(gate):
    import time
    from types import SimpleNamespace

    from tests.test_qt_authority_lifecycle import (
        _bind_permission_snapshot,
        _permission_snapshot,
        _PermissionHarness,
    )

    class Window(_PermissionHarness, FinancialLedgerMixin):
        def __init__(self):
            _PermissionHarness.__init__(self)
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user-7", "project-7"
            self._v2_cloud_authorized_project_ids = {"project-7"}
            self._v2_view_mode = ViewMode.FLOW
        def _v2_cloud_row_payload(self, _leaf):
            return {"split_amount": "80.00" if gate == "unchanged" else "90.00"}

    window = Window()
    permission = _permission_snapshot()
    _bind_permission_snapshot(window, permission, expires_at=time.monotonic() + (-1 if gate == "expired_lease" else 30))
    window._v2_ledger_flow_return = {"org": "local", "user": "user-7", "origin_project": "project-7",
        "project": "project-7", "leaf": "leaf", "phase": "editing", "action": "edit", "amount": "80.00",
        "event_sequence": 25, "session_id": "session-7", "authorized_projects": ("project-7",),
        "permission_revision": window._v2_financial_ledger_identity()[5]}
    returning = deepcopy(window._v2_ledger_flow_return)
    requests = []
    window._v2_prefetch_business_permissions = lambda projects, **kwargs: requests.append((projects, kwargs)) or True
    window._nav_apply_scoped = lambda *_args: pytest.fail("Stale readback navigated back to ledger")
    scope = SimpleNamespace(view_key="flow", project_id="project-7", org_id="local", account_id="user-7")
    if gate in {"loading", "unavailable"}:
        window._v2_permission_snapshot_state = gate
    elif gate in {"wrong_project", "wrong_org", "wrong_user"}:
        setattr(scope, {"wrong_project": "project_id", "wrong_org": "org_id", "wrong_user": "account_id"}[gate], "other")
    snapshot = SimpleNamespace(scope=scope, state="loading" if gate == "loading_snapshot" else "ready",
        event_sequence=25 if gate == "old_event" else 31)
    window._v2_ledger_authority_displayed(snapshot)
    assert window._v2_ledger_flow_return == returning
    assert requests == ([(('project-7', 'project-7'), {"force": True})] if gate == "expired_lease" else [])


@pytest.mark.parametrize("boundary", ["valid", "closed", "page_changed", "permission_loading", "lease_expired",
                                    "revoked", "identity_changed", "session_changed", "permission_scope_missing",
                                    "wrong_permission_scope", "cancelled", "readback_failed", "readback_empty"])
def test_native_finished_candidate_cannot_restore_old_dialog_across_authority_boundary(
    qtbot, qapp, monkeypatch, request, boundary,
):
    import time

    from PyQt6 import sip

    from tests.test_financial_ledger_payment_dialog import _dispose_permission_window
    from tests.test_qt_authority_lifecycle import (
        _bind_permission_snapshot,
        _permission_snapshot,
        _PermissionHarness,
    )

    class Store:
        def __init__(self):
            self.retained = {**_draft(), "project_id": "project-7", "candidate_revision": "old-private-candidate"}
            self.writes = []
        def load(self, **_kwargs):
            return deepcopy(self.retained)
        def save(self, *, draft, **_kwargs):
            self.writes.append(deepcopy(draft))
            self.retained = deepcopy(draft)

    class Window(_PermissionHarness, FinancialLedgerMixin, QWidget):
        def __init__(self):
            QWidget.__init__(self)
            _PermissionHarness.__init__(self)
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user-7", "project-7"
            self._v2_cloud_authorized_project_ids = {"project-7"}
            self._v2_view_mode = ViewMode.COST_CODE
            self.store, self.permission_workers = Store(), []
            self.prefetches = []
        def _v2_financial_ledger_store(self):
            return self.store
        def _v2_retain_cloud_worker(self, worker):
            self.permission_workers.append(worker)
        def _v2_prefetch_business_permissions(self, projects, **kwargs):
            self.prefetches.append((projects, kwargs))
            return True

    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: messages.append("warning"))
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: messages.append("information"))
    window = Window()
    permission = _permission_snapshot()
    if boundary in {"permission_scope_missing", "wrong_permission_scope"}:
        permission.project_uids = () if boundary == "permission_scope_missing" else ("peer",)
        permission.snapshot_versions = {"": "permission_self:global:1",
            **({"peer": "permission_self:peer:1"} if boundary == "wrong_permission_scope" else {})}
    _bind_permission_snapshot(window, permission, expires_at=time.monotonic() + 30)
    current_request = window._v2_permission_request_identity("user-7", permission.project_uids)
    window._v2_permission_snapshot_request = current_request
    window._v2_permission_snapshot_binding["request_identity"] = current_request
    old = LedgerAnalysisDialog(window.store.load(), window)
    window._v2_financial_ledger_dialog = old
    old.show()
    before = deepcopy(window.store.retained)
    window._v2_reset_financial_ledger()
    assert window.__dict__.get("_v2_financial_ledger_dialog") is None and not old.isVisible()
    entered, release = threading.Event(), threading.Event()
    fresh = {**_draft(), "project_id": "project-7", "candidate_revision": "new-verified-candidate"}

    def read(_cancelled):
        entered.set()
        assert release.wait(5)
        if boundary == "readback_failed":
            raise BusinessApiUnavailable("Controlled fresh candidate read failed")
        return None if boundary == "readback_empty" else fresh

    processed = []
    try:
        window._v2_run_ledger_worker(window._v2_financial_ledger_identity(), read, window._v2_ledger_local_loaded)
        worker = window._v2_financial_ledger_worker
        worker.finished.connect(lambda: processed.append(True))
        qtbot.waitUntil(entered.is_set, timeout=5000)
        release.set()
        assert worker.wait(5000) and not worker.isRunning()
        # Native completion precedes the queued GUI callback. Change the live
        # boundary in that exact interval; cancellation of running workers alone
        # cannot catch this already-finished result.
        if boundary == "closed":
            window._v2_close_requested = True
        elif boundary == "page_changed":
            window._v2_view_mode = ViewMode.PROJECT_INFO
        elif boundary == "permission_loading":
            window._v2_permission_snapshot_state = "loading"
            window._v2_permission_snapshot = None
        elif boundary == "lease_expired":
            window._v2_permission_snapshot_binding["expires_at"] = time.monotonic() - 1
        elif boundary == "revoked":
            permission.decisions[("project-7", "edit_business")].allowed = False
            permission.snapshot_versions = {"": "permission_self:global:1", "project-7": "permission_self:project-7:2"}
            window._v2_permission_snapshot_binding["permission_revision"] = tuple(sorted(permission.snapshot_versions.items()))
        elif boundary == "identity_changed":
            window._v2_cloud_account_id = "other-user"
        elif boundary == "session_changed":
            window._costflow_cloud.session_id = lambda: "different-session"
        elif boundary == "cancelled":
            worker.cancel()
        qtbot.waitUntil(lambda: bool(processed), timeout=5000)
        assert window._v2_financial_ledger_worker is None
        assert window.prefetches == ([(('project-7',), {"force": True})]
                                   if boundary in {"lease_expired", "session_changed", "permission_scope_missing", "wrong_permission_scope"} else [])
        if boundary == "valid":
            dialog = window._v2_financial_ledger_dialog
            assert dialog is not old and dialog.isVisible() and dialog.draft["candidate_revision"] == "new-verified-candidate"
            assert window.store.writes == [fresh]
        else:
            assert window.__dict__.get("_v2_financial_ledger_dialog") is None
            assert window.store.retained == before and not window.store.writes
            if boundary in {"readback_failed", "readback_empty", "permission_loading", "lease_expired", "session_changed",
                            "permission_scope_missing", "wrong_permission_scope"}:
                assert messages  # Active-page failures stay visible; no cached-authority fallback.
    finally:
        proof = _dispose_permission_window(window, qapp, release)
        assert proof["worker_count"] == 1 and sip.isdeleted(old)
        request.node.user_properties.append(("late_candidate_cleanup", json.dumps(proof, sort_keys=True)))


@pytest.mark.parametrize("view", [ViewMode.FLOW, ViewMode.COST_CODE, ViewMode.PROJECT_INFO, ViewMode.COST_SUMMARY])
def test_flow_return_location_cannot_survive_switch_to_another_page(view):
    from tests.test_qt_authority_lifecycle import _PermissionHarness

    class Window(_PermissionHarness, FinancialLedgerMixin):
        pass

    window = Window()
    window._v2_cloud_org_id, window._v2_cloud_account_id, window._v2_cloud_project_id = "local", "user-7", "project-7"
    window._v2_cloud_authorized_project_ids = {"project-7"}
    window._v2_view_mode = view
    returning = {"org": "local", "user": "user-7", "origin_project": "project-7", "project": "project-7",
                 "authorized_projects": ("project-7",), "session_id": "session-7"}
    assert window._v2_ledger_flow_return_identity_matches(returning) is (view in {ViewMode.FLOW, ViewMode.COST_CODE})


@pytest.mark.parametrize("action", ["edit", "delete"])
@pytest.mark.parametrize("boundary", ["allowed", "origin_readonly", "target_denied", "origin_revoked", "global_changed",
    "load_failed", "missing_target", "wrong_actor", "session_changed", "epoch_changed", "account_changed",
    "projects_changed", "project_changed", "org_changed", "page_changed", "closed", "snapshot_changed", "selection_changed",
    "session_readonly", "lease_expired_after_guard", "target_scope_lost_after_guard", "session_changed_before_entry",
    "origin_lease_expired_before_entry", "origin_scope_missing_before_entry"])
def test_cross_project_flow_action_waits_for_both_live_permissions_before_freezing_receipt(
    qtbot, qapp, monkeypatch, request, action, boundary,
):
    import time
    from types import SimpleNamespace

    from PyQt6 import sip
    from PyQt6.QtCore import QTimer
    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    from PyQt6.QtWidgets import QLineEdit, QTableView

    from costflow.app.controllers.editing import EditingMixin
    from costflow.services.permission_contract import ACTION_EDIT_BUSINESS
    from tests.test_financial_ledger_payment_dialog import _dispose_permission_window
    from tests.test_qt_authority_lifecycle import (
        _bind_permission_snapshot,
        _permission_snapshot,
        _PermissionHarness,
    )

    origin, target = "project-7", "target-9"
    entered, release = threading.Event(), threading.Event()
    messages, loaded_scopes, settled = [], [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: messages.append(str(_args[-1])))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)

    class Window(_PermissionHarness, FinancialLedgerMixin, QWidget):
        def __init__(self):
            QWidget.__init__(self)
            _PermissionHarness.__init__(self)
            self._costflow_db = object()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user-7", origin
            self._v2_cloud_authorized_project_ids = {origin, target}
            self._v2_view_mode = ViewMode.COST_CODE
            self.permission_workers, self.submitted, self.guard_scopes, self.reopens = [], [], [], []
            self.rows = {"leaf": {"split_amount": "80.00", "recognized_project_id": target, "record_id": 5}}
            self._v2_dyn_grid = QTableView(self)
            model = QStandardItemModel(self)
            model.appendRow(QStandardItem("80.00"))
            model.appendRow(QStandardItem("other row"))
            self._v2_dyn_grid.setModel(model)
            self._v2_dyn_grid.setCurrentIndex(model.index(0, 0))
            self._v2_cloud_row_metadata = {"leaf": {"field_mutations": {
                "split_amount": {"entity_type": "split_row", "entity_id": "leaf"}}}}
            self._v2_cloud_snapshot = self.snapshot(origin, "cost_code", 20)
            self._v2_undo_stack = SimpleNamespace(identity="current", _scope=lambda: "current",
                locator=SimpleNamespace(locate=self.locate))

        def _current_user_id(self):
            return self._v2_cloud_account_id

        @staticmethod
        def snapshot(project, view, sequence):
            return SimpleNamespace(state="ready", event_sequence=sequence, scope=SimpleNamespace(
                view_key=view, project_id=project, org_id="local", account_id="user-7"))

        def locate(self, location, *, on_located):
            assert location["project_ids"] == [target]
            assert location["location"]["entity_id"] == "leaf"
            self._v2_cloud_project_id, self._v2_view_mode = target, ViewMode.FLOW
            self._v2_cloud_snapshot = self.snapshot(target, "flow", 25)
            on_located()  # Target snapshot precedes the real asynchronous permission response.

        def _v2_cloud_row_payload(self, leaf):
            return self.rows.get(leaf, {})

        def _v2_cloud_authority_active(self):
            return True

        def _v2_edit_scope_for_row(self, leaf):
            assert leaf == "leaf"
            return {"project_id": target}

        def _v2_delete_split_row(self, leaf):
            EditingMixin._v2_delete_split_row(self, leaf)  # Keep the shipping guard, confirmation and command builder.

        def _v2_submit_authoritative_action(self, **command):
            self.submitted.append(command)

        def _v2_guard_edit(self, title, *, scope=None, action=None, on_allowed=None):
            allowed = super()._v2_guard_edit(title, scope=scope, action=action, on_allowed=on_allowed)
            self.guard_scopes.append((title, dict(scope or {}), allowed))
            if allowed and on_allowed is not None:
                if boundary == "lease_expired_after_guard":
                    self._v2_permission_snapshot_binding["expires_at"] = time.monotonic() - 1
                elif boundary == "target_scope_lost_after_guard":
                    self._v2_permission_snapshot.project_uids = (origin,)
            return allowed

        def _v2_retain_cloud_worker(self, worker):
            self.permission_workers.append(worker)

        def _v2_publish_permission_status(self, text, *, error):
            if text and error:
                messages.append(text)

        def _v2_repaint_current_authoritative_view(self):
            return True

        def _nav_apply_scoped(self, scope, view):
            assert scope.scope_type == "project_id" and scope.scope_key == origin and view == ViewMode.COST_CODE
            self._v2_cloud_project_id, self._v2_view_mode = origin, view
            self._v2_cloud_snapshot = self.snapshot(origin, "cost_code", 31)
            self._v2_ledger_authority_displayed(self._v2_cloud_snapshot)

        def _v2_reopen_financial_ledger(self):
            self.reopens.append(self._v2_financial_ledger_project())

        def _v2_financial_ledger_store(self):
            return SimpleNamespace(load=lambda **_kwargs: {})

    def load(*_args, **kwargs):
        loaded_scopes.append(kwargs)
        entered.set()
        assert release.wait(5)
        if boundary == "load_failed":
            raise BusinessApiUnavailable("Target permission read failed")
        versions = {"": "permission_self:global:1", origin: "permission_self:project-7:1", target: "permission_self:target-9:1"}
        if boundary == "origin_revoked":
            versions[origin] = "permission_self:project-7:2"
        elif boundary == "global_changed":
            versions[""] = "permission_self:global:2"
        return SimpleNamespace(source="api_live", user_id="wrong-user" if boundary == "wrong_actor" else "user-7",
            project_uids=(origin,) if boundary == "missing_target" else (origin, target), snapshot_versions=versions,
            decisions={(origin, ACTION_EDIT_BUSINESS): SimpleNamespace(allowed=boundary not in {"origin_revoked", "origin_readonly"}, reason="origin policy"),
                       (target, ACTION_EDIT_BUSINESS): SimpleNamespace(allowed=boundary != "target_denied", reason="target policy")})

    monkeypatch.setattr("costflow.services.business_api_read_models.load_business_permission_snapshot_for_desktop", load)
    window = Window()
    window.show()
    permission = _permission_snapshot(allowed=boundary != "origin_readonly")
    _bind_permission_snapshot(window, permission, expires_at=time.monotonic() + 30)
    identity = window._v2_financial_ledger_identity()
    draft = {**_draft(), "project_id": origin, "candidate_rows": [
        {"row_id": "leaf", "recognized_project_id": target, "split_amount": "80.00"}]}
    old = window._v2_financial_ledger_dialog = LedgerAnalysisDialog(draft, window)
    old.flowActionRequested.connect(lambda leaf, value: window._v2_ledger_flow_action(identity, leaf, value))
    old.show()
    old.right.selectRow(0)
    try:
        if boundary.endswith("_before_entry"):
            if boundary == "session_changed_before_entry":
                window._costflow_cloud.session_id = lambda: "new-session"
            elif boundary == "origin_lease_expired_before_entry":
                window._v2_permission_snapshot_binding["expires_at"] = time.monotonic() - 1
            else:
                permission.project_uids = ()
            getattr(old, "edit_flow" if action == "edit" else "delete_flow").click()
            qapp.processEvents()
            assert messages and not window.permission_workers and not window.submitted
            assert not window.__dict__.get("_v2_ledger_flow_return")
            assert window._v2_view_mode == ViewMode.COST_CODE and window._v2_cloud_project_id == origin
            assert not any(editor.isVisible() for editor in window._v2_dyn_grid.findChildren(QLineEdit))
            return
        getattr(old, "edit_flow" if action == "edit" else "delete_flow").click()
        qtbot.waitUntil(entered.is_set, timeout=5000)
        worker = window._v2_permission_snapshot_worker
        worker.finished.connect(lambda: QTimer.singleShot(0, lambda: settled.append(True)))
        assert window._v2_permission_snapshot_state == "loading"
        assert not window.__dict__.get("_v2_ledger_flow_return") and not window.submitted
        assert not any(editor.isVisible() for editor in window._v2_dyn_grid.findChildren(QLineEdit))
        assert window.__dict__.get("_v2_financial_ledger_dialog") is None
        assert loaded_scopes == [{"user_id": "user-7", "project_uids": (origin, target)}]
        if boundary == "session_changed":
            window._costflow_cloud.session_id = lambda: "new-session"
        elif boundary == "epoch_changed":
            window._v2_cloud_transport_epoch += 1
        elif boundary == "account_changed":
            window._v2_cloud_account_id = "other-user"
        elif boundary == "projects_changed":
            window._v2_cloud_authorized_project_ids = {target}
        elif boundary == "project_changed":
            window._v2_cloud_project_id = "another-project"
        elif boundary == "org_changed":
            window._v2_cloud_org_id = "other-org"
        elif boundary == "page_changed":
            window._v2_view_mode = ViewMode.PROJECT_INFO
        elif boundary == "closed":
            window._v2_close_requested = True
        elif boundary == "snapshot_changed":
            window._v2_cloud_snapshot = window.snapshot(target, "flow", 26)
        elif boundary == "selection_changed":
            window._v2_dyn_grid.setCurrentIndex(window._v2_dyn_grid.model().index(1, 0))
        elif boundary == "session_readonly":
            window._costflow_session_readonly_reason = "session lost"
        release.set()
        qtbot.waitUntil(lambda: bool(settled), timeout=5000)
        qapp.processEvents()
        returning = window.__dict__.get("_v2_ledger_flow_return")
        editors = [editor for editor in window._v2_dyn_grid.findChildren(QLineEdit) if editor.isVisible()]
        if boundary in {"allowed", "origin_readonly"}:
            assert returning and returning["origin_project"] == origin and returning["project"] == target
            assert returning["session_id"] == "session-7" and returning["event_sequence"] == 25
            assert returning["permission_revision"] == window._v2_permission_snapshot_binding["permission_revision"]
            assert {key for key, _value in returning["permission_revision"]} == {"", origin, target}
            assert returning["permission_revision"] != identity[5]  # Target receipt was absent at dialog entry.
            assert not messages
            if action == "edit":
                assert len(editors) == 1 and editors[0].text() == "80.00" and not window.submitted
                window.rows["leaf"]["split_amount"] = "90.00"
            else:
                assert not editors and len(window.submitted) == 1
                assert window.submitted[0]["entity_id"] == "leaf" and window.submitted[0]["payload"]["recognized_project_id"] == target
                assert ("split row deletion", {"project_id": target}, True) in window.guard_scopes
                window.rows.clear()
            # Only a newer target-authority terminal returns to the original project's ledger.
            window._v2_cloud_snapshot = window.snapshot(target, "flow", 31)
            window._v2_ledger_authority_displayed(window._v2_cloud_snapshot)
            assert len(window.reopens) == 1 and window.reopens[0][2] == origin
            assert not window.__dict__.get("_v2_ledger_flow_return")
        else:
            assert returning is None and not editors and not window.submitted and not window.reopens
            if boundary != "closed":
                assert messages
        assert not window.__dict__.get("_v2_pending_edit_authorization")
    finally:
        proof = _dispose_permission_window(window, qapp, release)
        assert proof["worker_count"] == (0 if boundary.endswith("_before_entry") else 1) and sip.isdeleted(old)
        request.node.user_properties.append(("cross_project_permission_cleanup", json.dumps(proof, sort_keys=True)))


@pytest.mark.parametrize("source", ["published", "private_retry"])
@pytest.mark.parametrize("outcome", ["same_permissions", "finish_before_attachment", "revoked", "permission_failed", "wrong_scope", "session_changed",
                                   "account_changed", "page_changed", "closed", "selection_changed", "superseded"])
def test_reopen_renews_expired_permission_before_any_candidate_read(
    qtbot, qapp, tmp_path, monkeypatch, request, source, outcome,
):
    import time
    from types import SimpleNamespace

    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    from PyQt6.QtWidgets import QPushButton, QTableView

    from costflow.services.financial_ledger_candidates import candidate_hash, candidate_request
    from tests.test_financial_ledger_payment_dialog import _dispose_permission_window
    from tests.test_qt_authority_lifecycle import (
        _bind_permission_snapshot,
        _permission_snapshot,
        _PermissionHarness,
    )

    entered, release = threading.Event(), threading.Event()
    calls, warnings, statuses = [], [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    permission = _permission_snapshot()

    class Window(_PermissionHarness, FinancialLedgerMixin, QWidget):
        def __init__(self):
            QWidget.__init__(self)
            _PermissionHarness.__init__(self)
            self._costflow_db = object()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user-7", "project-7"
            self._v2_cloud_authorized_project_ids = {"project-7"}
            self._v2_view_mode = ViewMode.COST_CODE
            self._v2_cloud_runtime = object()
            self.permission_workers = []
            # Isolated persistence seam; native DPAPI remains a Windows gate.
            self.store = LedgerDraftStore(root=tmp_path, protector=SimpleNamespace(
                protect=lambda value: value, unprotect=lambda value: value))
            self._v2_dyn_grid = QTableView(self)
            model = QStandardItemModel(self)
            model.appendRow(QStandardItem("one"))
            model.appendRow(QStandardItem("two"))
            self._v2_dyn_grid.setModel(model)
            self._v2_dyn_grid.setCurrentIndex(model.index(0, 0))
            self._v2_cloud_snapshot = SimpleNamespace(scope=SimpleNamespace(
                org_id="local", account_id="user-7", project_id="project-7", view_key="cost_code"), state="ready",
                event_sequence=31, content_hash="new-verified-content", revision=50,
                presentation={"metadata": {"component_revisions": {"financial_ledger": 12}}})
            self.reopen = QPushButton("Reopen ledger", self)
            self.reopen.clicked.connect(self._v2_reopen_financial_ledger)

        def _current_user_id(self):
            return self._v2_cloud_account_id

        def _v2_financial_ledger_store(self):
            return self.store

        def _v2_financial_ledger_client(self):
            calls.append(("build_client", self._v2_financial_ledger_identity()))
            return client

        def _v2_retain_cloud_worker(self, worker):
            self.permission_workers.append(worker)

        def _v2_publish_permission_status(self, text, *, error):
            if text and error:
                statuses.append(text)

        def _v2_repaint_current_authoritative_view(self):
            self._v2_ledger_authority_displayed(self._v2_cloud_snapshot)
            return True

        def _v2_request_authoritative_view(self, mode, **_kwargs):
            assert mode == ViewMode.COST_CODE
            calls.append(("authoritative_readback", self._v2_financial_ledger_identity()))
            self._v2_ledger_authority_displayed(self._v2_cloud_snapshot)

    class Client:
        def require_live_permission(self):
            current = window._v2_permission_snapshot_request
            assert window._v2_permission_snapshot_state == "ready"
            assert window._v2_permission_snapshot_is_current(window._v2_permission_snapshot,
                user_id="user-7", project_uids=current[1])

        def read_published_financial_ledger(self, project):
            self.require_live_permission()
            calls.append(("published", window._v2_financial_ledger_identity()))
            assert project == "project-7"
            return {"org_id": "local", "revision": 12, "lines": _draft()["lines"],
                    "import_context": {"original_lines": _draft()["lines"], "match_decisions": []}}

        def read_financial_ledger_candidates(self, payload):
            self.require_live_permission()
            calls.append(("candidates", window._v2_financial_ledger_identity()))
            value = {"schema": "ledger_candidates.v1", "complete": True, "rule_version": RULE_VERSION,
                "scope": {"org_id": "local", "user_id": "user-7", "project_id": "project-7",
                          "visible_project_ids": ["project-7"]},
                "rows": [], "groups": [], "aliases": [], "flow_content_hash": "current-flow",
                "request_hash": candidate_hash(candidate_request(payload)), "content_hash": candidate_hash([]),
                "read_scope": {"returned_leaf_count": 0}, "ledger_revision": 12,
                "ledger_line_revisions": {}, "source_versions": []}
            return {**value, "candidate_revision": candidate_hash(value)}

    def load(*_args, **kwargs):
        assert kwargs == {"user_id": "user-7", "project_uids": ("project-7",)}
        entered.set()
        if outcome != "finish_before_attachment":
            assert release.wait(5)
        if outcome == "permission_failed":
            raise BusinessApiUnavailable("Controlled permission refresh unavailable")
        return permission

    monkeypatch.setattr("costflow.services.business_api_read_models.load_business_permission_snapshot_for_desktop", load)
    client, window = Client(), Window()
    _bind_permission_snapshot(window, permission, expires_at=time.monotonic() - 1)
    if outcome == "finish_before_attachment":
        prefetch = window._v2_prefetch_business_permissions
        def prefetch_finished(*args, **kwargs):
            result = prefetch(*args, **kwargs)
            worker = window._v2_permission_snapshot_worker
            assert worker.wait(5000) and worker.isFinished()
            return result
        monkeypatch.setattr(window, "_v2_prefetch_business_permissions", prefetch_finished)
    original_identity = window._v2_financial_ledger_identity()
    private = {**_draft(), "project_id": "project-7", "candidate_revision": "old-private-candidate",
               "accounting_command": {"idempotency_key": "unchanged-explicit-retry"}, "accounting_mutation_id": "pending"}
    try:
        if source == "private_retry":
            window.store.save(org_id="local", user_id="user-7", project_id="project-7", draft=private)
        before = window.store.load(org_id="local", user_id="user-7", project_id="project-7")
        window.reopen.click()
        qtbot.waitUntil(lambda: entered.is_set() or bool(warnings), timeout=5000)
        assert entered.is_set() and not calls and not warnings
        assert window.__dict__.get("_v2_financial_ledger_worker") is None
        assert window.store.load(org_id="local", user_id="user-7", project_id="project-7") == before
        window.reopen.click()  # Duplicate entry coalesces on the same permission worker.
        assert len(window.permission_workers) == 1
        if outcome == "revoked":
            permission.snapshot_versions = {"": "permission_self:global:1", "project-7": "permission_self:project-7:2"}
            permission.decisions[("project-7", "edit_business")].allowed = False
        elif outcome == "wrong_scope":
            permission.project_uids = ("peer",)
        elif outcome == "session_changed":
            window._costflow_cloud.session_id = lambda: "other-session"
        elif outcome == "account_changed":
            window._v2_cloud_account_id = "other-user"
        elif outcome == "page_changed":
            window._v2_view_mode = ViewMode.FLOW
        elif outcome == "closed":
            window._v2_close_requested = True
        elif outcome == "selection_changed":
            window._v2_dyn_grid.setCurrentIndex(window._v2_dyn_grid.model().index(1, 0))
        elif outcome == "superseded":
            window._v2_clear_permission_snapshot()
        release.set()
        qtbot.waitUntil(lambda: window.__dict__.get("_v2_pending_ledger_reopen") is None, timeout=5000)
        if outcome in {"same_permissions", "finish_before_attachment"}:
            qtbot.waitUntil(lambda: window.__dict__.get("_v2_financial_ledger_dialog") is not None or bool(warnings), timeout=5000)
            assert not warnings
            dialog = window._v2_financial_ledger_dialog
            assert dialog.isVisible() and tuple(tuple(pair) for pair in dialog.draft["candidate_permission_revision"]) == original_identity[5]
            assert [name for name, _identity in calls] == (["build_client", "published", "candidates", "authoritative_readback"]
                                                         if source == "published" else ["build_client", "candidates"])
            if source == "published":
                assert not dialog.next_button.isEnabled()
                saved = window.store.load(org_id="local", user_id="user-7", project_id="project-7")
                assert saved["phase"] == "saved" and saved["published_lines"] == json.loads(json.dumps(_draft()["lines"]))
                assert saved["displayed_content_hash"] == "new-verified-content"
            else:
                assert dialog.draft["accounting_command"] == private["accounting_command"]
        else:
            assert not calls and window.__dict__.get("_v2_financial_ledger_dialog") is None
            assert window.store.load(org_id="local", user_id="user-7", project_id="project-7") == before
            if outcome not in {"closed", "page_changed"}:
                assert warnings or statuses
    finally:
        proof = _dispose_permission_window(window, qapp, release)
        request.node.user_properties.append(("ledger_reopen_permission_cleanup", json.dumps(proof, sort_keys=True)))


def _draft():
    line = PaymentLine("one", "Details", 3, "-100", flow_no="001", payee="ABC",
                       bank_card="0011223344556677", payment_date="2026-09-01")
    group = group_flow_leaves([{
        "row_id": "leaf", "record_key": "record", "source_key": "speed_lark",
        "recognized_project_id": "p1", "request_no": "001", "payee": "ABC",
        "split_amount": "120", "include_in_dynamic": "yes",
    }])[0]
    return {"lines": [asdict(line)], "groups": [{**asdict(group), "amount": str(group.amount)}],
            "mode": "partial", "complete": True, "project_id": "p1", "previous_lines": [],
            "currency": "USD", "currency_confirmed": True}


def test_mapping_dialog_keeps_actions_bounded_and_requires_explicit_sheet_ranges(qapp, tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Details "
    sheet.append(["TOTAL", -100])
    sheet.append(["Type", "Expense", "Payee"])
    sheet.append(["Speed", -100, "ABC"])
    book.create_sheet("Summary")
    path = tmp_path / "ledger.xlsx"
    book.save(path)
    book.close()
    dialog = LedgerMappingDialog(path)
    dialog.show()
    qapp.processEvents()
    assert dialog.sheet.currentText() == "Details "
    assert dialog.header.value() == 2
    assert dialog.start.value() == 3
    assert dialog.columns["raw_amount"].currentData() == 2
    assert dialog.mode.currentData() == "partial"
    assert not dialog.mappings
    assert dialog._add_mapping()
    assert len(dialog.mappings) == 1
    assert dialog.mappings[0].sheet == "Details "
    assert dialog.analyze.mapTo(dialog, dialog.analyze.rect().bottomRight()).y() < dialog.height()
    dialog.reject()
    dialog.deleteLater()


def test_ledger_comparison_shows_recipient_totals_and_masks_bank_card(qapp):
    set_language("zh")
    dialog = LedgerAnalysisDialog(_draft())
    dialog.show()
    qapp.processEvents()
    assert dialog.left_model.rowCount() == dialog.right_model.rowCount() == 1
    assert "流程金额为120.00" in dialog.left_model.rows[0]["comparison"]
    card_index = dialog.left_model.index(0, dialog.left_model.columns.index("bank_card"))
    assert dialog.left_model.data(card_index) == "•••• 6677"
    assert dialog.left_model.data(card_index, Qt.ItemDataRole.BackgroundRole) is not None
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    assert dialog.right.selectionModel().selectedRows()[0].row() == 0
    assert dialog.next_button.mapTo(dialog, dialog.next_button.rect().bottomRight()).y() < dialog.height()
    dialog.close()
    dialog.deleteLater()


def test_comparison_failure_is_visible_and_cannot_submit_a_stale_result(qapp, monkeypatch):
    set_language("zh")
    dialog = LedgerAnalysisDialog(_draft())
    assert dialog.next_button.isEnabled()

    def too_many(*args, **kwargs):
        raise ValueError("Too many ambiguous ledger matches")

    monkeypatch.setattr("costflow.views.financial_ledger_dialog.compare_ledger", too_many)
    dialog._recalculate()
    assert not dialog.next_button.isEnabled()
    assert "比对未完成" in dialog.summary.text()
    assert dialog.left_model.rowCount() == dialog.right_model.rowCount() == 0
    assert not dialog.results
    dialog.close()
    dialog.deleteLater()


def test_partial_capacity_failure_is_visible_and_preserves_saved_draft(qapp, tmp_path, monkeypatch):
    from costflow.services import financial_ledger_limits as limits

    monkeypatch.setattr(limits, "MAX_LEDGER_ROWS", 1)
    draft = _draft()
    draft["previous_lines"] = [{**draft["lines"][0], "line_id": "prior", "payee": "Another", "flow_no": "old"}]
    original = deepcopy(draft)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _owner, _title, text: warnings.append(text))

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id = "local"
            self._v2_cloud_account_id = "user"
            self._v2_cloud_project_id = "p1"
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_financial_ledger_store(self):
            return self.store

    window = Window()
    identity = window._v2_financial_ledger_identity()
    for language, expected in (("zh", "流水超过处理容量"), ("en", "Ledger capacity exceeded")):
        set_language(language)
        dialog = LedgerAnalysisDialog(draft)
        assert not dialog.next_button.isEnabled() and not dialog.results
        assert expected in dialog.summary.text()
        dialog.close()
        dialog.deleteLater()
        pending = {**original, "accounting_command": {"oversized": True}, "accounting_mutation_id": "oversized"}
        window.store.save(org_id="local", user_id="user", project_id="p1", draft=pending)
        window._v2_ledger_failed(identity, limits.LedgerCapacityError("request is too large"))
        assert expected in warnings[-1]
        assert window.store.load(org_id="local", user_id="user", project_id="p1") == json.loads(json.dumps(original))
    set_language("zh")
    assert draft == original
    window.deleteLater()


def test_duplicate_prior_choice_rolls_back_and_allows_correction(qapp, monkeypatch):
    draft = _draft()
    draft["lines"].append({**draft["lines"][0], "line_id": "two", "row_number": 4})
    draft["previous_lines"] = [{**draft["lines"][0], "line_id": "prior"}]
    warnings, saved = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(True))
    dialog = LedgerAnalysisDialog(draft)
    dialog.draftChanged.connect(lambda value: saved.append(deepcopy(value)))
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    dialog.prior.setCurrentIndex(dialog.prior.findData("prior"))
    dialog._confirm_prior()
    assert dialog.prior_links == {"one": "prior"}
    assert dialog.left_model.rowCount() == 2
    previous_saved = deepcopy(saved)
    dialog.left.setCurrentIndex(dialog.left_model.index(1, 0))
    dialog.prior.setCurrentIndex(dialog.prior.findData("prior"))
    dialog._confirm_prior()
    assert warnings and dialog.prior_links == {"one": "prior"}
    assert dialog.left_model.rowCount() == 2 and dialog.right_model.rowCount() == 1
    assert saved == previous_saved and not dialog.next_button.isEnabled()
    dialog.prior.setCurrentIndex(dialog.prior.findData("new"))
    dialog._confirm_prior()
    assert dialog.prior_links == {"one": "prior", "two": "new"}
    assert dialog.left_model.rowCount() == 2 and dialog.next_button.isEnabled()
    assert saved[-1]["prior_links"] == dialog.prior_links
    dialog.close()
    dialog.deleteLater()


def test_ledger_toolbar_entry_is_only_one_project_cost_code(main_window):
    main_window._v2_cloud_account_id = "user"
    main_window._v2_cloud_org_id = "local"
    main_window._v2_cloud_project_id = "p1"
    main_window._v2_view_mode = ViewMode.COST_CODE
    main_window._v2_update_master_edit_buttons()
    assert not main_window._v2_top_toolbar.btn_ledger_import.isHidden()
    assert not main_window._v2_top_toolbar.btn_ledger_reopen.isHidden()
    main_window._v2_view_mode = ViewMode.FLOW
    main_window._v2_update_master_edit_buttons()
    assert main_window._v2_top_toolbar.btn_ledger_import.isHidden()
    main_window._v2_view_mode = ViewMode.COST_CODE
    main_window._v2_cloud_project_id = "__org__"
    main_window._v2_update_master_edit_buttons()
    assert main_window._v2_top_toolbar.btn_ledger_import.isHidden()


def test_next_accounting_retries_exact_uncertain_command_after_native_thread_finishes(qtbot, tmp_path, monkeypatch):
    events, commands, warnings = [], [], []
    draft = _draft()

    class Client:
        def preview_financial_ledger(self, payload):
            events.append("preview")
            return {"revision": 0, "request": json.loads(json.dumps(payload)), "preview_hash": "verified",
                    "summary": "Review accounting", "blocked": []}

        def commit_mutation(self, command):
            events.append("commit")
            commands.append(deepcopy(command))
            if len(commands) == 1:
                raise BusinessApiUnavailable("Connection lost after server accepted the request")
            return {"revision": 1, "authoritative": {"ledger_lines": draft["lines"]}}

    client = Client()
    monkeypatch.setattr("costflow.services.business_api_client.build_business_api_client_from_cloud",
                        lambda *_args: client)
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(True))

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id = "local"
            self._v2_cloud_account_id = "user"
            self._v2_cloud_project_id = "p1"
            self._costflow_db = None
            self.store = LedgerDraftStore(root=tmp_path)

        def _v2_financial_ledger_store(self):
            return self.store

        def _v2_retain_cloud_worker(self, worker):
            pass  # The QWidget parent owns both native-finished workers here.

        def _v2_discard_authoritative_candidate(self, _mode):
            events.append("invalidate")

        def _v2_request_authoritative_view(self, _mode, **_kwargs):
            events.append("refresh")

    window = Window()
    qtbot.addWidget(window)
    identity = window._v2_financial_ledger_identity()
    window._v2_ledger_local_loaded(identity, draft)
    dialog = window._v2_financial_ledger_dialog
    dialog.next_button.click()
    qtbot.waitUntil(lambda: bool(warnings), timeout=5000)
    pending = window.store.load(org_id="local", user_id="user", project_id="p1")
    assert pending["accounting_command"] == commands[0]
    assert dialog.current_draft()["accounting_command"] == commands[0]
    dialog.next_button.click()
    qtbot.waitUntil(lambda: "refresh" in events, timeout=5000)
    assert events == ["preview", "commit", "commit", "invalidate", "refresh"]
    assert commands[0] == commands[1]
    saved = window.store.load(org_id="local", user_id="user", project_id="p1")
    assert saved["published_revision"] == 1
    assert "accounting_command" not in saved
    assert "accounting_command" not in dialog.current_draft()
    dialog.close()


def test_private_decision_native_controls_save_reopen_and_reconfirm(qtbot, tmp_path, monkeypatch):
    from PyQt6.QtCore import QItemSelectionModel

    from costflow.services.financial_ledger_decisions import USER_EXCLUDED, revalidate_decisions
    from tests.test_financial_ledger import _decision_draft, _leaf, _line
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    draft = _decision_draft([_leaf("one", amount="60"), _leaf("two", amount="40", record="two")],
                            [_line("payment", amount="-120"), _line("refund", amount="20")])
    store = LedgerDraftStore(root=tmp_path)
    dialog = LedgerAnalysisDialog(draft)
    qtbot.addWidget(dialog)
    dialog.draftChanged.connect(lambda value: store.save(org_id="local", user_id="user", project_id="p1", draft=value))
    dialog.show()
    dialog.editor_box.setChecked(True)
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    dialog.left.selectionModel().select(dialog.left_model.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    editor = dialog.decision_editor
    assert len(editor.selected_leaves()) == 2
    editor.basis.setCurrentIndex(editor.basis.findData("ledger"))
    editor.allocations.item(0, 1).setText("61.11")
    editor.allocations.item(1, 1).setText("38.89")
    editor.buttons["confirm"].click()
    assert not warnings and len(dialog.match_decisions) == 1
    assert not dialog.next_button.isEnabled()
    decision = dialog.match_decisions[0]
    assert decision["line_ids"] == ["payment", "refund"]
    assert decision["cost_amount"] == "100.00"
    assert all(row["decision"] for row in dialog.left_model.rows)
    assert dialog.category_filter.count() == 9
    dialog.save_button.click()
    saved = store.load(org_id="local", user_id="user", project_id="p1")
    assert saved["match_decisions"] == dialog.match_decisions
    assert [line["raw_amount"] for line in saved["lines"]] == ["-120", "20"]
    dialog.close()
    reopened = LedgerAnalysisDialog(saved)
    qtbot.addWidget(reopened)
    reopened.show()
    reopened.select_decision(decision["decision_id"])
    assert reopened.decision_editor.allocations.item(0, 1).text() == "61.11"
    reopened.decision_editor.buttons["unlink"].click()
    assert all(result.status == "pending_confirmation" for result in reopened.results if result.line_ids)
    assert len(reopened.current_draft()["decision_history"]) == 1
    reopened.decision_editor.buttons["no_match"].click()
    assert all(result.status == "flow_not_found" for result in reopened.results if result.line_ids)
    reopened.decision_editor.buttons["exclude"].click()
    assert all(result.status == USER_EXCLUDED for result in reopened.results if result.line_ids)
    assert len(reopened.current_draft()["decision_history"]) == 3
    changed = deepcopy(saved)
    changed["candidate_rows"][0]["split_amount"] = "59"
    changed["match_decisions"] = revalidate_decisions(changed)
    review = LedgerAnalysisDialog(changed)
    qtbot.addWidget(review)
    review.select_decision(decision["decision_id"])
    assert not review.next_button.isEnabled()
    assert review.match_decisions[0]["status"] == "needs_review"
    assert "复核" in review.decision_editor.state.text() or "review" in review.decision_editor.state.text()
    assert not warnings
    reopened.close()
    review.close()


def test_private_decision_bidirectional_location_and_exact_rejection(qtbot, monkeypatch):
    from tests.test_financial_ledger import _decision_draft, _leaf
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    draft = _decision_draft([_leaf("one"), _leaf("foreign", project="p2", number="OTHER", record="other")])
    dialog = LedgerAnalysisDialog(draft)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.editor_box.setChecked(True)
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    assert dialog.decision_editor.selected_leaves() == ["one"]
    dialog.left.selectionModel().clearSelection()
    dialog._right_clicked(dialog.right_model.index(0, 0))
    assert dialog.decision_editor.selected_lines() == ["payment"]
    editor = dialog.decision_editor
    editor.allocations.item(0, 1).setText("99.999")
    editor.buttons["confirm"].click()
    assert warnings and not dialog.match_decisions
    editor.allocations.item(0, 1).setText("100.00")
    editor.buttons["confirm"].click()
    assert len(dialog.match_decisions) == 1
    assert dialog.right_model.rows[1]["project"] == "p2"
    dialog.close()


def test_new_private_decisions_block_legacy_accounting_and_frozen_retry_is_unchanged(qtbot, tmp_path, monkeypatch):
    from tests.test_financial_ledger import _confirm, _decision_draft
    warnings, calls = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: warnings.append(str(_args[-1])))
    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", "user", "p1"
        def _v2_financial_ledger_client(self):
            class Client:
                def commit_mutation(self, value):
                    calls.append(deepcopy(value))
                    return {}
            return Client()
        def _v2_run_ledger_worker(self, identity, work, success, **kwargs):
            work(lambda: False)
    window = Window()
    qtbot.addWidget(window)
    draft = _decision_draft()
    draft["match_decisions"] = [_confirm(draft)]
    window._v2_account_financial_ledger(window._v2_financial_ledger_identity(), draft)
    assert warnings and not calls
    command = {"payload": {"literal": "old"}, "idempotency_key": "same"}
    frozen = {**draft, "accounting_command": deepcopy(command)}
    dialog = LedgerAnalysisDialog(frozen, window)
    dialog.select_decision(draft["match_decisions"][0]["decision_id"])
    before = deepcopy(dialog.current_draft())
    dialog.decision_editor.apply("exclude")
    assert dialog.current_draft() == before
    window._v2_account_financial_ledger(window._v2_financial_ledger_identity(), dialog.current_draft())
    assert calls == [command]
    dialog.close()


def test_unconfirmed_editor_changes_are_visible_and_block_save_and_legacy_submit(qtbot, monkeypatch):
    from tests.test_financial_ledger import _decision_draft
    warnings, saved, requests = [], [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    dialog = LedgerAnalysisDialog(_decision_draft())
    qtbot.addWidget(dialog)
    dialog.draftChanged.connect(saved.append)
    dialog.accountingRequested.connect(requests.append)
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    dialog.decision_editor.allocations.item(0, 1).setText("99.99")
    assert dialog.decision_editor.dirty
    dialog.save_button.click()
    dialog.next_button.click()
    assert len(warnings) == 2 and not saved and not requests
    dialog.decision_editor.allocations.item(0, 1).setText("100.00")
    dialog.decision_editor.apply("confirm")
    assert not dialog.decision_editor.dirty
    saved.clear()
    dialog.save_button.click()
    assert len(saved) == 1 and saved[0]["match_decisions"][0]["status"] == "confirmed"
    dialog.close()


def test_existing_ramp_candidate_confirmation_still_uses_existing_accounting(qtbot, monkeypatch):
    from tests.test_financial_ledger import _decision_draft, _leaf, _line
    warnings, requested = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    draft = _decision_draft([_leaf("one", source="ramp", number="", payee="ABC Plumbing")],
                            [_line("payment", kind="Ramp", number="", payee="ABC Plumbng")])
    dialog = LedgerAnalysisDialog(draft)
    qtbot.addWidget(dialog)
    dialog.accountingRequested.connect(requested.append)
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    group = dialog.groups[0].group_id
    dialog.candidates.setCurrentIndex(dialog.candidates.findData(group))
    dialog.confirm_match.click()
    assert not warnings and not dialog.match_decisions
    assert dialog.decisions == {"payment": group}
    assert dialog.next_button.isEnabled()
    dialog.next_button.click()
    assert requested[0]["decisions"] == {"payment": group}
    # The general editor remains a private, versioned decision and cannot be
    # downgraded through the compatibility button afterwards.
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    dialog.decision_editor.recipient_confirm.setChecked(True)
    dialog.decision_editor.apply("confirm")
    assert not warnings and dialog.match_decisions and not dialog.decisions
    assert not dialog.next_button.isEnabled()
    dialog.close()
