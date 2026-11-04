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
def test_pre_dispatch_rejection_restores_verified_cell_and_allows_same_input_retry(qapp, field, entity, canonical, old, raw, proposed, cause):
    class Surface(CloudAuthorityMixin, EditingMixin):
        _v2_silent_undo = False
        _v2_view_mode = ViewMode.COST_CODE

        def _v2_start_next_authoritative_mutation(self):
            self.accepted.extend(self._v2_cloud_mutation_queue)
            self._v2_cloud_mutation_queue = []

    surface = Surface()
    surface._v2_cloud_runtime = object()
    surface._v2_cloud_mutation_factory = MutationCommand
    surface._v2_cloud_snapshot = SimpleNamespace(scope=CloudScope('account', 'org', 'project', 'cost_code'))
    surface.accepted = []
    gate = SimpleNamespace(blocked=cause == 'history')
    surface._v2_undo_stack = SimpleNamespace(blocks_new_edits=lambda: gate.blocked, pending=None)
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
