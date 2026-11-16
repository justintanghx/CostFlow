"""A cell rejected before dispatch must remain retryable with the same input."""
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.app.controllers.editing import EditingMixin
from costflow.services.cloud_runtime import CloudScope, MutationCommand
from costflow.views.grid import Grid, GridChoice, GridRow
from costflow.views.grid_columns import ViewMode


@pytest.mark.parametrize(('field', 'entity', 'canonical', 'old', 'raw', 'proposed'), [
    ('subject_unincurred_dynamic_cost', 'cost_code_override', 'unincurred', '6,080.00', 6080, '264'),
    ('split_amount', 'split_row', 'split_amount', '0.00', 0, '264'),
    ('attributed_contract', 'contract_row_override', 'contract_ids', 'Old agreement', 'Old agreement', GridChoice('Agreement A', 'contract-a')),
])
@pytest.mark.parametrize('cause', ['history', 'loading', 'last_known'])
def test_pre_dispatch_rejection_restores_verified_cell_and_allows_same_input_retry(qapp, tmp_path, field, entity, canonical, old, raw, proposed, cause):
    from costflow.services.edit_history_pending import PendingHistoryStore
    from tests.test_cloud_runtime import _Protector
    class Surface(CloudAuthorityMixin, EditingMixin):
        _v2_silent_undo = False
        _v2_view_mode = ViewMode.COST_CODE

        def _v2_start_next_authoritative_mutation(self):
            self.accepted.extend(self._v2_cloud_mutation_queue)
            self._v2_cloud_mutation_queue = []

    surface = Surface()
    surface._v2_cloud_runtime = object()
    surface._v2_cloud_mutation_factory = MutationCommand
    surface._v2_cloud_org_id, surface._v2_cloud_account_id = "org", "account"
    surface._v2_cloud_snapshot = SimpleNamespace(scope=CloudScope('account', 'org', 'project', 'cost_code'))
    surface.accepted = []
    gate = SimpleNamespace(blocked=cause == 'history')
    surface._v2_undo_stack = SimpleNamespace(blocks_new_edits=lambda: gate.blocked, pending=None,
                                            store=PendingHistoryStore(tmp_path, protector=_Protector()))
    surface._v2_cloud_loading_scope = surface._v2_cloud_snapshot.scope if cause == 'loading' else None
    surface._v2_cloud_showing_last_known = cause == 'last_known'
    surface.lbl_table_hint = QLabel()
    surface.banners = []
    surface._v2_set_data_state_banner = lambda message, *, tone: surface.banners.append((message, tone))
    grid = Grid()
    surface._v2_dyn_grid = grid
    grid.set_view_mode(ViewMode.COST_CODE)
    row = GridRow(row_id='target', record_id=-1, level=0, is_group=True, cost_code_level=2,
                  cells={field: old}, raw_cells={field: raw}, editable_override={field},
                  semantic_edit_values={field: 'contract-old'} if field == 'attributed_contract' else {})
    grid.set_rows([row])
    payload = {'project_id': 'project', 'field_key': canonical}
    if canonical == 'unincurred':
        payload['cost_code_level'] = 2
    surface._v2_cloud_row_metadata = {'target': dict(row_revision='0', field_revisions={field: '0'}, field_mutations={
        field: dict(operation='upsert', entity_type=entity, entity_id='target', field_key=field,
                    revision_scope='row', expected_revision=0, payload=payload)})}
    grid.cellEdited.connect(surface._v2_on_cell_edited)
    try:
        model = grid.grid_model()
        index = model.index(0, next(i for i, column in enumerate(model.columns()) if column.key == field))
        assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert surface.accepted == []
        assert model.rows()[0].cells[field] == old
        assert model.rows()[0].raw_cells[field] == raw
        assert model.rows()[0].semantic_edit_values[field] == ('contract-old' if field == 'attributed_contract' else old)
        assert surface.lbl_table_hint.text()
        if cause == 'history':
            assert len(surface.banners) == 1
            message, tone = surface.banners[0]
            assert message in surface.lbl_table_hint.text()
            assert tone == 'error'
            assert 'font-weight: bold' in surface.lbl_table_hint.styleSheet()
        gate.blocked = False
        surface._v2_cloud_loading_scope = None
        surface._v2_cloud_showing_last_known = False
        assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert len(surface.accepted) == 1
        assert surface.accepted[0]['command'].payload['new_value'] == (
            proposed.semantic_value if isinstance(proposed, GridChoice) else proposed)
    finally:
        grid.close()
        grid.deleteLater()
        surface.lbl_table_hint.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("failure", ["sqlite_lock", "retained_old_record", "unavailable_store"])
@pytest.mark.parametrize("field,entity,canonical,old,proposed", [
    ("subject_unincurred_dynamic_cost", "cost_code_override", "unincurred", "10.00", "264"),
    ("attributed_contract", "contract_row_override", "contract_ids", "Old agreement", GridChoice("Agreement A", "contract-a")),
])
def test_real_cell_local_failure_retains_unsaved_input_and_exact_retry(qapp, tmp_path, monkeypatch, failure, field, entity, canonical, old, proposed):
    import json
    import sqlite3
    from dataclasses import replace

    from costflow.app.controllers import cloud_authority
    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.i18n import t
    from costflow.services.pending_edit import pending_edit_request
    from costflow.services.queued_edits import draft_record
    from tests.test_atomic_mutation_worker import _commands
    from tests.test_cloud_runtime import _Protector

    class Surface(CloudAuthorityMixin, EditingMixin):
        _v2_silent_undo = False
        _v2_view_mode = ViewMode.COST_CODE

        def _v2_start_next_authoritative_mutation(self):
            self.started.extend(self._v2_cloud_mutation_queue)
            self._v2_cloud_mutation_queue = []

    surface = Surface()
    surface.started = []
    surface._v2_cloud_runtime = object()
    surface._v2_cloud_org_id, surface._v2_cloud_account_id = ("org", "account")
    surface._v2_cloud_mutation_factory = MutationCommand
    surface._v2_cloud_snapshot = SimpleNamespace(scope=CloudScope("account", "org", "project", "cost_code"))
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    prior = {"command": _commands()[0], "context": {}}
    original = draft_record(prior, "uncertain")
    store.save_draft(("org", "account"), original)
    pending = pending_edit_request((prior["command"],))
    store.claim(("org", "account"), pending)
    surface._v2_undo_stack = SimpleNamespace(store=store, blocks_new_edits=lambda: False, pending=None)
    surface.lbl_table_hint = QLabel()
    grid = Grid()
    grid.set_view_mode(ViewMode.COST_CODE)
    surface._v2_dyn_grid = grid
    row = GridRow(row_id="target", record_id=-1, level=0, is_group=True, cost_code_level=2,
                  cells={field: old}, raw_cells={field: old}, editable_override={field},
                  semantic_edit_values={field: "contract-old"} if canonical == "contract_ids" else {})
    grid.set_rows([row])
    payload = {"project_id": "project", "field_key": canonical}
    if canonical == "unincurred":
        payload["cost_code_level"] = 2
    surface._v2_cloud_row_metadata = {"target": dict(row_revision="0", field_revisions={field: "0"}, field_mutations={
        field: dict(operation="upsert", entity_type=entity, entity_id="target", field_key=field,
                    revision_scope="row", expected_revision=0, payload=payload)})}
    grid.cellEdited.connect(surface._v2_on_cell_edited)
    monkeypatch.setattr(cloud_authority, "log_exception", lambda *a, **kw: None)
    before = store.path.read_bytes()
    real_save = store.save_draft
    try:
        model = grid.grid_model()
        index = model.index(0, next(i for i, c in enumerate(model.columns()) if c.key == field))
        with sqlite3.connect(store.path) as blocker:
            if failure == "sqlite_lock":
                blocker.execute("begin exclusive")
            elif failure == "unavailable_store":
                surface._v2_undo_stack.store = None
            else:
                monkeypatch.setattr(store, "save_draft", lambda *args, **kwargs: original)
            assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert not surface.started, "An input without an exact durable result cannot reach dispatch"
        assert store.path.read_bytes() == before
        assert model.rows()[0].cells[field] == (proposed.label if isinstance(proposed, GridChoice) else proposed)
        assert t("status.cloud.draft_store_failed") in surface.lbl_table_hint.text()
        assert surface._v2_cloud_last_mutation_error == {"message_key": "status.cloud.draft_store_failed"}
        unsaved = surface._v2_current_unsaved_edits()
        assert len(unsaved) == 1 and unsaved[0]["context"]["proposed_value"] == (
            proposed.semantic_value if isinstance(proposed, GridChoice) else proposed)
        assert not (surface.__dict__.get("_v2_cloud_mutation_queue") or [])
        # A later ACK repaint and pending hint cannot erase or advertise this proposal saved.
        row.cells[field] = old
        surface._v2_cloud_active_mutation = prior
        surface._v2_cloud_last_mutation_error = ""
        surface.lbl_table_hint.setText("synthetic older ACK saved")
        surface._v2_overlay_queued_edit_values()
        assert t("status.cloud.draft_store_failed") in surface.lbl_table_hint.text()
        surface._v2_update_cloud_mutation_pending_hint()
        assert row.cells[field] == (proposed.label if isinstance(proposed, GridChoice) else proposed)
        assert t("status.cloud.draft_store_failed") in surface.lbl_table_hint.text()
        surface._v2_cloud_active_mutation = None
        surface._v2_cloud_account_id = "other"
        row.cells[field] = "other-account"
        surface._v2_overlay_queued_edit_values()
        assert row.cells[field] == "other-account" and surface._v2_current_unsaved_edits() == ()
        surface._v2_cloud_account_id = "account"
        surface._v2_overlay_queued_edit_values()
        # Same visible input is an explicit retry, not a GridModel no-op.
        monkeypatch.setattr(store, "save_draft", real_save)
        surface._v2_undo_stack.store = store
        assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert len(surface.started) == 1
        assert surface._v2_current_unsaved_edits() == ()
        reopened = PendingHistoryStore(tmp_path, protector=_Protector())
        assert reopened.read_all(("org", "account")) == (pending,)
        assert reopened.drafts(("org", "account"))[0] == original
        assert reopened.drafts(("org", "account"))[1] == json.loads(json.dumps(draft_record(surface.started[0], "queued")))
        assert replace(surface.started[0]["command"], payload=prior["command"].payload) != prior["command"]
        # A later unsaved generation survives actual retirement of its older
        # successfully-persisted draft. No ACK path may clear the newer memory.
        newer = GridChoice("Agreement B", "contract-b") if isinstance(proposed, GridChoice) else "265"
        monkeypatch.setattr(store, "save_draft", lambda *args, **kwargs: original)
        assert model.setData(index, newer, Qt.ItemDataRole.EditRole)
        retained = surface._v2_current_unsaved_edits()[0]
        assert len(surface.started) == 1
        assert surface._v2_save_edit_draft(surface.started[0], "saved", remove=True)
        row.cells[field] = old
        surface._v2_overlay_queued_edit_values()
        assert surface._v2_current_unsaved_edits() == (retained,)
        assert row.cells[field] == (newer.label if isinstance(newer, GridChoice) else newer)
        assert reopened.drafts(("org", "account")) == [original]
        # Returning to the prior semantic value is still a real correction of
        # the visible unsaved proposal, not a silent no-op.
        monkeypatch.setattr(store, "save_draft", real_save)
        assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert len(surface.started) == 2
        assert surface._v2_current_unsaved_edits() == ()
    finally:
        grid.close()
        grid.deleteLater()
        surface.lbl_table_hint.deleteLater()
        qapp.processEvents()
