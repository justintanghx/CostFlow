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
from costflow.services.financial_ledger import PaymentLine, group_flow_leaves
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
    dialog = window._v2_financial_ledger_dialog = LedgerAnalysisDialog(draft, window)
    qtbot.addWidget(dialog)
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
