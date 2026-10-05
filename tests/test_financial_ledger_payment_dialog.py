import json
from copy import deepcopy

from PyQt6.QtWidgets import QInputDialog, QMessageBox

from costflow.services.financial_ledger_adjustments import review_payments
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.services.i18n import t
from costflow.views.financial_ledger_dialog import LedgerAnalysisDialog
from tests.test_financial_ledger_dialog import _draft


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


def test_permission_refresh_preserves_pending_receipt_but_not_revoked_authority(qtbot, monkeypatch):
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
    qtbot.addWidget(window)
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
        release.set()
        terminal_release.set()
        for worker in window.permission_workers:
            worker.cancel()
        stopped = [worker.wait(5000) for worker in window.permission_workers]
        assert all(stopped), "owned permission QThreads must stop before QWidget teardown"
        assert not terminal_timeouts
