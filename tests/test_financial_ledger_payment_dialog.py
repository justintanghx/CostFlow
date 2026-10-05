import json
import time
from copy import deepcopy

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QInputDialog, QMessageBox

from costflow.services.financial_ledger_adjustments import review_payments
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.services.i18n import t
from costflow.views.financial_ledger_dialog import LedgerAnalysisDialog
from tests.test_financial_ledger_dialog import _draft


def _dispose_permission_window(window, qapp, *release_events, timeout_ms=5000):
    """One shared wait budget; retain the live owner on timeout, as main_window does."""
    deadline = time.monotonic() + timeout_ms / 1000
    for event in release_events:
        event.set()
    workers = list(window.permission_workers)
    for worker in workers:
        worker.cancel()
    budgets = []
    for worker in workers:
        remaining = max(0, int((deadline - time.monotonic()) * 1000))
        budgets.append(remaining)
        worker.wait(remaining)
    if any(worker.isRunning() for worker in workers):
        retained = getattr(qapp, "_costflow_failed_cleanup_windows", [])
        if window not in retained:
            retained.append(window)
        qapp._costflow_failed_cleanup_windows = retained
        raise AssertionError("permission window cleanup timed out; live QThread owner retained")
    retained = getattr(qapp, "_costflow_failed_cleanup_windows", [])
    if window in retained:
        retained.remove(window)
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(window) and all(sip.isdeleted(worker) for worker in workers)
    return {"worker_count": len(workers), "total_wait_budget_ms": timeout_ms,
            "native_wait_budgets_ms": budgets, "live_threads_before_delete": 0,
            "owner_and_workers_destroyed": True}


def test_payment_native_correction_cancel_delete_restore_and_private_reopen(qtbot, tmp_path, monkeypatch):
    dialog = LedgerAnalysisDialog({**_draft(), "candidate_payment_edit_protocols": [1]})
    qtbot.addWidget(dialog)
    store = LedgerDraftStore(root=tmp_path)
    dialog.draftChanged.connect(lambda value: store.save(org_id="local", user_id="user", project_id="p1", draft=value))
    initial = deepcopy(dialog.current_draft())
    serialized_originals = json.loads(json.dumps(initial["lines"]))
    submitted, warnings = [], []
    dialog.accountingRequested.connect(submitted.append)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a: warnings.append(_a[-1]))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_k: (t("ledger.field.raw_amount"), True))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("-120.01", False))
    dialog.payment_correct.click()
    assert dialog.current_draft() == initial and not submitted
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("-120.001", True))
    dialog.payment_correct.click()
    assert warnings and dialog.current_draft() == initial
    warnings.clear()
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("-120.01", True))
    dialog.payment_correct.click()
    draft = store.load(org_id="local", user_id="user", project_id="p1")
    assert dialog.left_model.rows[0]["raw_amount"] == initial["lines"][0]["raw_amount"]
    assert dialog.left_model.rows[0]["effective_amount"] == "-120.01"
    assert draft["lines"] == serialized_originals and review_payments(draft).merged.effective[0].raw_amount == "-120.01"
    dialog.close()
    reopened = LedgerAnalysisDialog(draft)
    qtbot.addWidget(reopened)
    reopened.draftChanged.connect(lambda value: store.save(org_id="local", user_id="user", project_id="p1", draft=value))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Cancel)
    before = deepcopy(reopened.current_draft())
    reopened.payment_delete.click()
    assert reopened.current_draft() == before
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
    reopened.payment_delete.click()
    assert not review_payments(reopened.current_draft()).merged.effective
    assert reopened.draft["lines"] == serialized_originals
    reopened.payment_restore.click()
    assert review_payments(reopened.current_draft()).merged.effective[0].raw_amount == "-120.01"
    assert not warnings and not submitted


def test_payment_actions_cannot_change_a_frozen_uncertain_command(qtbot, monkeypatch):
    command = {"idempotency_key": "frozen", "payload": {"original": True}}
    dialog = LedgerAnalysisDialog({**_draft(), "accounting_command": command})
    qtbot.addWidget(dialog)
    initial = deepcopy(dialog.current_draft())
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
    for action in ("correct", "delete", "restore", "keep", "source"):
        getattr(dialog, "payment_" + action).click()
    assert dialog.current_draft() == initial and dialog.draft["accounting_command"] == command


def test_permission_refresh_preserves_pending_receipt_but_not_revoked_authority(qtbot, qapp, monkeypatch, request):
    import threading
    import time
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QWidget

    from costflow.app.controllers.financial_ledger import FinancialLedgerMixin
    from costflow.workers.business_api_read_worker import FlowProjectionReadWorker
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
            self._v2_cloud_org_id = "local"
            self._v2_cloud_account_id = "user-7"
            self._v2_cloud_project_id = "project-7"
            self.permission_workers = []
        def _v2_retain_cloud_worker(self, worker):
            self.permission_workers.append(worker)
        def _v2_resume_pending_edit_authorization(self):
            pass

    window = Window()
    # This fixture owns deletion; qtbot's unconditional deleteLater would destroy
    # a live child even after a bounded cleanup timeout reports failure.
    snapshot = _permission_snapshot()
    _bind_permission_snapshot(window, snapshot, expires_at=time.monotonic()+30)
    identity = window._v2_financial_ledger_identity()
    entered, release = threading.Event(), threading.Event()
    terminal_release = threading.Event()
    terminal_timeouts = []
    original_run = FlowProjectionReadWorker.run

    def hold_after_publication(worker):
        original_run(worker)
        # loaded is emitted before run returns. Force that real Qt lifetime
        # boundary so the test cannot pass by winning a teardown race.
        if not terminal_release.wait(30):
            terminal_timeouts.append(worker._generation)

    monkeypatch.setattr(FlowProjectionReadWorker, "run", hold_after_publication)
    def load(*_a, **_k):
        entered.set()
        assert release.wait(5)
        return snapshot
    monkeypatch.setattr("costflow.services.business_api_read_models.load_business_permission_snapshot_for_desktop", load)
    cancelled = []
    window._v2_ledger_flow_return = {"pending": True}
    window._v2_financial_ledger_worker = SimpleNamespace(cancel=lambda: cancelled.append(True))
    try:
        assert window._v2_prefetch_business_permissions(("project-7",), force=True)
        try:
            qtbot.waitUntil(entered.is_set, timeout=5000)
            # Consecutive SSE events request a refresh without repeating scopes.
            assert window._v2_prefetch_business_permissions(force=True)
            assert window._v2_permission_snapshot_request[1] == ("project-7",)
            assert not window._v2_permission_decision("edit_business", scope={"project_id": "project-7"}).allowed
            assert window._v2_financial_ledger_identity() == identity
        finally:
            release.set()
            qtbot.waitUntil(lambda: window._v2_permission_snapshot_state != "loading", timeout=5000)
        assert not cancelled and window._v2_financial_ledger_identity() == identity
        assert window._v2_ledger_flow_return == {"pending": True}
        assert window._v2_permission_decision("edit_business", scope={"project_id": "project-7"}).allowed
        snapshot.snapshot_versions = {"": "permission_self:global:2", "project-7": "permission_self:project-7:2"}
        snapshot.decisions[("project-7", "edit_business")].allowed = False
        assert window._v2_prefetch_business_permissions(("project-7",), force=True)
        qtbot.waitUntil(lambda: window._v2_permission_snapshot_state == "ready", timeout=5000)
        assert window.permission_workers[-1].isRunning()  # A ready snapshot is not QThread completion.
        assert cancelled and window._v2_financial_ledger_identity() != identity
        assert "_v2_ledger_flow_return" not in window.__dict__
        assert not window._v2_permission_decision("edit_business", scope={"project_id": "project-7"}).allowed
        window._v2_set_permission_snapshot_unavailable("disconnected")
        assert window._v2_financial_ledger_identity()[5] is None
        assert not window._v2_permission_decision("edit_business", scope={"project_id": "project-7"}).allowed
    finally:
        proof = _dispose_permission_window(window, qapp, release, terminal_release)
        request.node.user_properties.append(("permission_thread_cleanup", json.dumps(proof, sort_keys=True)))
        assert not terminal_timeouts


@pytest.mark.parametrize("body_failure", [False, True])
def test_permission_thread_cleanup_destroys_owner_only_after_all_three_real_workers_stop(qtbot, qapp, body_failure):
    import threading
    from contextlib import nullcontext

    from PyQt6.QtWidgets import QWidget

    from costflow.workers.business_api_read_worker import (
        FlowProjectionReadWorker,
        ReadGenerationGuard,
    )

    window = QWidget()
    window.permission_workers = []
    release = threading.Event()
    entered = [threading.Event() for _ in range(3)]
    destroyed = []
    window.destroyed.connect(lambda: destroyed.append(True))
    for event in entered:
        def load(event=event):
            event.set()
            release.wait(5)
            return object()
        guard = ReadGenerationGuard()
        worker = FlowProjectionReadWorker(generation=guard.begin(), guard=guard, load=load, parent=window)
        window.permission_workers.append(worker)
        worker.start()
    workers = list(window.permission_workers)
    expected = pytest.raises(AssertionError, match="deliberate body failure") if body_failure else nullcontext()
    with expected:
        try:
            qtbot.waitUntil(lambda: all(event.is_set() for event in entered), timeout=5000)
            assert all(worker.isRunning() for worker in workers)
            if body_failure:
                raise AssertionError("deliberate body failure")
        finally:
            proof = _dispose_permission_window(window, qapp, release)
    assert proof["worker_count"] == 3 and proof["total_wait_budget_ms"] == 5000
    assert all(0 <= value <= 5000 for value in proof["native_wait_budgets_ms"])
    assert destroyed == [True] and sip.isdeleted(window)
    assert all(sip.isdeleted(worker) for worker in workers)


def test_permission_thread_cleanup_timeout_is_bounded_and_retains_live_owner(qtbot, qapp, monkeypatch):
    import threading

    from PyQt6.QtWidgets import QWidget

    from costflow.workers.business_api_read_worker import (
        FlowProjectionReadWorker,
        ReadGenerationGuard,
    )

    window = QWidget()
    release, entered = threading.Event(), threading.Event()
    def load():
        entered.set()
        release.wait(5)  # cancel cannot interrupt this deliberately blocked loader.
        return object()
    guard = ReadGenerationGuard()
    worker = FlowProjectionReadWorker(generation=guard.begin(), guard=guard, load=load, parent=window)
    window.permission_workers = [worker]
    budgets = []
    native_wait = worker.wait
    def observed_wait(budget):
        budgets.append(budget)
        return native_wait(budget)
    monkeypatch.setattr(worker, "wait", observed_wait)
    worker.start()
    try:
        qtbot.waitUntil(entered.is_set, timeout=5000)
        with pytest.raises(AssertionError, match="live QThread owner retained"):
            _dispose_permission_window(window, qapp, timeout_ms=50)
        assert len(budgets) == 1 and 0 <= budgets[0] <= 50
        assert worker.isRunning() and worker.parent() is window
        assert not sip.isdeleted(window) and not sip.isdeleted(worker)
        assert window in qapp._costflow_failed_cleanup_windows
    finally:
        # This is controlled cleanup of the negative case, not a retry that can
        # turn its timed-out exit into success.
        _dispose_permission_window(window, qapp, release)
    assert sip.isdeleted(window) and sip.isdeleted(worker)
    assert window not in qapp._costflow_failed_cleanup_windows
