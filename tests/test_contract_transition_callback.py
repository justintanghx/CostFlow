"""Offline orchestration doubles, not PostgreSQL or native-export qualification."""
import copy
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import contract_transition_callback as cb


@pytest.fixture
def setup(monkeypatch):
    import contract_source_preflight
    monkeypatch.setattr(contract_source_preflight, 'validate_reviewed_source', lambda *a: None)
    calls = []
    identity = SimpleNamespace(org_id='local', user_id='owner', run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)
    jobs = [dict(job_id='last', job_type='recalculate_project_rollups', status='queued'),
            dict(job_id='first', job_type='rebuild_split_rows', status='queued')]
    original = dict(audit_id='audit', operation_id='op', diagnostics_id='diag',
                    queued_jobs=[{k: j[k] for k in ('job_id', 'job_type')} for j in jobs],
                    contract_rebuild={'rebuild_id': 'a' * 64})
    class Runtime:
        active = False
        @contextmanager
        def transaction(self, *, read_only):
            assert read_only is True and not self.active
            self.active = True
            calls.append('begin')
            try:
                yield
            finally:
                self.active = False
                calls.append('end')
        def execute(self, statement):
            assert self.active
            assert statement in (cb.SET_REPEATABLE_READ, cb.TRANSACTION)
            return SimpleNamespace(fetchall=lambda: [{'readonly': 'on', 'isolation': 'repeatable read'}])
    runtime = Runtime()
    io = SimpleNamespace(active_contract_sessions=(None, runtime), plan={'candidate_image': 'sha256:candidate'},
        cfg={}, clock=lambda: datetime.now(UTC), deadline=datetime.now(UTC) + timedelta(minutes=2))
    state = dict(confirm_unknown=False, receipt_missing=False, job_unknown=False, job_unfinished=False)
    class API:
        def __init__(self, *_):
            pass
        def authenticate(self):
            assert not runtime.active
            calls.append('auth')
        def _target(self):
            assert not runtime.active
            return 'container'
        def confirm(self):
            assert not runtime.active
            calls.append('confirm')
            if state['confirm_unknown']:
                raise RuntimeError('private response')
            return copy.deepcopy(original)
        def run_job(self, job_id):
            assert not runtime.active
            calls.append(job_id)
            if not state['job_unfinished']:
                next(j for j in jobs if j['job_id'] == job_id)['status'] = 'succeeded'
            if state['job_unknown']:
                raise RuntimeError('private response')
            return dict(job_id=job_id, run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)
    def read(conn, bound, expected=None, *, require_completed=True):
        assert conn.active and bound['user_id'] == 'owner'
        calls.append('read')
        if state['receipt_missing']:
            raise ValueError('receipt unavailable')
        if expected is not None:
            assert expected == {**original, 'source_hash': 'e' * 64}
        if require_completed:
            assert all(j['status'] == 'succeeded' for j in jobs)
        return {'receipt': copy.deepcopy(original), 'jobs': copy.deepcopy(jobs), 'source_hash': 'e' * 64}
    def before(*_):
        assert runtime.active
        return {'baseline': 'hash'}
    def business(*_):
        assert runtime.active and all(j['status'] == 'succeeded' for j in jobs)
        return {'scope': 'database_only_not_export_qualification'}
    binding = dict(candidate_image='sha256:candidate', run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)
    binding['binding'] = dict(nonce='e' * 64, client_source_hash='f' * 64,
        run_id=identity.run_id, rebuild_id=identity.rebuild_id, candidate_image=io.plan['candidate_image'],
        org_id='local', project_id='S0047', protocol='costflow.native_export_duplex.live.v1', deadline=io.deadline.isoformat())
    io.contract_export_preflight = dict(binding, schema='contract_native_export_preflight.v1')
    verified = dict(binding, schema='contract_native_export_verified.v1', facts_revision='17', summary_revision='cost_summary:17',
        facts_content_hash='a'*64, summary_content_hash='b'*64, xlsx_sha256='c'*64, readback_content_hash='d'*64)
    bridge = SimpleNamespace(
        validate_native_export_preflight=lambda *args: args[-1],
        preflight_native_export=lambda *_: dict(binding, schema='contract_native_export_preflight.v1'),
        verify_live_native_export=lambda *_: copy.deepcopy(verified),
        validate_native_export_result=lambda *args: args[-1])
    monkeypatch.setattr(cb, 'CandidateAPI', API)
    monkeypatch.setattr(cb, 'capture_before', before)
    monkeypatch.setattr(cb, 'read_receipt', read)
    monkeypatch.setattr(cb, 'verify_business', business)
    monkeypatch.setattr(cb.importlib, 'import_module', lambda _: bridge)
    def run(argv, *, input, timeout):
        import json
        assert not runtime.active and argv[-1] == cb.RANKS
        assert json.loads(input) == ['rebuild_split_rows', 'recalculate_project_rollups']
        return '[0,4]'
    io.run = run
    return io, identity, state, bridge, calls, jobs


@pytest.mark.parametrize('mode', ['normal', 'confirm_unknown', 'job_unknown'])
def test_offline_transition_separate_snapshots_order_and_no_mutation_retries(setup, mode):
    io, identity, state, bridge, calls, _ = setup
    if mode != 'normal':
        state[mode] = True
    result = cb.run_transition(io, object(), identity)
    assert 'passed' not in result
    assert result['native_export']['facts_revision'] == '17'
    assert result['native_export']['summary_revision'] == 'cost_summary:17'
    assert calls.count('confirm') == calls.count('first') == calls.count('last') == 1
    assert calls.index('first') < calls.index('last')
    assert calls.count('begin') == calls.count('end') >= 7


@pytest.mark.parametrize('mode', ['missing_receipt', 'unfinished_job', 'running_job', 'invalid_export'])
def test_unresolved_postconfirm_outcome_keeps_drain(setup, mode):
    io, identity, state, bridge, calls, jobs = setup
    if mode == 'missing_receipt':
        state.update(confirm_unknown=True, receipt_missing=True)
    elif mode == 'unfinished_job':
        state.update(job_unknown=True, job_unfinished=True)
    elif mode == 'running_job':
        jobs[1]['status'] = 'running'
    else:
        bridge.validate_native_export_result = lambda *_: True
    with pytest.raises(cb.TransitionOutcomeUnknown) as error:
        cb.run_transition(io, object(), identity)
    assert error.value.keep_drained and not error.value.rollback_safe
    assert 'private' not in str(error.value)
    assert calls.count('confirm') == 1 and calls.count('first') <= 1 and calls.count('last') <= 1


@pytest.mark.parametrize('mode', ['missing_validator', 'boolean_preflight', 'wrong_candidate', 'missing_early_preflight'])
def test_export_gate_blocks_before_any_mutation(setup, mode):
    io, identity, state, bridge, calls, _ = setup
    if mode == 'missing_early_preflight':
        del io.contract_export_preflight
    elif mode == 'missing_validator':
        del bridge.validate_native_export_result
    elif mode == 'boolean_preflight':
        bridge.validate_native_export_preflight = lambda *_: True
    else:
        bridge.validate_native_export_preflight = lambda *_: dict(schema='contract_native_export_preflight.v1',
            candidate_image='other', run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)
    with pytest.raises(ValueError):
        cb.run_transition(io, object(), identity)
    assert not calls




def test_prepare_hook_saves_only_nonsecret_bound_evidence(setup):
    io, identity, state, bridge, calls, _ = setup
    saved = copy.deepcopy(io.contract_export_preflight)
    bridge.preflight_native_export = lambda *_: dict(saved, unexpected_private='do-not-retain')
    proof = cb.preflight_before_changes(io, object(), identity)
    assert set(proof) == {'schema', 'candidate_image', 'run_id', 'rebuild_id', 'binding'}
    assert io.contract_export_preflight == proof and not calls



@pytest.mark.parametrize('key', ['facts_revision', 'summary_revision'])
@pytest.mark.parametrize('invalid', [17, '', '   ', 'rev\n17', 'rev\x0017', 'rev\u200b17', 'r' * 257])
def test_revision_is_original_bounded_noncontrol_string(setup, key, invalid):
    io, identity, state, bridge, calls, _ = setup
    original = bridge.validate_native_export_result
    bridge.validate_native_export_result = lambda *args: {**original(*args), key: invalid}
    with pytest.raises(cb.TransitionOutcomeUnknown):
        cb.run_transition(io, object(), identity)



@pytest.mark.parametrize('stage', ['preflight', 'final'])
@pytest.mark.parametrize('key,value', [('nonce', '1' * 64), ('client_source_hash', '2' * 64),
    ('project_id', 'other'), ('protocol', 'other'), ('deadline', '2099-01-01T00:00:00+00:00')])
def test_exchange_binding_cannot_change(setup, stage, key, value):
    io, identity, state, bridge, calls, _ = setup
    name = 'validate_native_export_preflight' if stage == 'preflight' else 'validate_native_export_result'
    original = getattr(bridge, name)
    def changed(*args):
        proof = copy.deepcopy(original(*args))
        proof['binding'][key] = value
        return proof
    setattr(bridge, name, changed)
    with pytest.raises(ValueError if stage == 'preflight' else cb.TransitionOutcomeUnknown):
        cb.run_transition(io, object(), identity)
    if stage == 'preflight':
        assert not calls


def test_business_stage_does_not_consume_second_preflight_exchange(setup):
    io, identity, state, bridge, calls, _ = setup
    bridge.preflight_native_export = lambda *_: pytest.fail('second exchange prohibited')
    cb.run_transition(io, object(), identity)


def test_isolated_protocol_rejected_before_business_mutation(setup):
    io, identity, state, bridge, calls, _ = setup
    io.contract_export_preflight['binding']['protocol'] = 'costflow.native_export_duplex.v1'
    with pytest.raises(ValueError, match='exchange identity'):
        cb.run_transition(io, object(), identity)
    assert not calls
