"""Pure original-shape fixtures; not production or database qualification."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import contract_transition_callback as cb  # noqa: E402
import contract_transition_export as export  # noqa: E402
from contract_transition_readback import BUSINESS_SQL, PROTECTED_SQL  # noqa: E402


@pytest.fixture
def terminal(monkeypatch):
    owner = object()
    identity = SimpleNamespace(org_id='local', user_id='actor', run_id='run', rebuild_id='a'*64)
    def projection(keys):
        return {k: {'count': 1, 'sha256': 'b'*64} for k in keys}
    protected, business = projection(PROTECTED_SQL), projection(BUSINESS_SQL)
    result = {'scope': 'database_only_not_export_qualification', 'protected': protected,
              'business': business, 'export_verified': False,
              'receipt': {'jobs': [{'job_type': t, 'status': 'succeeded'} for t in
                ('recalculate_contract_rollups', 'recalculate_supplier_rollups', 'recalculate_project_rollups')]}}
    native = {'scope': 'current_native_artifact_and_original_contract_db_readback', 'candidate_image': 'image'}
    io = SimpleNamespace(contract_input_phase='complete', contract_admission=SimpleNamespace(
        guard=lambda actual, token: None, qualification={'transition_readback': {
            'protected_before': copy.deepcopy(protected), 'business_after': copy.deepcopy(business)}}))
    state = {'fresh': copy.deepcopy(result), 'versions': ['091', '092'], 'native': copy.deepcopy(native)}
    monkeypatch.setattr(export, '_guard', lambda *a: None)
    monkeypatch.setattr(cb, '_read', lambda io, action: action(object()))
    monkeypatch.setattr(cb, 'verify_business', lambda *a: copy.deepcopy(state['fresh']))
    monkeypatch.setattr(export, 'validate_native_export_result', lambda *a: copy.deepcopy(state['native']))
    monkeypatch.setattr(cb, '_schema_versions', lambda *a: state['versions'])
    return io, owner, identity, result, native, state


def test_terminal_derives_flags_from_original_projections(terminal):
    io, owner, identity, business, native, state = terminal
    proof = cb._terminal_release_proof(io, owner, identity, business, native, ['091', '092'])
    assert proof == {'result': 'passed', 'candidate_image': 'image', 'migration_versions': ['091', '092'],
        'current_manual_choices_preserved': True, 'ledger_replacement_readback': True,
        'reidentification_readback': True, 'summary_export_readback': True}


@pytest.mark.parametrize('change', ['offline', 'missing', 'fresh', 'ledger', 'manual', 'jobs', 'native', 'eof', 'versions'])
def test_terminal_rejects_changed_or_incomplete_evidence(terminal, change):
    io, owner, identity, business, native, state = terminal
    if change == 'offline':
        business['scope'] = 'offline_transition_evidence_not_release_qualification'
    if change == 'missing':
        business['business'].pop('cloud_contract_ledger')
    if change == 'fresh':
        state['fresh']['receipt']['source_hash'] = 'changed'
    if change == 'ledger':
        io.contract_admission.qualification['transition_readback']['business_after']['cloud_contract_ledger']['sha256'] = 'c'*64
    if change == 'manual':
        io.contract_admission.qualification['transition_readback']['protected_before']['manual_flow']['count'] = 2
    if change == 'jobs':
        business['receipt']['jobs'] = []
        state['fresh'] = copy.deepcopy(business)
    if change == 'native':
        state['native']['scope'] = 'isolated_rehearsal'
    if change == 'eof':
        io.contract_input_phase = 'export'
    if change == 'versions':
        state['versions'] = ['091']
    with pytest.raises(ValueError):
        cb._terminal_release_proof(io, owner, identity, business, native, ['091', '092'])


def test_owner_hook_uses_private_evidence_not_offline_wrapper(monkeypatch):
    io = SimpleNamespace(contract_transition_identity=object(), contract_export_preflight={})
    owner = object()
    calls = []
    import contract_source_preflight as source
    monkeypatch.setattr(cb, 'CandidateAPI', lambda *a: SimpleNamespace(authenticate=lambda: None))
    monkeypatch.setattr(source, 'verify_source_preview', lambda *a, **k: {'source_hash':'a'*64})
    monkeypatch.setattr(export, '_guard', lambda *a: calls.append('guard'))
    monkeypatch.setattr(export, 'validate_native_export_preflight', lambda *a: calls.append('preflight'))
    monkeypatch.setattr(export, '_require_registered_dependencies', lambda: calls.append('gate'))
    monkeypatch.setattr(cb, '_schema_versions', lambda *a: calls.append('schema') or ['091','092'])
    monkeypatch.setattr(cb, '_execute_transition', lambda *a: calls.append('execute') or ({'receipt': {'source_hash':'a'*64}}, {}))
    monkeypatch.setattr(cb, 'run_transition', lambda *a: pytest.fail('offline wrapper used'))
    monkeypatch.setattr(cb, '_terminal_release_proof', lambda *a: calls.append('terminal') or {'result': 'derived'})
    assert cb.make_owner_bound_transition(io)(owner) == {'result': 'derived'}
    assert calls == ['guard','preflight','gate','schema','execute','terminal']


def test_unknown_terminal_retains_drain(monkeypatch):
    import contract_source_preflight as source
    monkeypatch.setattr(cb, 'CandidateAPI', lambda *a: SimpleNamespace(authenticate=lambda: None))
    monkeypatch.setattr(source, 'verify_source_preview', lambda *a, **k: {'source_hash':'a'*64})
    io = SimpleNamespace()
    monkeypatch.setattr(export, '_guard', lambda *a: None)
    monkeypatch.setattr(export, 'validate_native_export_preflight', lambda *a: None)
    monkeypatch.setattr(export, '_require_registered_dependencies', lambda: None)
    monkeypatch.setattr(cb, '_schema_versions', lambda *a: ['091','092'])
    def fail(*args):
        raise ValueError('private data must not escape')
    monkeypatch.setattr(cb, '_execute_transition', fail)
    with pytest.raises(cb.TransitionOutcomeUnknown) as exc:
        cb.make_owner_bound_transition(io)(object())
    assert exc.value.keep_drained and not exc.value.rollback_safe
    assert 'private data' not in str(exc.value)


@pytest.mark.parametrize('collection,key', [('protected', k) for k in PROTECTED_SQL] + [('business', k) for k in BUSINESS_SQL])
def test_each_projection_is_required(terminal, collection, key):
    io, owner, identity, business, native, state = terminal
    business[collection].pop(key)
    with pytest.raises(ValueError, match='Complete original'):
        cb._terminal_release_proof(io, owner, identity, business, native, ['091', '092'])


@pytest.mark.parametrize('field,value', [('count', -1), ('count', True), ('sha256', 'wrong')])
def test_projection_shape_is_not_caller_boolean(terminal, field, value):
    io, owner, identity, business, native, state = terminal
    business['protected']['manual_flow'][field] = value
    with pytest.raises(ValueError, match='projection shape'):
        cb._terminal_release_proof(io, owner, identity, business, native, ['091', '092'])


def test_same_scope_native_substitution_is_rejected(terminal):
    io, owner, identity, business, native, state = terminal
    state['native']['xlsx_sha256'] = 'changed'
    with pytest.raises(ValueError, match='terminal projections differ'):
        cb._terminal_release_proof(io, owner, identity, business, native, ['091', '092'])


@pytest.mark.parametrize('fault', [None, 'owner', 'io', 'phase', 'missing', 'duplicate', 'hash', 'runtime'])
def test_actual_schema_validators_read_ledger_without_mutating_progress(fault):
    from phase9_business_api_deploy import _source_contract_preparation
    from release_io import FixedContractSchemaPhase
    from test_contract_schema_phase import ROOT, Database, Owner

    from business_api import source_contract_schema as schema

    preparation = _source_contract_preparation()
    database = Database(preparation)
    phase = FixedContractSchemaPhase(preparation, database, root=ROOT, scope='isolated-rehearsal')
    owner = Owner()
    phase.apply(owner)
    phase.candidate_started(owner)
    admission = SimpleNamespace(guard=lambda io, owner: None)
    io = SimpleNamespace(backend=SimpleNamespace(contract_schema_phase=phase), contract_admission=admission)
    phase.admission = admission  # Explicit synthetic authority seam; no production qualification.
    database.owner, database.release_io = owner, io
    if fault == 'owner':
        database.owner = object()
    if fault == 'io':
        database.release_io = object()
    if fault == 'phase':
        phase.progress.state = 'uncertain_candidate'
    if fault == 'missing':
        database.rows.pop()
    if fault == 'duplicate':
        database.rows.append(database.rows[-1])
    if fault == 'hash':
        database.rows[-1] = {**database.rows[-1], 'sha256': '0'*64}
    if fault == 'runtime':
        database.read_runtime_schema = lambda: {'checks': {}, 'body': ''}
    before = copy.deepcopy(phase.progress.__dict__)
    if fault is None:
        assert cb._schema_versions(io, owner) == [r['version'] for r in schema.migration_contracts(ROOT)]
    else:
        with pytest.raises((ValueError, RuntimeError)):
            cb._schema_versions(io, owner)
    assert {k:v for k,v in phase.progress.__dict__.items() if k != 'owner'} == {k:v for k,v in before.items() if k != 'owner'}
    assert phase.progress.owner is owner
