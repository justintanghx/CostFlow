from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QWidget

from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.app.controllers.grid_interaction import GridInteractionMixin
from costflow.app.controllers.source_data import SourceDataMixin
from costflow.services.cloud_runtime import (
    canonical_content_hash,
    canonical_flow_content_hash,
)
from costflow.services.i18n import t
from costflow.views.grid_columns import GridRow, ViewMode
from costflow.views.parent_full_row_dialog import ParentFullRowDialog


class _GridModel:
    def __init__(self, rows: list[GridRow]) -> None:
        self._rows = rows

    def rows(self) -> list[GridRow]:
        return self._rows


class _Grid:
    def __init__(self, rows: list[GridRow]) -> None:
        self._model = _GridModel(rows)

    def grid_model(self) -> _GridModel:
        return self._model


class _CloudMenuWindow(GridInteractionMixin, SourceDataMixin):
    def __init__(self, mode: ViewMode, grid: _Grid) -> None:
        self._v2_view_mode = mode
        self._v2_dyn_grid = grid
        self._costflow_split_engine = None
        self._costflow_cost_codes = None
        self.opened_parent_rows = []

    def _v2_cloud_authority_active(self) -> bool:
        return True

    def _v2_grid_row_values_for_context(self, row_id: str, grid=None) -> dict:
        target = grid if grid is not None else self._v2_dyn_grid
        for row in target.grid_model().rows():
            if row.row_id == row_id:
                return {**row.raw_cells, **row.cells}
        return {}

    def _v2_open_parent_full_row_data(self, row_id: str, *, grid=None):
        self.opened_parent_rows.append((row_id, grid))


@pytest.mark.parametrize(
    ("mode", "grid_row_id"),
    (
        (ViewMode.FLOW, "split-leaf-1"),
        (ViewMode.COST_CODE, "cost-code-detail-1"),
        (ViewMode.SUPPLIER, "supplier-drilldown-leaf-1"),
    ),
)
def test_authoritative_split_leaf_offers_open_parent_full_row_in_every_leaf_view(
    mode: ViewMode,
    grid_row_id: str,
) -> None:
    leaf = GridRow(
        row_id=grid_row_id,
        record_id=7,
        level=3,
        source_key="speed_lark",
        record_key="record-1",
        source_row_id="split-leaf-1",
        parent_row_key="cost-code-header" if mode == ViewMode.COST_CODE else "",
        cells={"split_amount": "40.00"},
        raw_cells={
            "row_kind": "detail",
            "source_key": "speed_lark",
            "record_key": "record-1",
            "row_id": "split-leaf-1",
            "record_id": 7,
            "split_amount": "40.00",
            "__cloud_authoritative": True,
        },
    )
    grid = _Grid([leaf])
    window = _CloudMenuWindow(mode, grid)

    sections = window._v2_build_grid_context_extra_sections(
        leaf.row_id,
        "split_amount",
        grid=grid,
    )
    labels = [action[0] for section in sections for action in section.actions]

    assert t("ui.chrome.open_parent_full_row") in labels
    parent_action = next(
        action
        for section in sections
        for action in section.actions
        if action[0] == t("ui.chrome.open_parent_full_row")
    )
    parent_action[1]()
    assert window.opened_parent_rows == [(grid_row_id, grid)]


def test_authoritative_aggregate_row_does_not_fake_a_parent_flow_identity() -> None:
    aggregate = GridRow(
        row_id="supplier-total",
        record_id=-1,
        level=0,
        is_group=True,
        cells={"supplier_name": "Vendor"},
        raw_cells={"row_kind": "group", "__cloud_authoritative": True},
    )
    grid = _Grid([aggregate])
    window = _CloudMenuWindow(ViewMode.SUPPLIER, grid)

    sections = window._v2_build_grid_context_extra_sections(
        aggregate.row_id,
        "supplier_name",
        grid=grid,
    )

    assert t("ui.chrome.open_parent_full_row") not in [
        action[0] for section in sections for action in section.actions
    ]


def test_parent_dialog_keeps_parent_read_only_and_publishes_only_editable_leaves(qapp) -> None:
    edits: list[tuple[str, str, str, str]] = []
    refreshes: list[bool] = []
    dialog = ParentFullRowDialog(
        on_cell_edited=lambda *args: edits.append(args),
        on_authority_refresh=lambda: refreshes.append(True),
    )
    rows = [
        GridRow(
            row_id="leaf-a",
            record_id=7,
            level=3,
            source_key="speed_lark",
            record_key="record-1",
            source_row_id="leaf-a",
            cells={"recognized_project_name": "Project A", "split_amount": "40.00"},
            raw_cells={
                "source_key": "speed_lark",
                "record_key": "record-1",
                "row_id": "leaf-a",
                "is_leaf": True,
                "__cloud_authoritative": True,
            },
            editable_override={"recognized_project_name", "split_amount"},
        ),
        GridRow(
            row_id="leaf-b",
            record_id=7,
            level=3,
            source_key="speed_lark",
            record_key="record-1",
            source_row_id="leaf-b",
            cells={"recognized_project_name": "Project B", "split_amount": "60.00"},
            raw_cells={
                "source_key": "speed_lark",
                "record_key": "record-1",
                "row_id": "leaf-b",
                "is_leaf": True,
                "__cloud_authoritative": True,
            },
            editable_override={"recognized_project_name", "split_amount"},
        ),
    ]
    metadata = {
        row.row_id: {
            "entity_type": "split_row",
            "entity_id": row.row_id,
            "row_revision": str(index + 9),
            "field_mutations": {},
        }
        for index, row in enumerate(rows)
    }
    snapshot = SimpleNamespace(revision="73")
    source = {
        "source_type": "speed_lark",
        "record_key": "record-1",
        "canonical_fields": {
            "desc_project": "Original Project",
            "payee": "Original Vendor",
            "amount": "100.00",
        },
    }

    dialog.set_authoritative_record(
        source=source,
        snapshot=snapshot,
        rows=rows,
        row_metadata=metadata,
    )

    assert [row.row_id for row in dialog.grid.grid_model().rows()] == ["leaf-a", "leaf-b"]
    assert "Original Project" in dialog.parent_text()
    assert "Original Vendor" in dialog.parent_text()
    assert all(row.row_id != "record-1" for row in dialog.grid.grid_model().rows())
    assert dialog.authority_context(ViewMode.FLOW) == {
        "snapshot": snapshot,
        "row_metadata": metadata,
    }

    dialog.grid.cellEdited.emit("leaf-b", "split_amount", "60.00", "65.00")
    assert edits == [("leaf-b", "split_amount", "60.00", "65.00")]
    dialog.request_authority_refresh()
    assert refreshes == [True]


def _flow_record_payload() -> dict:
    leaves = [
        {
            "source_key": "speed_lark",
            "record_key": "record-1",
            "record_id": 7,
            "row_id": "leaf-a",
            "parent_row_id": "record-1-L2",
            "level": 3,
            "sort_order": 1,
            "is_leaf": True,
            "project_ids": ["project-a", "project-b"],
            "project_name": "Original Project",
            "cost_code": "01-00-0010",
            "recognized_project_id": "project-a",
            "recognized_project_state": "confirmed",
            "recognized_project_name": "Project A",
            "recognized_cost_code": "01-00-0010",
            "recognized_cost_code_state": "confirmed",
            "recognized_cost_code_desc": "English description",
            "recognized_cost_code_description": "English description",
            "split_amount": "40.00",
            "row_revision": 9,
            "flow_amount": "100.00",
            "raw_payee": "Original Vendor",
            "vendor_name": "Recognized Vendor",
            "flow_type": "Payment",
            "request_no": "REQ-1",
            "flow_status": "Approved",
            "include_in_dynamic": "yes",
            "contract_ids_json": [],
        },
        {
            "source_key": "speed_lark",
            "record_key": "record-1",
            "record_id": 7,
            "row_id": "leaf-b",
            "parent_row_id": "record-1-L2",
            "level": 3,
            "sort_order": 2,
            "is_leaf": True,
            "project_ids": ["project-a", "project-b"],
            "project_name": "Original Project",
            "cost_code": "01-00-0010",
            "recognized_project_id": "project-b",
            "recognized_project_state": "confirmed",
            "recognized_project_name": "Project B",
            "recognized_cost_code": "02-00-0010",
            "recognized_cost_code_state": "confirmed",
            "recognized_cost_code_desc": "Second description",
            "recognized_cost_code_description": "Second description",
            "split_amount": "60.00",
            "row_revision": 10,
            "flow_amount": "100.00",
            "raw_payee": "Original Vendor",
            "vendor_name": "Recognized Vendor",
            "flow_type": "Payment",
            "request_no": "REQ-1",
            "flow_status": "Approved",
            "include_in_dynamic": "yes",
            "contract_ids_json": [],
        },
    ]
    native = {
        "schema_version": "flow_record.v1",
        "projection_revision": 73,
        "generated_at": "2026-09-03T00:00:00+00:00",
        "project_ids": ["project-a", "project-b"],
        "details": leaves,
        "total_count": 2,
        "page_cursor": "exact-record",
        "source_complete": True,
        "empty_authority_verified": False,
    }
    candidate_sources = {
        "project_info": {
            "state": "ready",
            "options": [
                {"label": "Project A", "value": "Project A"},
                {"label": "Project B", "value": "Project B"},
            ],
            "revision": "projects:4",
            "message": "",
        },
        "vendor_master": {
            "state": "ready",
            "options": [{"label": "Recognized Vendor", "value": "Recognized Vendor"}],
            "revision": "vendors:5",
            "message": "",
        },
        "cost_code_dict": {
            "state": "ready",
            "options": [
                {
                    "label": "01-00-0010 English description",
                    "value": "01-00-0010",
                }
            ],
            "revision": "codes:6",
            "message": "",
        },
        "contract_ledger": {
            "state": "ready_empty",
            "options": [],
            "entries": [],
            "revision": "contracts:7",
            "message_key": "",
        },
    }
    provisional = normalize_runtime_snapshot(
        "flow",
        native,
        candidate_sources=candidate_sources,
    )
    full_hash = canonical_flow_content_hash(provisional["rows"])
    native.update(
        logical_hash=full_hash,
        base_total_count=2,
        base_logical_hash=full_hash,
        full_content_hash=full_hash,
        result_content_hash=full_hash,
        next_cursor="",
        has_more=False,
    )
    snapshot = normalize_runtime_snapshot(
        "flow",
        native,
        candidate_sources=candidate_sources,
    )
    payload = {
        "schema_version": "source_data.flow_record.v1",
        "source_key": "speed_lark",
        "record_key": "record-1",
        "record_id": 7,
        "projection_revision": "73",
        "event_sequence": 91,
        "source": {
            "source_type": "speed_lark",
            "record_key": "record-1",
            "canonical_fields": {
                "desc_project": "Original Project",
                "payee": "Original Vendor",
                "amount": "100.00",
            },
            "raw_fields": {"Request No": "REQ-1"},
            "provenance": {"source_batch_id": "batch-1"},
        },
        "snapshot": snapshot,
    }
    payload["content_hash"] = canonical_content_hash(payload)
    return payload


class _ParentFlowRecordService:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def read_flow_record(self, **identity):
        assert identity == {"source_key": "speed_lark", "record_key": "record-1"}
        return self.payload


class _ParentControllerWindow(
    CloudAuthorityMixin,
    GridInteractionMixin,
    SourceDataMixin,
    QWidget,
):
    def __init__(self, payload: dict, *, admin: bool = False) -> None:
        super().__init__()
        self._v2_cloud_account_id = "account-1"
        self._v2_cloud_org_id = "local"
        self._v2_cloud_transport_epoch = 3
        self._service = _ParentFlowRecordService(payload)
        self._admin = admin
        self.submitted = None

    def _v2_source_data_read_service(self):
        return self._service

    def _v2_cloud_authority_active(self) -> bool:
        return True

    def _v2_is_admin_user(self) -> bool:
        return self._admin

    def _v2_submit_scoped_authoritative_cell_edit(self, dialog, *args):
        self.submitted = (args, dialog.authority_context(ViewMode.FLOW))
        return True

    def _v2_grid_row_values_for_context(self, row_id: str, grid=None) -> dict:
        for row in grid.grid_model().rows():
            if row.row_id == row_id:
                return {**row.raw_cells, **row.cells}
        return {}


def test_controller_opens_exact_record_and_edits_from_dialog_owned_revision(qapp) -> None:
    payload = _flow_record_payload()
    source_leaf = GridRow(
        row_id="cost-code-detail-1",
        record_id=7,
        level=3,
        source_key="speed_lark",
        record_key="record-1",
        source_row_id="leaf-a",
        cells={"split_amount": "40.00"},
        raw_cells={
            "source_key": "speed_lark",
            "record_key": "record-1",
            "row_id": "leaf-a",
            "is_leaf": True,
            "row_kind": "detail",
            "__cloud_authoritative": True,
        },
    )
    grid = _Grid([source_leaf])
    window = _ParentControllerWindow(payload)

    dialog = window._v2_open_parent_full_row_data(source_leaf.row_id, grid=grid)

    assert dialog is not None and dialog.isVisible()
    loop = QEventLoop()
    dialog._source_data_worker.finished.connect(loop.quit)
    QTimer.singleShot(3000, loop.quit)
    loop.exec()
    qapp.processEvents()
    assert [row.row_id for row in dialog.grid.grid_model().rows()] == ["leaf-a", "leaf-b"]
    context = dialog.authority_context(ViewMode.FLOW)
    assert context["snapshot"].event_sequence == 91
    assert context["row_metadata"]["leaf-b"]["field_revisions"]["split_amount"] == 10
    dropdown = dialog.grid.grid_model().rows()[0].raw_cells["__cloud_dropdown_sources"]
    assert dropdown["recognized_project_name"]["state"] == "ready"
    assert "flow_amount" not in dialog.grid.grid_model().rows()[0].editable_override

    dialog.grid.cellEdited.emit("leaf-b", "split_amount", "60.00", "65.00")
    assert window.submitted[0] == ("leaf-b", "split_amount", "60.00", "65.00")
    assert window.submitted[1]["snapshot"] is context["snapshot"]
    assert window.submitted[1]["row_metadata"]["leaf-b"]["row_revision"] == "10"

    visible_ids = [row.row_id for row in dialog.grid.grid_model().rows()]
    dialog.grid.setCurrentIndex(dialog.grid.grid_model().index(1, 0))
    dialog.set_authority_loading()
    assert [row.row_id for row in dialog.grid.grid_model().rows()] == visible_ids
    assert dialog.grid.grid_model().rows()[dialog.grid.currentIndex().row()].row_id == "leaf-b"
    assert dialog.grid.isEnabled() is False
    dialog.set_authority_unavailable(RuntimeError("offline"))
    assert [row.row_id for row in dialog.grid.grid_model().rows()] == visible_ids
    assert dialog.grid.isEnabled() is False
    dialog.close()


def test_parent_full_row_failure_exposes_only_a_diagnostic_reference(
    qapp,
    capsys,
    monkeypatch,
) -> None:
    gate = threading.Event()
    record_key = "record-secret-identity"
    raw_error = "backend-secret-failure"

    class _FailingService:
        def read_flow_record(self, **_identity):
            assert gate.wait(2)
            raise RuntimeError(raw_error)

    monkeypatch.setattr(
        "costflow.views.parent_full_row_dialog.record_error_diagnostic",
        lambda *_args, **_kwargs: "diag-safe-123",
    )
    window = _ParentControllerWindow(_flow_record_payload())
    window._service = _FailingService()
    leaf = GridRow(
        row_id="leaf-failure",
        record_id=7,
        level=3,
        source_key="speed_lark",
        record_key=record_key,
        source_row_id="leaf-failure",
        raw_cells={
            "source_key": "speed_lark",
            "record_key": record_key,
            "row_id": "leaf-failure",
            "is_leaf": True,
            "__cloud_authoritative": True,
        },
    )

    dialog = window._v2_open_parent_full_row_data(
        leaf.row_id,
        grid=_Grid([leaf]),
    )

    assert dialog is not None
    loop = QEventLoop()
    dialog._source_data_worker.finished.connect(loop.quit)
    gate.set()
    QTimer.singleShot(3000, loop.quit)
    loop.exec()
    qapp.processEvents()

    captured = capsys.readouterr()
    terminal_output = captured.out + captured.err
    assert record_key not in terminal_output
    assert raw_error not in terminal_output
    assert t("dlg.parent_full_row.unavailable") in dialog.status_label.text()
    assert "diag-safe-123" in dialog.status_label.text()
    dialog.close()


def test_admin_parent_dialog_keeps_source_amount_readonly_and_split_editable(qapp) -> None:
    payload = _flow_record_payload()
    window = _ParentControllerWindow(payload, admin=True)
    dialog = ParentFullRowDialog(parent=window)
    identity = window._v2_parent_full_row_identity(
        _Grid(
            [
                GridRow(
                    row_id="leaf-a",
                    record_id=7,
                    level=3,
                    source_key="speed_lark",
                    record_key="record-1",
                    source_row_id="leaf-a",
                    raw_cells={
                        "source_key": "speed_lark",
                        "record_key": "record-1",
                        "row_id": "leaf-a",
                        "is_leaf": True,
                        "__cloud_authoritative": True,
                    },
                )
            ]
        ),
        "leaf-a",
    )
    assert identity is not None
    dialog._source_data_generation = 1
    request_identity = window._v2_parent_full_row_request_identity(dialog, identity)
    dialog._source_data_request_identity = request_identity

    window._v2_accept_parent_full_row_payload(
        dialog,
        identity,
        payload,
        generation=1,
        request_identity=request_identity,
    )

    first = dialog.grid.grid_model().rows()[0]
    metadata = dialog.authority_context(ViewMode.FLOW)["row_metadata"]["leaf-a"]
    assert "flow_amount" not in first.editable_override
    assert "flow_amount" not in metadata["field_mutations"]
    assert "split_amount" in first.editable_override
    assert metadata["field_mutations"]["split_amount"]["entity_type"] == "split_row"
    dialog.close()


def test_mutation_refresh_prefers_dialog_owned_exact_record_hook() -> None:
    class _Dialog:
        def __init__(self) -> None:
            self.refreshes = 0

        def request_authority_refresh(self) -> None:
            self.refreshes += 1

    class _Window(CloudAuthorityMixin):
        def __init__(self) -> None:
            self.scoped_fallbacks = 0

        def _v2_request_scoped_workbench_bundle(self, _dialog) -> None:
            self.scoped_fallbacks += 1

    dialog = _Dialog()
    window = _Window()

    window._v2_refresh_scoped_dialog_after_mutation(
        {"context": {"refresh_scoped_dialog": dialog}}
    )

    assert dialog.refreshes == 1
    assert window.scoped_fallbacks == 0


def test_exact_record_result_is_not_published_after_session_transport_changes(qapp) -> None:
    payload = _flow_record_payload()
    window = _ParentControllerWindow(payload)
    dialog = ParentFullRowDialog(parent=window)
    identity = window._v2_parent_full_row_identity(
        _Grid(
            [
                GridRow(
                    row_id="leaf-a",
                    record_id=7,
                    level=3,
                    source_key="speed_lark",
                    record_key="record-1",
                    source_row_id="leaf-a",
                    raw_cells={
                        "source_key": "speed_lark",
                        "record_key": "record-1",
                        "row_id": "leaf-a",
                        "is_leaf": True,
                        "__cloud_authoritative": True,
                    },
                )
            ]
        ),
        "leaf-a",
    )
    assert identity is not None
    dialog._source_data_generation = 1
    request_identity = window._v2_parent_full_row_request_identity(dialog, identity)
    dialog._source_data_request_identity = request_identity
    window._v2_cloud_transport_epoch += 1

    window._v2_accept_parent_full_row_payload(
        dialog,
        identity,
        payload,
        generation=1,
        request_identity=request_identity,
    )

    assert dialog.grid.grid_model().rows() == []
    assert dialog.authority_context(ViewMode.FLOW) == {}
    dialog.close()
