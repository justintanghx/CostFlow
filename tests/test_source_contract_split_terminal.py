from costflow.cost_code import CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.services.contract_index import ContractIndex
from costflow.services.contract_source_allocation import (
    ContractDetail,
    ContractEligibility,
    FlowDetail,
    SourceContract,
)
from costflow.services.source_flow_details import SourceFlowResult
from costflow.split_engine import SplitEngine


def _physical(source):
    return {"amount": source.total_minor / 100, "project_id": source.projects[0],
        "vendor_id": source.supplier_key,
        "physical_lines": [{"line_id": d.line_id, "line_project_id": d.project_id,
            "scope_cost_code": d.code, "split_amount": d.amount_minor / 100} for d in source.details]}


def test_auto_split_source_terminal_preserves_multiple_contracts_and_money():
    engine = SplitEngine(ProjectIndex([Project("P1", "975 Berry Ave")]), CostCodeIndex([]))
    ci = ContractIndex([])
    ci.source_eligibilities = tuple(ContractEligibility(SourceContract(
        str(i), 'table', str(i), 'V1', 10000, True, ('P1',), ('06-11-0030',),
        (ContractDetail(str(i), 'P1', '06-11-0030', 10000, 'source'),), True), ()) for i in range(2))
    engine.set_contract_index(ci)
    record = Record(1, 1, {'amount': '101.01', 'payee': 'unchanged'}, {'amount': '101.01'})
    record.derived['source_flow_result'] = SourceFlowResult(('speed', 'r1'), 10101,
        (FlowDetail('original-item', 'P1', 'V1', 10101, '06-11-0030'),), (), {}, ())
    rows = engine.auto_split(record)
    leaves = [r for r in rows if r.level == 3]
    assert len(leaves) == 2
    assert {r.recognized_project_name for r in leaves} == {"975 Berry Ave"}
    assert [r.split_amount for r in leaves] == [50.51, 50.50]
    assert {r.contract_allocation["contract_id"] for r in leaves} == {'0', '1'}
    assert record.raw['amount'] == '101.01' and record.raw['payee'] == 'unchanged'
    assert [r.row_id for r in engine.auto_split(record)] == [r.row_id for r in rows]

def test_source_pending_preserves_original_total_without_equal_splits():
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(2, 2, {'amount': '9.99'}, {'amount': '9.99'})
    record.derived['source_flow_result'] = SourceFlowResult(('speed', 'r2'), 999, (), ('missing_details',), {}, ())
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 9.99
    assert rows[0].warning_flags == ['missing_details']


def test_manual_item_keeps_intentional_delta_other_item_refreshes():
    from costflow.split_engine import SplitRow
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(3, 3, {'amount': '20'}, {'amount': '20'})
    old = SplitRow('old-leaf', 3, '3-L1', 3, 1, split_amount=12,
                   recognized_cost_code='06-11-0030', recognized_cost_code_state='user')
    engine._install(3, [old])
    record.derived['source_flow_result'] = SourceFlowResult(('speed', 'r3'), 2000,
        (FlowDetail('a', 'P1', 'V1', 1000, '06-11-0030'),
         FlowDetail('b', 'P1', 'V1', 1000, '08-50-0030')), (), {}, ())
    record.derived['contract_manual_locks'] = {'a': ['old-leaf']}
    rows = engine.auto_split(record)
    leaves = [row for row in rows if row.level == 3]
    assert sorted(row.split_amount for row in leaves) == [10, 12]
    assert record.derived['contract_manual_delta_minor'] == 200
    assert record.raw['amount'] == '20'

def test_source_match_does_not_redistribute_existing_allocation():
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import FlowAllocation
    from costflow.services.contract_source_records import source_contract_id
    contracts = []
    for index in range(2):
        identity = ['tenant', 'international', 'base', 'table', f'rec{index}']
        cid = source_contract_id(identity)
        source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
            ('P1',), ('06-11-0030',), (ContractDetail(f'l{index}', 'P1', '06-11-0030', 10000, 'source'),), True)
        packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
                  'source_contract': asdict(source), 'pending_reasons': []}
        contracts.append(LedgerContract(cid, source_packet=packet, **_physical(source)))
    leaf = LeafKey('row', '06-11-0030', amount=10, project_id='P1', vendor_id='V1')
    result = match_contracts([leaf], contracts, cost_code_dictionary={'06-11-0030'})
    assert len(result.allocations_by_row['row']) == 2
    assert result.incurred_by_code['06-11-0030'] == 200
    allocation = FlowAllocation('item', 'P1', '06-11-0030', 1000, contracts[0].contract_id, ('l0',))
    leaf.contract_allocation = {**asdict(allocation), "amount_origin": "manual_source_amount",
        "observed_source_total_minor": 2000, "effective_source_total_minor": 1000,
        "manual_source_delta_minor": -1000}
    result = match_contracts([leaf], contracts, cost_code_dictionary={'06-11-0030'})
    assert len(result.allocations_by_row['row']) == 1
    assert result.allocations_by_row['row'][0].contract_id == contracts[0].contract_id
    assert result.incurred_by_code['06-11-0030'] == 200


def test_source_index_keeps_same_signature_different_signed_contracts():
    from dataclasses import asdict

    from costflow.cost_code import CostCodeEntry
    from costflow.services.contract_index import _dedup_ledger_contracts
    from costflow.services.contract_matching import LedgerContract
    from costflow.services.contract_source_records import source_contract_id
    contracts = []
    for i in range(2):
        identity = ['tenant', 'international', 'base', 'table', f'rec{i}']
        cid = source_contract_id(identity)
        source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
            ('P1',), ('06-11-0030',),
            (ContractDetail(f'l{i}', 'P1', '06-11-0030', 10000, 'source'),),
            True, 'Framing', f'2026-01-0{i+1}')
        packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
                  'source_contract': asdict(source), 'pending_reasons': []}
        contracts.append(LedgerContract(cid, name='Same', project='Display Project',
            vendor='Supplier', source_packet=packet, **_physical(source)))
    kept = _dedup_ledger_contracts(contracts + [contracts[0]])
    assert len(kept) == 2
    index = ContractIndex.build(kept, CostCodeIndex([CostCodeEntry('06-11-0030')]), None)
    assert len(index.recognized) == 2
    assert all(c.source_bound for c in index.recognized)
    assert index.commitment_for_project('Display Project') == {'06-11-0030': 200}
    assert index.names_by_project_code
    assert index.align('Display Project', '06-11-0030', 'V1') is None


def test_allocation_survives_local_dao_export_and_hydration(tmp_path):
    from costflow.db import Database, SplitRowDAO
    from costflow.services.split_cache import split_row_to_persist_dict
    from costflow.split_engine import SplitRow
    db = Database(str(tmp_path / 'allocation.db'))
    try:
        allocation = {'source_item_id': 'raw-item', 'project_id': 'P1', 'code': '06-11-0030',
                      'amount_minor': 1000, 'contract_id': 'c1', 'contract_line_ids': ['l1'],
                      'supplier_key': 'V1', 'basis': 'exact_cost_code', 'assumed_average': False}
        row = SplitRow('row', 1, None, 3, 0, split_amount=10, contract_allocation=allocation)
        dao = SplitRowDAO(db)
        dao.replace_for_record(1, [split_row_to_persist_dict(row)])
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        engine.hydrate_from_db_rows(dao.for_record(1))
        assert engine.rows_by_record[1][0].contract_allocation == allocation
        exported = engine.to_dict_rows(1)[0]
        assert exported['contract_allocation'] == allocation
        dao.upsert_one(exported)
        engine.hydrate_from_db_rows(dao.for_record(1))
        assert engine.rows_by_record[1][0].contract_allocation == allocation
    finally:
        db.close()


def test_source_manual_selection_clear_and_unmapped_multiselect():
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import FlowAllocation
    from costflow.services.contract_source_records import source_contract_id
    contracts = []
    for i in range(2):
        identity = ['tenant', 'international', 'base', 'table', f'manual{i}']
        cid = source_contract_id(identity)
        source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
            ('P1',), ('06-11-0030',), (ContractDetail(f'ml{i}', 'P1', '06-11-0030', 10000, 'source'),), True)
        packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
                  'source_contract': asdict(source), 'pending_reasons': []}
        contracts.append(LedgerContract(cid, source_packet=packet, **_physical(source)))
    leaf = LeafKey('manual-row', '06-11-0030', amount=12.34, project_id='P1')
    def match(ids):
        return match_contracts([leaf], contracts, {'manual-row': ids}, cost_code_dictionary={'06-11-0030'})
    cid = contracts[0].contract_id
    result = match([cid])
    assert result.contracts_by_row['manual-row']['contract_id'] == cid
    assert result.allocations_by_row['manual-row'][0].amount_minor == 1234
    assert not result.ambiguous_row_ids
    cleared = match([])
    assert not cleared.contracts_by_row and not cleared.ambiguous_row_ids
    assert cleared.uncontracted_by_code == {'06-11-0030': 12.34}
    assert 'manual-row' in match(['stale-old-id']).ambiguous_row_ids
    assert 'manual-row' in match([c.contract_id for c in contracts]).ambiguous_row_ids
    leaf.contract_allocation = {'allocations': [
        asdict(FlowAllocation('item', 'P1', '06-11-0030', amount, contract.contract_id, (f'ml{i}',), 'manual'))
        for i,(amount,contract) in enumerate(zip([1000,234], contracts, strict=True))]}
    result = match([c.contract_id for c in contracts])
    assert len(result.allocations_by_row['manual-row']) == 2
    assert sum(a.amount_minor for a in result.allocations_by_row['manual-row']) == 1234
    leaf.code = '08-50-0030'
    assert 'manual-row' in match([cid]).ambiguous_row_ids


def test_physical_ledger_drift_disqualifies_without_legacy_fallback():
    from dataclasses import asdict

    from costflow.cost_code import CostCodeEntry
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_records import source_contract_id
    identity = ['tenant', 'international', 'base', 'table', 'physical']
    cid = source_contract_id(identity)
    source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
        ('P1',), ('06-11-0030',), (ContractDetail('line', 'P1', '06-11-0030', 10000, 'source'),), True)
    packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
              'source_contract': asdict(source), 'pending_reasons': []}
    contract = LedgerContract(cid, source_packet=packet, **_physical(source))
    dictionary = CostCodeIndex([CostCodeEntry('06-11-0030')])
    leaf = LeafKey('row', '06-11-0030', amount=10, project_id='P1', vendor_id='V1')
    assert ContractIndex.build([contract], dictionary, None).source_eligibilities[0].eligible
    for field, invalid in [('amount', 101), ('vendor_id', 'other'), ('physical_lines', [])]:
        prior = getattr(contract, field)
        setattr(contract, field, invalid)
        index = ContractIndex.build([contract], dictionary, None)
        assert index.source_mode and not index.recognized
        assert not index.source_eligibilities[0].eligible
        result = match_contracts([leaf], [contract], cost_code_dictionary=dictionary.by_code)
        assert not result.contracts_by_row and not result.incurred_by_code
        setattr(contract, field, prior)
    contract.physical_lines[0]['project_id'] = 'wrong-header'
    assert not ContractIndex.build([contract], dictionary, None).source_eligibilities[0].eligible
    contract.physical_lines[0].pop('project_id')
    contract.physical_lines[0]['split_amount'] = 99
    assert not ContractIndex.build([contract], dictionary, None).source_eligibilities[0].eligible


def test_manual_supplier_precedes_original_supplier_and_blank_stays_independent():
    from dataclasses import replace
    engine = SplitEngine(ProjectIndex([Project("P1", "Project")]), CostCodeIndex([]))
    index = ContractIndex([])
    original = SourceContract("c1", "table", "rec", "V1", 10000, True, ("P1",), ("06-11-0030",),
        (ContractDetail("l1", "P1", "06-11-0030", 10000, "source"),), True)
    index.source_eligibilities = (ContractEligibility(original, ()), ContractEligibility(
        replace(original, contract_id="c2", source_record_id="rec2", supplier_key="V2", details=(replace(original.details[0], line_id="l2"),)), ()))
    engine.set_contract_index(index)
    record = Record(9, 9, {"amount": "10", "payee": "original recipient"}, {"amount": "10"})
    record.derived.update(recognized_vendor_state="user", recognized_vendor_id="V2",
        source_flow_result=SourceFlowResult(("speed", "r"), 1000,
            (FlowDetail("item", "P1", "V1", 1000, "06-11-0030"),), (), {}, ()))
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].contract_allocation["contract_id"] == "c2"
    assert rows[0].contract_allocation["supplier_key"] == "V2"
    record.derived["recognized_vendor_id"] = ""
    rows = engine.auto_split(record)
    assert len(rows) == 1 and not rows[0].contract_allocation["contract_id"]
    assert rows[0].contract_allocation["supplier_key"] == ""
    assert record.raw["payee"] == "original recipient"


def test_source_amount_manual_single_item_changes_effective_only():
    engine = SplitEngine(ProjectIndex([Project("P1", "2316 Loma Prieta Ln")]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(41, 1, {"amount": "2316.8232024"}, {"amount": "700"})
    observed = SourceFlowResult(("speed_lark", "41"), 231682,
        (FlowDetail("source-item", "P1", "", 231682, "01-45-0070"),), (), {}, ())
    record.derived.update(source_flow_result=observed, source_amount_is_manual=True,
                          source_amount_manual_value="700")
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 700
    assert rows[0].recognized_cost_code == "01-45-0070"
    assert rows[0].contract_allocation["amount_minor"] == 70000
    assert rows[0].contract_allocation["amount_origin"] == "manual_source_amount"
    assert rows[0].contract_allocation["observed_source_total_minor"] == 231682
    assert rows[0].contract_allocation["manual_source_delta_minor"] == -161682
    assert record.derived["contract_manual_delta_minor"] == -161682
    assert observed.total_minor == observed.details[0].amount_minor == 231682
    assert record.raw["amount"] == "2316.8232024"


def test_source_amount_manual_multiple_items_never_redistributes():
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(42, 1, {"amount": "20"}, {"amount": "7"})
    observed = SourceFlowResult(("speed_lark", "42"), 2000,
        (FlowDetail("a", "P1", "", 1000, "01-45-0070"),
         FlowDetail("b", "P2", "", 1000, "01-45-0070")), (), {}, ())
    record.derived.update(source_flow_result=observed, source_amount_is_manual=True,
                          source_amount_manual_value="7")
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 7
    assert rows[0].recognized_project_id == "" and rows[0].recognized_cost_code == ""
    assert rows[0].warning_flags == ["manual_source_amount_allocation_required"]
    assert [d.amount_minor for d in observed.details] == [1000, 1000]


def test_manual_source_amount_zero_and_blank_do_not_fall_back():
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    for value, expected_warning in (("0", None), ("", "manual_source_amount_invalid")):
        record = Record(43, 1, {"amount": "20"}, {"amount": value})
        record.derived.update(source_flow_result=SourceFlowResult(("speed_lark", "43"), 2000,
            (FlowDetail("a", "P1", "", 2000, "01-45-0070"),), (), {}, ()),
            source_amount_is_manual=True, source_amount_manual_value=value)
        rows = engine.auto_split(record)
        assert sum(row.split_amount for row in rows if row.level in (0, 3)) == 0
        if expected_warning:
            assert expected_warning in rows[0].warning_flags
            assert rows[0].recognized_project_id == ""
        else:
            assert rows[0].contract_allocation["amount_origin"] == "manual_source_amount"
