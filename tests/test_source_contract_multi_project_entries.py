
import pytest

from business_api.analysis_projections import _contract_display_allocations, _p1_ledger_contracts
from business_api.flow_leaf_projection import _contract_index_from_rows
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.contract_matching import LeafKey, match_contracts
from costflow.services.contract_source_allocation import ContractDetail, SourceContract
from costflow.services.contract_source_records import source_contract_id
from tests.source_contract_financial_fixtures import persisted_source


def rows():
    identity = ['tenant', 'international', 'base', 'table', 'two-projects']
    cid = source_contract_id(identity)
    source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
        ('P1', 'P2'), ('06-11-0030',),
        (ContractDetail('line-1', 'P1', '06-11-0030', 3000, 'source'),
         ContractDetail('line-2', 'P2', '06-11-0030', 7000, 'source')), True)
    packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
              'source_contract': persisted_source(source), 'pending_reasons': []}
    physical = [dict(contract_id=cid, project_id='', contract_project_id='',
        contract_amount=100, award_status='中标', vendor_id='V1', vendor_name='Supplier', contract_name='Shared contract',
        contract_raw_json={'_source_contract': packet}, line_id=d.line_id,
        line_project_id=d.project_id, scope_cost_code=d.code, split_amount=d.amount_minor / 100)
        for d in source.details]
    return [{**row, 'physical_lines': physical} for row in physical]


def test_flow_index_accepts_whole_multi_project_physical_contract():
    index = _contract_index_from_rows(rows=rows(),
        project_rows=[{'project_id': p, 'project_name': p} for p in ('P1', 'P2')],
        cost_code_index=CostCodeIndex([CostCodeEntry('06-11-0030')]), vendor_resolver=None)
    assert len(index.source_eligibilities) == 1
    assert index.source_eligibilities[0].eligible
    assert index.commitment_for_project('P1') == {'06-11-0030': 30.0}
    assert index.commitment_for_project('P2') == {'06-11-0030': 70.0}


@pytest.mark.parametrize('project,commitment', [('P1', 30), ('P2', 70)])
def test_scoped_contract_display_keeps_other_project_as_validation_only(project, commitment):
    selected = [row for row in rows() if row['line_project_id'] == project]
    display = _contract_display_allocations(selected,
        cost_code_rows=[{'code': '06-11-0030', 'level': 3}], project_ids=(project,))
    assert len(display) == 1 and display[0]['commitment'] == commitment


@pytest.mark.parametrize('project,commitment', [('P1', 30), ('P2', 70)])
def test_authoritative_match_deducts_only_same_project_payment(project, commitment):
    selected = [row for row in rows() if row['line_project_id'] == project]
    contracts = _p1_ledger_contracts(selected,
        project_rows=[{'project_id': p, 'project_name': p} for p in ('P1', 'P2')])
    result = match_contracts([LeafKey('payment', '06-11-0030', amount=10,
        project_id=project, vendor_id='V1')], contracts, cost_code_dictionary={'06-11-0030'})
    assert result.contracts_by_row['payment']
    assert result.allocations_by_row['payment'][0].contract_line_ids == (
        'line-1' if project == 'P1' else 'line-2',)
    assert result.incurred_by_project_code[(project, '06-11-0030')] == commitment
