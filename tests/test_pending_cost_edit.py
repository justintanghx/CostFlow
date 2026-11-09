"""Pending cost uses its own authority and must survive view navigation."""
import copy
from dataclasses import replace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLineEdit

from costflow.views.grid_columns import ViewMode


@pytest.mark.parametrize(('field', 'new_value'), [('subject_unincurred_dynamic_cost', '264'),
    ('subject_unincurred_dynamic_cost', ''), ('attributed_contract', 'allocation-1')])
@pytest.mark.parametrize(('submit', 'outcome'), [('enter', 'accepted'), ('navigate', 'accepted'), ('navigate', 'denied')])
def test_pending_cost_real_editor_dispatches_and_reads_published_value(loaded_window, qapp, tmp_path, submit, outcome, field, new_value):
    import test_cloud_view_authority as support
    from test_cloud_runtime import _Protector

    from business_api.contract_candidates import (
        bind_contract_candidates,
        contract_candidate_catalog,
    )
    from business_api.runtime_snapshots import _cost_code_header_mutations, runtime_row_authority
    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        CloudScope,
        HttpCloudRuntime,
        MutationResult,
        SessionReady,
        SnapshotEnvelope,
        SnapshotManifest,
        VerifiedSnapshotStore,
        canonical_content_hash,
    )

    is_pending = field == 'subject_unincurred_dynamic_cost'
    scope = CloudScope('acct', 'org', 'project', 'cost_code')
    original = support._editable_cost_code_split_envelope(scope)
    payload = copy.deepcopy(original.payload)
    header = payload['rows'][0]
    cost_code = '01-10-0000' if is_pending else '01-10-0010'
    header['values'].update(scope_cost_code=cost_code, cc_code=cost_code, cost_code_description='Materials',
                            subject_unincurred_dynamic_cost=10, cost_code_level=2 if is_pending else 3)
    header['cost_code_level'] = header['values']['cost_code_level']
    if is_pending:
        descriptor = _cost_code_header_mutations(header['values'], {'project_ids': ['project']})[field]
        header.update(editable_fields=[field], field_revisions={field: 0}, field_mutations={field: descriptor})
    else:
        detail = payload['rows'][1]
        detail['values'].update(recognized_project_id='project', recognized_cost_code='01-10-0010',
                                allocation_assignment_revision=0, contract_ids=[])
        sources = {'contract_ledger': contract_candidate_catalog(dict(source_complete=True, projection_revision=1,
            contracts=[dict(id='contract-1', contract_name='Assigned agreement', vendor_name='Supplier',
                            contract_amount=1000, project_id='project')],
            lines=[dict(id='allocation-1', contract_id='contract-1', project_id='project',
                        scope_cost_code='01-10-0010', split_amount=1000, allocation_revision=1)]))}
        payload['rows'] = bind_contract_candidates(payload['rows'], sources, allocation_lines=True)
        detail = payload['rows'][1]
        detail.update(runtime_row_authority('cost_code', detail, detail['values'],
                      {'project_ids': ['project']}, row_key=detail['row_key']))
        payload['candidate_sources'] = sources
    envelope = support._Envelope(replace(original.manifest, content_hash=support._hash(payload)), payload)

    def formal(item):
        data = copy.deepcopy(item.payload)
        data['presentation']['authority_evidence']['project_row_counts'] = {'project': len(data['rows'])}
        return SnapshotEnvelope(SnapshotManifest(scope=item.manifest.scope, revision=item.manifest.revision,
            content_hash=support._hash(data), event_sequence=item.manifest.event_sequence,
            total_count=len(data['rows']), state=item.manifest.state,
            presentation_contract_version=item.manifest.presentation_contract_version), data)

    class Adapter(support._Runtime):
        def ensure_session_ready(self):
            return SessionReady('acct', 'synthetic-session', True)

        def fetch_snapshot_manifest(self, requested):
            return formal(self.envelopes[requested.view_key]).manifest

        def fetch_snapshot(self, manifest):
            return formal(self.envelopes[manifest.scope.view_key])

        def stream_scope_changes(self, scope, *, last_event_id, stop_event=None, admission_event=None):
            if admission_event is not None:
                admission_event.set()
            if stop_event is not None:
                stop_event.wait(.1)
            yield from ()

        def submit_mutation(self, command, *, expected_user_id=''):
            assert expected_user_id == 'acct'
            self.mutations.append(command)
            if is_pending:
                assert command.entity_type == 'cost_code_override'
                assert command.entity_id == f'project:{cost_code}:unincurred'
                assert command.payload['field_key'] == 'unincurred'
                assert command.payload['new_value'] == new_value
            else:
                assert command.entity_type == 'split_row'
                assert command.entity_id == 'split-row-1'
                assert command.payload['field_key'] == 'attributed_contract'
                assert command.payload['new_value'] == 'allocation-1'
                assert command.payload['expected_assignment_revision'] == 0
                assert command.payload['expected_allocation_revision'] == 1
            if outcome == 'denied':
                error = CloudRuntimeError('Controlled access denial')
                error.status_code = 403
                error.code = 'permission_denied'
                error.diagnostics_id = '4' * 32
                raise error
            updated = copy.deepcopy(payload)
            row = updated['rows'][0 if is_pending else 1]
            if is_pending:
                row['values'][field] = float(new_value or '0')
            else:
                row['values'].update(allocation_line_id='allocation-1', contract_ids=['contract-1'],
                    attributed_contract_entries=[dict(id='contract-1', resolved=True, name='Assigned agreement',
                                                      vendor='Supplier', total_amount=1000)])
            row['field_revisions'][field] = 1
            row['field_mutations'][field]['expected_revision'] = 1
            self.envelopes['cost_code'] = support._Envelope(
                replace(envelope.manifest, revision='cost-code:r2', event_sequence=8,
                        content_hash=support._hash(updated)), updated)
            receipt = {'project_id': 'project', 'field_key': command.payload['field_key'],
                       'value': float(new_value or '0') if is_pending else new_value}
            return MutationResult('1', canonical_content_hash(receipt), 8, receipt)

    adapter = Adapter({'cost_code': envelope, 'supplier': support._envelope(replace(scope, view_key='supplier'))})
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / 'pending-synthetic.sqlite', protector=_Protector()),
                               authorized_project_ids=('project',))
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id='acct', org_id='org', project_id='project',
                                       authorized_project_ids=('project',), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), window.lbl_table_hint.text()
    grid = window._v2_dyn_grid
    model = grid.grid_model()
    target_id = 'cost-l3' if is_pending else 'projection-detail-1'
    r = next(i for i, row in enumerate(model.rows()) if row.row_id == target_id)
    c = next(i for i, column in enumerate(model.columns()) if column.key == field)
    index = model.index(r, c)
    assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
    grid.show()
    grid.setCurrentIndex(index)
    grid.setFocus()
    grid.edit(index)
    qapp.processEvents()
    editor = grid.indexWidget(index)
    if is_pending:
        assert isinstance(editor, QLineEdit)
        editor.selectAll()
        editor.clear()
        QTest.keyClicks(editor, new_value)
    else:
        from costflow.views.grid import FilterDropdownEditor
        assert isinstance(editor, FilterDropdownEditor)
        choice = next(item for item in editor._grid_choices.values() if item.semantic_value == 'allocation-1')
        editor.set_value(choice.label)
    if submit == 'enter':
        if is_pending:
            QTest.keyClick(editor, Qt.Key.Key_Return)
        else:
            item = next(editor._list.item(i) for i in range(editor._list.count()) if editor._list.item(i).text() == choice.label)
            QTest.mouseClick(editor._list.viewport(), Qt.MouseButton.LeftButton, pos=editor._list.visualItemRect(item).center())
    else:
        window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert support._wait_for_cloud_mutations_to_drain(window, qapp)
    assert len(adapter.mutations) == 1
    if outcome == 'denied':
        assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.scope.view_key == 'supplier')
        window._v2_on_view_mode_changed(ViewMode.COST_CODE)
        assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.scope.view_key == 'cost_code')
        shown = next(row for row in model.rows() if row.row_id == target_id)
        assert (shown.cells[field] == '10.00') if is_pending else (shown.raw_cells.get('allocation_line_id', '') == '')
        assert window._v2_cloud_last_mutation_error
        assert window.lbl_table_hint.text()
        assert adapter.envelopes['cost_code'] is envelope
        return
    if submit == 'enter':
        assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.revision == 'cost-code:r2')
        shown = next(row for row in model.rows() if row.row_id == target_id)
        assert (shown.cells[field] == ('264.00' if new_value else '')) if is_pending else (shown.raw_cells['allocation_line_id'] == 'allocation-1')
        window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.scope.view_key == 'supplier')
    window._v2_on_view_mode_changed(ViewMode.COST_CODE)
    assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.scope.view_key == 'cost_code' and window._v2_cloud_snapshot.revision == 'cost-code:r2')
    shown = next(row for row in model.rows() if row.row_id == target_id)
    assert (shown.cells[field] == ('264.00' if new_value else '')) if is_pending else (shown.raw_cells['allocation_line_id'] == 'allocation-1')
    # Read the durable cache through a new store, then a fresh runtime cache.
    stored = VerifiedSnapshotStore(tmp_path / 'pending-synthetic.sqlite', protector=_Protector()).load_current(scope)
    assert stored.manifest.revision == 'cost-code:r2'
    reopened = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / 'independent.sqlite', protector=_Protector()),
                               authorized_project_ids=('project',))
    cold = reopened.load_authoritative_snapshot(scope)
    assert cold.manifest.content_hash == stored.manifest.content_hash
    saved = next(item for item in cold.payload['rows'] if item['row_key'] == target_id)['values']
    assert (saved[field] == float(new_value or '0')) if is_pending else (saved['allocation_line_id'] == 'allocation-1')
    reopened.close()
