from __future__ import annotations

import re
from types import SimpleNamespace

from PyQt6.QtWidgets import QWidget

from costflow.app.controllers.grid_interaction import GridInteractionMixin
from costflow.app.main_window import MainWindow
from costflow.services import business_api_master_mutations as mutation_module
from costflow.services.business_api_master_mutations import (
    BusinessApiOffProcessPaymentMutationAdapter,
)
from costflow.services.i18n import t_for_language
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


def test_payment_dialog_sends_only_changed_and_new_rows_and_deletes_selected(
    qapp,
) -> None:
    saved: list[dict[str, object]] = []
    deleted: list[dict[str, object]] = []
    dialog = OffProcessPaymentDialog(
        [
            {
                "payment_id": "p1",
                "paid_at": "2026-07-15",
                "payee": "City",
                "amount": "1200",
                "source_link": "https://example.invalid/p1",
                "revision": 7,
            },
            {
                "payment_id": "p2",
                "paid_at": "2026-07-16",
                "payee": "County",
                "amount": "800",
                "revision": 3,
            },
        ],
        on_save=lambda payload: saved.append(dict(payload)),
        on_delete=lambda payload: deleted.append(dict(payload)),
    )

    dialog.table.item(0, 2).setText("1250")
    dialog.add_button.click()
    new_row = dialog.table.rowCount() - 1
    dialog.table.item(new_row, 0).setText("2026-07-17")
    dialog.table.item(new_row, 1).setText("State")
    dialog.table.item(new_row, 2).setText("300")
    dialog.save_button.click()

    assert [(row.get("payment_id"), row["amount"]) for row in saved] == [
        ("p1", "1250"),
        (None, "300"),
    ]
    assert saved[0]["revision"] == 7
    assert all(row.get("payment_id") != "p2" for row in saved)

    dialog.table.selectRow(1)
    dialog.delete_button.click()
    assert deleted == [
        {
            "payment_id": "p2",
            "paid_at": "2026-07-16",
            "payee": "County",
            "amount": "800",
            "revision": 3,
            "source_link": "",
        }
    ]


def test_payment_detail_controller_routes_typed_changes_and_refreshes(qapp, monkeypatch) -> None:
    class Harness(QWidget):
        pass

    rows = build_off_process_rows_from_source([_source_row()])
    grid = SimpleNamespace(grid_model=lambda: SimpleNamespace(rows=lambda: rows))
    captured: dict[str, object] = {"saved": [], "deleted": [], "refreshes": 0}

    def capture_exec(dialog: OffProcessPaymentDialog) -> int:
        captured["rows"] = dialog.table.rowCount()
        captured["revision_visible"] = any(
            "revision" in dialog.table.horizontalHeaderItem(index).text().casefold()
            for index in range(dialog.table.columnCount())
        )
        dialog.table.item(0, 2).setText("1250")
        dialog.save_button.click()
        dialog.table.selectRow(1)
        dialog.delete_button.click()
        return 0

    class Adapter:
        def __init__(self, *_args) -> None:
            pass

        def save_payment(self, **kwargs) -> None:
            captured["saved"].append(kwargs)

        def delete_payment(self, payment) -> None:
            captured["deleted"].append(dict(payment))

    monkeypatch.setattr(OffProcessPaymentDialog, "exec", capture_exec)
    monkeypatch.setattr(
        mutation_module,
        "BusinessApiOffProcessPaymentMutationAdapter",
        Adapter,
    )
    harness = Harness()
    harness._costflow_db = object()
    harness._costflow_cloud = object()
    harness._v2_refresh_grid = lambda: captured.__setitem__(
        "refreshes", int(captured["refreshes"]) + 1
    )

    GridInteractionMixin._v2_show_off_process_payment_details(harness, grid, "offproc-legacy-1")

    assert captured["rows"] == 2
    assert captured["revision_visible"] is False
    assert captured["saved"] == [
        {
            "off_process_cost_id": "11111111-1111-1111-1111-111111111111",
            "payment": {
                "payment_id": "p1",
                "amount": "1250",
                "paid_at": "2026-07-15",
                "payee": "",
                "source_link": "",
                "revision": 7,
            },
        }
    ]
    assert captured["deleted"][0]["payment_id"] == "p2"
    assert captured["refreshes"] == 2


def test_payment_adapter_preserves_revision_and_idempotency(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    client = SimpleNamespace(
        is_available=lambda: True,
        commit_mutation=lambda payload: calls.append(payload),
    )
    monkeypatch.setattr(
        mutation_module,
        "build_business_api_client_from_cloud",
        lambda *_args: client,
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.invalidate_all_read_model_caches",
        lambda _db: None,
    )
    adapter = BusinessApiOffProcessPaymentMutationAdapter(object(), object())

    payment = {
        "payment_id": "p1",
        "revision": 7,
        "amount": "1250",
        "paid_at": "2026-07-15",
        "payee": "City",
        "source_link": "https://example.invalid/p1",
    }
    adapter.save_payment(off_process_cost_id="parent-1", payment=payment)
    adapter.delete_payment(payment)
    adapter.save_payment(off_process_cost_id="parent-1", payment={"amount": "25"})

    assert calls[0]["operation"] == "upsert"
    assert calls[0]["entity_type"] == "off_process_payment"
    assert calls[0]["base_revision"] == 7
    assert calls[0]["payload"]["idempotency_key"] == "p1"
    assert calls[0]["payload"]["off_process_cost_id"] == "parent-1"
    assert calls[1]["operation"] == "delete"
    assert calls[1]["entity_id"] == "p1"
    assert calls[1]["base_revision"] == 7
    assert calls[2]["entity_id"] != "new"
    assert calls[2]["entity_id"]
    assert calls[2]["payload"]["idempotency_key"]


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
    )
    assert all(not re.search(r"[\u4e00-\u9fff]", t_for_language(key, "en")) for key in keys)
    assert t_for_language("dlg.off_process_payment.title", "zh") == "支付明细"
