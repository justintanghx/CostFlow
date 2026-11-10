"""Complete contract evidence stays on the server, outside project payloads."""

import json
from copy import deepcopy

import pytest

from costflow.services.project_facts import (
    ReadModelUnavailable,
    pack_project_facts,
    project_contract_context_ref,
)


def contract_row():
    return {'contract_id': 'shared-contract', 'line_id': 'project-line',
            'contract_project_id': '', 'line_project_id': 'P1', 'split_amount': 30,
            'contract_amount': 100, 'contract_name': 'Shared contract',
            'line_raw_json': {'source_detail': {'project_id': 'P1', 'amount_minor': 3000}},
            'contract_raw_json': {'_source_contract': {'raw_record': 'SERVER-ONLY-RAW'}},
            'physical_lines': [{'line_project_id': 'P1', 'split_amount': 30},
                               {'line_project_id': 'P2', 'split_amount': 70,
                                'private_evidence': 'SERVER-ONLY-OTHER-PROJECT'}]}


@pytest.mark.parametrize('canonical', [False, True])
def test_packed_project_contract_context_omits_server_only_evidence(canonical):
    row = contract_row()
    original = deepcopy(row)
    payload = pack_project_facts({'project_ids': ['P1'], 'contract_rows': [row]},
        org_id='local', project_id='P1', revision=1, component_revisions={},
        canonical_financial_values=canonical)
    visible = payload['scope']['contract_rows'][0]
    assert 'contract_raw_json' not in visible and 'physical_lines' not in visible
    assert 'SERVER-ONLY' not in json.dumps(payload)
    assert visible['split_amount'] == 30 and visible['line_project_id'] == 'P1'
    assert row == original
    # The scalar publisher reads complete server rows. Its ref must match the
    # client's fresh-snapshot context without sending private proof material.
    assert project_contract_context_ref([row], project_id='P1') == project_contract_context_ref(
        [visible], project_id='P1')


def test_contract_context_hash_binds_visible_fields_not_private_proof_bytes():
    row = contract_row()
    original = project_contract_context_ref([row], project_id='P1')
    row['physical_lines'][1]['private_evidence'] = 'different verification evidence'
    row['contract_raw_json'] = {'updated_raw_record': 'not a display field'}
    assert project_contract_context_ref([row], project_id='P1') == original
    row['split_amount'] = 31
    assert project_contract_context_ref([row], project_id='P1') != original


def test_contract_context_does_not_hide_an_out_of_scope_visible_row():
    row = contract_row()
    row['line_project_id'] = 'P2'
    with pytest.raises(ReadModelUnavailable, match='identity'):
        pack_project_facts({'project_ids': ['P1'], 'contract_rows': [row]},
            org_id='local', project_id='P1', revision=1, component_revisions={})
