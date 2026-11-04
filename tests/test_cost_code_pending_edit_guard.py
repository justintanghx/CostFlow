"""Reject unsupported pending-cost edits before optimistic UI or durable writes."""

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.app.controllers.editing import EditingMixin
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.i18n import t
from costflow.views.grid import Grid, GridModel, GridRow
from costflow.views.grid_columns import ViewMode

PENDING = "subject_unincurred_dynamic_cost"


def _legacy_row(level, *, editable=True, is_group=True):
    """A retained server snapshot may still advertise a forbidden L3 write."""
    return {
        "row_key": f"scope-{level}",
        "is_group": is_group,
        "cost_code_level": level,
        "level": level,
        "values": {PENDING: "100"},
        "editable_fields": [PENDING] if editable else [],
        "field_mutations": {
            PENDING: {
                "operation": "upsert",
                "entity_type": "cost_code_override",
                "entity_id": f"project:code-{level}:unincurred",
                "field_key": PENDING,
                "revision_scope": "row",
                "payload": {
                    "project_id": "project",
                    "cost_code": f"code-{level}",
                    "cost_code_level": level,
                    "field_key": "unincurred",
                },
            }
        },
        "row_revision": "7",
        "field_revisions": {PENDING: "7"},
    }


class _Window(CloudAuthorityMixin):
    def __init__(self, rows):
        self._v2_cloud_runtime = object()
        self._v2_view_mode = ViewMode.COST_CODE
        self._v2_cloud_snapshot = SimpleNamespace(
            rows=rows, revision="7", presentation={}, payload={},
            scope=SimpleNamespace(
                account_id="acct", org_id="org", project_id="project",
                project_ids=("project",), view_key="cost_code",
            ),
        )
        self._v2_cloud_row_metadata = {row["row_key"]: row for row in rows}
        self._v2_cloud_mutation_context = {}
        self.lbl_table_hint = QLabel()
        self.commands = []

    def _v2_dispatch_authoritative_mutation(self, command):
        self.commands.append(command)
        return True


@pytest.mark.parametrize("level,is_group", [(3, True), (0, True), (2, False)])
def test_retained_snapshot_cannot_offer_unsupported_pending_edit(qapp, level, is_group):
    source = _legacy_row(level, is_group=is_group)
    window = _Window([source])
    rows, _, metadata = window._v2_cloud_grid_rows_with_metadata(
        window._v2_cloud_snapshot, ViewMode.COST_CODE,
    )
    model = GridModel()
    model.set_view_mode(ViewMode.COST_CODE)
    model.set_rows(rows)
    column = next(i for i, col in enumerate(model.columns()) if col.key == PENDING)
    index = model.index(0, column)
    old_value = model.data(index, Qt.ItemDataRole.EditRole)

    assert not model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert not model.setData(index, "999")
    assert model.data(index, Qt.ItemDataRole.EditRole) == old_value
    assert PENDING not in metadata[source["row_key"]]["field_mutations"]
    assert window.commands == []
    # Adaptation must not mutate the retained authoritative snapshot itself.
    assert PENDING in source["field_mutations"]
    if level == 3:
        assert model.data(index, Qt.ItemDataRole.ToolTipRole) == t("ui.edit.pending.level_required")


@pytest.mark.parametrize("level", [1, 2])
def test_supported_pending_edit_keeps_grid_and_permission_contract(qapp, level):
    source = _legacy_row(level)
    window = _Window([source])
    rows, _, metadata = window._v2_cloud_grid_rows_with_metadata(
        window._v2_cloud_snapshot, ViewMode.COST_CODE,
    )
    model = GridModel()
    model.set_view_mode(ViewMode.COST_CODE)
    model.set_rows(rows)
    column = next(i for i, col in enumerate(model.columns()) if col.key == PENDING)
    index = model.index(0, column)
    assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
    commands = []
    assert window._v2_submit_authoritative_cell_edit(
        source["row_key"], PENDING, "100", "250", commands_out=commands,
        authority_snapshot=window._v2_cloud_snapshot,
        authority_meta=metadata[source["row_key"]],
    )
    assert len(commands) == 1
    assert commands[0].payload["new_value"] == "250"
    assert commands[0].payload["cost_code_level"] == level

    model.set_business_read_only(True)
    assert not model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert not model.setData(index, "999")
    model.set_business_read_only(False)
    readonly_source = _legacy_row(level, editable=False)
    window._v2_cloud_snapshot.rows = [readonly_source]
    readonly_rows, _, _ = window._v2_cloud_grid_rows_with_metadata(
        window._v2_cloud_snapshot, ViewMode.COST_CODE,
    )
    model.set_rows(readonly_rows)
    assert not model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert not model.setData(index, "999")


def test_old_l3_descriptor_single_edit_has_visible_rejection_without_pending_write(qapp):
    source = _legacy_row(3)
    window = _Window([source])
    assert window._v2_submit_authoritative_cell_edit(
        source["row_key"], PENDING, "100", "999",
        authority_snapshot=window._v2_cloud_snapshot, authority_meta=source,
    )
    assert window.commands == []
    assert window._v2_cloud_mutation_context == {}
    assert window.lbl_table_hint.text() == t("ui.edit.pending.level_required")


@pytest.mark.parametrize("descriptor_level", [3, None])
def test_stale_editable_l3_grid_restores_optimistic_value_without_submitting(qapp, tmp_path, descriptor_level):
    class Surface(_Window, EditingMixin):
        _v2_silent_undo = False

    source = _legacy_row(3)
    if descriptor_level is None:
        source["field_mutations"][PENDING]["payload"].pop("cost_code_level")
    window = Surface([source])
    store = PendingHistoryStore(tmp_path)
    window._v2_undo_stack = SimpleNamespace(store=store)
    grid = Grid()
    window._v2_dyn_grid = grid
    grid.set_view_mode(ViewMode.COST_CODE)
    grid.set_rows([GridRow(
        row_id=source["row_key"], record_id=-1, level=0, is_group=True, cost_code_level=3,
        cells={PENDING: "100.00"}, raw_cells={PENDING: 100}, editable_override={PENDING},
    )])
    grid.cellEdited.connect(window._v2_on_cell_edited)
    try:
        model = grid.grid_model()
        column = next(i for i, col in enumerate(model.columns()) if col.key == PENDING)
        index = model.index(0, column)
        assert model.setData(index, "999")
        row = model.rows()[0]
        assert row.cells[PENDING] == "100.00"
        assert row.raw_cells[PENDING] == 100
        assert row.semantic_edit_values[PENDING] == "100.00"
        assert window.commands == []
        assert window._v2_cloud_mutation_context == {}
        assert store.read_all(("org", "acct")) == ()
        assert not store.path.exists()
        assert window.lbl_table_hint.text() == t("ui.edit.pending.level_required")
    finally:
        grid.close()
        grid.deleteLater()
        window.lbl_table_hint.deleteLater()
        qapp.processEvents()


def test_paste_with_old_l3_descriptor_rejects_batch_without_partial_dispatch(qapp, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.warning",
        lambda _parent, _title, message: warnings.append(message),
    )
    window = _Window([_legacy_row(1), _legacy_row(3)])
    assert not window._v2_submit_authoritative_cell_edits([
        ("scope-1", PENDING, "100", "200"),
        ("scope-3", PENDING, "100", "999"),
    ])
    assert window.commands == []
    assert window._v2_cloud_mutation_context == {}
    assert warnings == [t("status.cloud.mutation_contract_invalid")]
