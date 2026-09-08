from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QWidget

from costflow.app.controllers.grid_interaction import GridInteractionMixin
from costflow.app.main_window import MainWindow
from costflow.services.i18n import t_for_language
from costflow.services.off_process_cost import payment_id_for
from costflow.services.off_process_payment_edit import payment_actions
from costflow.views.off_process_payment_dialog import OffProcessPaymentDialog
from costflow.views.presenter import build_off_process_rows_from_source


def _source_row() -> dict:
    return {
        "id": "legacy-1",
        "off_process_cost_id": "11111111-1111-1111-1111-111111111111",
        "project_name": "Alpha",
        "cost_code": "01-100",
        "amount": "5000",
        "cost_item": "Permit",
        "cost_desc": "City fee",
        "payee": "City",
        "pay_date": "20260715",
        "include_in_dynamic": "yes",
        "payments": [
            {
                "payment_id": "p1",
                "amount": "1200",
                "paid_at": "2026-07-15",
                "revision": 7,
            },
            {
                "payment_id": "p2",
                "amount": "800",
                "paid_at": "2026-07-16",
                "revision": 3,
            },
        ],
    }


def test_presenter_keeps_parent_once_and_attaches_authoritative_child_payments() -> None:
    rows = build_off_process_rows_from_source([_source_row()])

    assert [row.row_id for row in rows] == ["offproc-legacy-1", "offproc-"]
    assert rows[0].cells["op_amount"] == "5000"
    assert rows[0].cells["op_paid_amount"] == "2000.0"
    assert "op_paid_amount" not in rows[0].editable_override
    assert [item["amount"] for item in rows[0].raw_cells["off_process_payments"]] == [
        "1200",
        "800",
    ]


def test_off_process_contract_column_renders_scoped_choices_and_exports(loaded_window):
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.views.grid import _cloud_dropdown_contract
    from costflow.views.grid_columns import ViewMode, visible_columns

    source = {**_source_row(), "project_id": "project-1", "revision": 4,
              "contract_ids": ["contract-1"], "cost_code": "01-11-0010"}
    catalog = {"state": "ready", "revision": "7", "entries": [
        {"id": "contract-1", "label": "Alpha | Plumbing | Vendor | 5000", "name": "Plumbing",
         "vendor": "Vendor", "total_amount": 5000, "resolved": True,
         "project_id": "project-2", "lines": [{"project_id": "project-1", "scope_cost_code": "01-11-0000"}]},
        {"id": "other", "label": "Other project", "project_id": "project-2", "lines": []},
        {"id": "wrong-code", "label": "Wrong specialty", "project_id": "project-1",
         "lines": [{"project_id": "project-1", "scope_cost_code": "26-01-0000"}]},
    ]}
    payload = normalize_runtime_snapshot("off_process_cost", {"rows": [source], "source_complete": True},
                                         candidate_sources={"contract_ledger": catalog})
    snapshot = SimpleNamespace(rows=payload["rows"], payload=payload, presentation=payload["presentation"])
    rows, flat, metadata = loaded_window._v2_cloud_grid_rows_with_metadata(snapshot, ViewMode.OFF_PROCESS_COST)
    columns = visible_columns(ViewMode.OFF_PROCESS_COST)
    assert [column.key for column in columns][:3] == ["op_project", "op_attributed_contract", "op_cost_code"]
    assert "Plumbing" in rows[0].cells["op_attributed_contract"]
    assert rows[0].semantic_edit_values["op_attributed_contract"] == "contract-1"
    options, state, _message = _cloud_dropdown_contract(rows[0], "op_attributed_contract")
    assert state == "ready"
    assert [option.semantic_value for option in options] == ["contract-1"]
    assert metadata[rows[0].row_id]["field_mutations"]["op_attributed_contract"]["entity_id"] == "legacy-1"
    grid = loaded_window._v2_dyn_grid
    grid.apply_authoritative_rows(rows=rows, mode=ViewMode.OFF_PROCESS_COST, hidden_keys=set(), flat_layout=flat,
                                  footer=None, frozen_count=0, collapsed_groups=set())
    exported = grid.export_snapshot("Off-process costs", language="en")
    index = next(index for index, column in enumerate(exported.columns) if column.key == "op_attributed_contract")
    assert "Plumbing" in exported.rows[0][index].value


def test_payment_dialog_waits_for_atomic_save_ack_and_preserves_failed_input(qapp):
    saved = []
    dialog = OffProcessPaymentDialog(
        [{"payment_id": "p1", "amount": "1200", "revision": 7},
         {"payment_id": "p2", "amount": "800", "revision": 3}],
        on_save=lambda rows: saved.append(rows) or True, on_delete=lambda row: True,
    )
    dialog.show()
    assert dialog.locate_payment("p2") and dialog.table.currentRow() == 1
    assert not dialog.locate_payment("deleted")
    assert not saved
    dialog.table.item(0, 2).setText("1250")
    dialog.add_button.click()
    dialog.table.item(2, 2).setText("300")
    dialog.save_button.click()
    assert len(saved) == 1
    assert [(row.get("payment_id"), row["amount"]) for row in saved[0]] == [("p1", "1250"), (None, "300")]
    assert saved[0][0]["revision"] == 7
    assert dialog.isVisible() and not dialog.save_button.isEnabled()
    dialog.save_button.click()
    assert len(saved) == 1
    dialog.mutation_state_changed("failed", "Conflict; input retained")
    assert dialog.save_button.isEnabled() and dialog.table.item(0, 2).text() == "1250"
    assert "Conflict" in dialog.status.text()
    dialog.save_button.click()
    assert len(saved) == 2
    dialog.mutation_state_changed("pending")
    assert dialog.isVisible() and not dialog.save_button.isEnabled() and dialog.status.text()
    dialog.mutation_state_changed("completed")
    assert not dialog.isVisible() and dialog.result() == dialog.DialogCode.Accepted
    dialog.deleteLater()


def test_payment_dialog_removes_cloud_row_only_after_delete_ack_and_cancel_does_not_submit(qapp):
    deleted = []
    dialog = OffProcessPaymentDialog(
        [{"payment_id": "p1", "amount": 0, "revision": 7}],
        on_save=lambda rows: pytest.fail("closing must not save"),
        on_delete=lambda row: deleted.append(row) or True,
    )
    assert dialog.table.item(0, 2).text() == "0"
    assert not dialog._changed(dialog._row_payload(0), {"payment_id": "p1", "amount": 0, "revision": 7})
    dialog.table.selectRow(0)
    dialog.delete_button.click()
    assert len(deleted) == 1 and deleted[0]["revision"] == 7 and dialog.table.rowCount() == 1
    dialog.mutation_state_changed("failed", "Not deleted")
    assert dialog.table.rowCount() == 1 and dialog.delete_button.isEnabled()
    dialog.delete_button.click()
    dialog.mutation_state_changed("completed")
    assert dialog.table.rowCount() == 0
    dialog.add_button.click()
    dialog.table.item(0, 2).setText("100")
    dialog.reject()
    assert len(deleted) == 2
    dialog.deleteLater()


def test_payment_detail_controller_routes_one_batch_without_full_grid_refresh(qapp, monkeypatch):
    class Harness(QWidget):
        pass

    source = _source_row()
    parent = source["off_process_cost_id"]
    for row in source["payments"]:
        row["idempotency_key"] = row["payment_id"]
        row["payment_id"] = payment_id_for(parent, row["idempotency_key"])
    rows = build_off_process_rows_from_source([source])
    grid = SimpleNamespace(grid_model=lambda: SimpleNamespace(rows=lambda: rows))
    captured = []
    harness = Harness()
    harness._v2_cloud_org_id, harness._v2_cloud_account_id = "org", "alice"
    harness._v2_submit_authoritative_action_batch = lambda actions, **kwargs: captured.append((actions, kwargs)) or True
    harness._v2_refresh_grid = lambda: pytest.fail("the old full refresh must not run")

    def capture_exec(dialog):
        dialog.table.item(0, 2).setText("1250")
        dialog.add_button.click()
        dialog.table.item(2, 2).setText("25")
        dialog.save_button.click()
        assert len(captured) == 1 and captured[0][1]["mutation_dialog"] is dialog
        actions = captured[0][0]
        assert len(actions) == 2
        assert actions[0]["expected_revision"] == 7 and not actions[0]["create"]
        assert actions[0]["payload"]["idempotency_key"] == "p1"
        assert actions[1]["create"] and actions[1]["entity_id"] != "new"
        assert all(a["metadata_row_id"] == "offproc-legacy-1" for a in actions)
        dialog.mutation_state_changed("failed", "Rejected")
        harness._v2_cloud_account_id = "bob"
        dialog.save_button.click()
        assert len(captured) == 1 and dialog.save_button.isEnabled() and dialog.status.text()
        return 0

    monkeypatch.setattr(OffProcessPaymentDialog, "exec", capture_exec)
    GridInteractionMixin._v2_show_off_process_payment_details(harness, grid, "offproc-legacy-1")
    harness.deleteLater()


def test_payment_edit_uses_published_identity_and_child_revision():
    parent, key = "11111111-1111-1111-1111-111111111111", "payment-one"
    payment_id = payment_id_for(parent, key)
    payment = {"payment_id": payment_id, "idempotency_key": key, "revision": 7, "amount": "-25.50"}
    action = payment_actions(parent, "row", [payment])[0]
    assert action["entity_id"] == payment_id and action["expected_revision"] == 7
    assert action["payload"]["amount"] == "-25.50"
    assert payment_actions(parent, "row", [payment], delete=True)[0]["entity_id"] == payment_id
    for invalid in ({**payment, "revision": None}, {**payment, "idempotency_key": ""}, {**payment, "amount": "NaN"}):
        with pytest.raises(ValueError):
            payment_actions(parent, "row", [invalid])


@pytest.mark.parametrize("reject", [False, True, "conflict"])
def test_payment_window_entry_stays_responsive_and_keeps_surface_until_ack(loaded_window, qapp, monkeypatch, reject):
    import threading
    import time

    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_view_authority import (
        _Conflict,
        _Envelope,
        _hash,
        _Manifest,
        _payload,
        _row,
        _Runtime,
        _Scope,
        _wait_until,
    )

    window = loaded_window
    scope = _Scope("acct", "org", "project", "off_process_cost")
    parent = "11111111-1111-1111-1111-111111111111"
    payments = [{"payment_id": payment_id_for(parent, "one"), "idempotency_key": "one", "revision": 7, "amount": "1200"}]
    payload = _payload(scope, rows=[_row("offproc-cost", entity_type="off_process_cost", entity_id="cost", row_revision="3",
        values={"op_amount": "5000", "op_paid_amount": "1200", "off_process_cost_id": parent, "off_process_payments": payments})])
    runtime = _Runtime({scope.view_key: _Envelope(_Manifest(scope, "r1", _hash(payload), 7), payload)})
    release, started = threading.Event(), threading.Event()
    calls, threads = [], []

    def submit(commands):
        calls.append(tuple(commands))
        threads.append(threading.get_ident())
        started.set()
        assert release.wait(5), "UI did not release the test request"
        if reject == "conflict":
            raise _Conflict()
        if reject:
            error = RuntimeError("payment rejected")
            error.status_code = 422
            raise error
        return tuple(SimpleNamespace(revision="8", content_hash="confirmed", event_sequence=8) for _ in commands)

    runtime.submit_mutations = submit
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                      authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.OFF_PROCESS_COST
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=8)
    grid = window._v2_dyn_grid
    refreshes = []
    monkeypatch.setattr(window, "_v2_request_authoritative_view", lambda **kwargs: refreshes.append(kwargs))
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda: pytest.fail("full grid refresh"))
    window._v2_cloud_conflict_resolver = lambda *args: pytest.fail("a payment batch must not offer a single-field override")

    def interact(dialog):
        dialog.show()
        assert dialog.table.rowCount() == 1
        dialog.table.item(0, 2).setText("1250")
        dialog.add_button.click()
        dialog.table.item(1, 2).setText("25")
        before = time.perf_counter()
        dialog.save_button.click()
        assert time.perf_counter() - before < 0.2
        try:
            assert _wait_until(qapp, started.is_set, timeout=3)
            assert dialog.isVisible() and not dialog.save_button.isEnabled()
            assert grid.grid_model().rows()[0].cells["op_paid_amount"] == "1,200.00"
            assert not refreshes
        finally:
            release.set()
        assert _wait_until(qapp, lambda: bool(refreshes), timeout=5)
        assert refreshes == [{"preserve_verified_surface": True}]
        if reject:
            assert dialog.isVisible() and dialog.save_button.isEnabled() == (reject != "conflict")
            assert dialog.table.item(0, 2).text() == "1250" and dialog.status.text()
            if reject == "conflict":
                dialog.save_button.click()
                assert len(calls) == 1 and not dialog.delete_button.isEnabled()
            dialog.reject()
        else:
            assert not dialog.isVisible() and dialog.result() == dialog.DialogCode.Accepted
        return dialog.result()

    monkeypatch.setattr(OffProcessPaymentDialog, "exec", interact)
    try:
        window._v2_show_off_process_payment_details(grid, "offproc-cost")
    finally:
        release.set()
    assert len(calls) == 1 and len(calls[0]) == 2 and threads != [threading.get_ident()]
    assert [command.expected_revision for command in calls[0]] == ["7", "0"]
    assert calls[0][0].entity_id == payments[0]["payment_id"]


def test_paid_cell_double_click_and_context_action_open_details_only(qapp) -> None:
    calls: list[tuple[object, str]] = []
    grid = object()
    harness = SimpleNamespace(
        _v2_dyn_grid=grid,
        _costflow_cost_codes=None,
        _costflow_split_engine=None,
        _v2_view_mode=None,
        _v2_show_off_process_payment_details=lambda actual_grid, row_id: calls.append(
            (actual_grid, row_id)
        ),
        _v2_row_id_to_record_id=lambda _row_id: -1,
        _v2_record_id_for_grid_row=lambda _grid, _row_id: -1,
        _v2_source_data_context_actions=lambda _grid, _row_id: [],
        _v2_cloud_authority_active=lambda: False,
    )

    MainWindow._v2_on_row_double_clicked(harness, "offproc-legacy-1", "op_amount")
    assert calls == []
    MainWindow._v2_on_row_double_clicked(harness, "offproc-legacy-1", "op_paid_amount")
    assert calls == [(grid, "offproc-legacy-1")]

    sections = GridInteractionMixin._v2_build_grid_context_extra_sections(
        harness,
        "offproc-legacy-1",
        "op_amount",
        grid=grid,
    )
    matching = [
        action
        for section in sections
        for action in section.actions
        if action[0] in {"查看支付明细", "View Payment Details"}
    ]
    assert len(matching) == 1
    matching[0][1]()
    assert calls[-1] == (grid, "offproc-legacy-1")


def test_payment_dialog_i18n_surface_has_no_chinese_in_english() -> None:
    keys = (
        "dlg.off_process_payment.title",
        "dlg.off_process_payment.date",
        "dlg.off_process_payment.payee",
        "dlg.off_process_payment.amount",
        "dlg.off_process_payment.link",
        "dlg.off_process_payment.add",
        "dlg.off_process_payment.save",
        "dlg.off_process_payment.delete",
        "dlg.off_process_payment.saving",
        "dlg.off_process_payment.pending",
        "dlg.off_process_payment.waiting",
        "dlg.off_process_payment.resolved_elsewhere",
        "dlg.off_process_payment.deleted",
        "dlg.off_process_payment.not_submitted",
        "dlg.off_process_payment.identity_missing",
        "dlg.off_process_payment.invalid_amount",
        "dlg.off_process_payment.conflict",
    )
    assert all(not re.search(r"[\u4e00-\u9fff]", t_for_language(key, "en")) for key in keys)
    assert t_for_language("dlg.off_process_payment.title", "zh") == "支付明细"
