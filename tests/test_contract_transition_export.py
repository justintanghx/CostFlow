"""Offline rejection/paired-SQL checks, not production qualification."""
import hashlib
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import contract_transition_export as export
import contract_transition_readback as readback
from contract_production_sessions import ExistingPsqlSession
from contract_publication_queries import parameter_keys
from contract_transition_transport import CandidateAPI


def identity():
    return dict(org_id="local", user_id="owner", run_id="00000000-0000-0000-0000-000000000001",
                rebuild_id="a" * 64)


def receipt():
    return dict(run_id=identity()["run_id"], rebuild_id="a" * 64, source_hash="b" * 64,
                receipt={"audit_id": "audit", "queued_jobs": []},
                jobs=[dict(job_id="original-job", job_type="recalculate_project_rollups", status="succeeded")])


def session():
    value = ExistingPsqlSession.__new__(ExistingPsqlSession)
    value.read_only = True
    value.info = SimpleNamespace(transaction_status=2)
    value._publication_identity = identity()
    value._publication_pairs = frozenset()
    value.allowed = frozenset()
    value.parameters = frozenset()
    value.guard = lambda: None
    value._request = lambda *a, **k: []
    return value


def test_missing_capability_fails_before_probe_even_with_injected_flags(monkeypatch):
    calls = []
    io = SimpleNamespace(contract_input_phase="preflight", capability=True,
                         production_export_ready=True, input_stream=object())
    monkeypatch.setattr(export, "_guard", lambda *a: None)
    monkeypatch.setattr(export, "_qualification", lambda *a: (calls.append("reviewed") or {"bridge_root": "unused", "bridge_modules": {}}, {}))
    monkeypatch.setattr("contract_publication_queries.prepare_fixed_readers", lambda *a: None)
    monkeypatch.setattr(export, "_bind_reader_mode", lambda *a: None)
    with pytest.raises(export.ProductionExportNotReady) as caught:
        export.preflight_native_export(io, object(), object())
    assert calls == ["reviewed"] and "production" in " ".join(caught.value.missing)
    assert caught.value.code == "production_native_export_integration_unverified"
    assert caught.value.missing == ("production_owner_admission_and_independent_production_reference",
                                    "four_public_entrypoint_production_qualification")
    assert not export._STATES


@pytest.mark.parametrize("entry,args", [
    (export.validate_native_export_preflight, ({"schema": "contract_native_export_preflight.v1"},)),
    (export.verify_live_native_export, (object(), {"scope": "worker", "completed": True})),
    (export.validate_native_export_result, ({}, {"passed": True, "xlsx_sha256": "a" * 64})),
])
def test_caller_dict_cannot_replace_private_state(monkeypatch, entry, args):
    monkeypatch.setattr(export, "_guard", lambda *a: None)
    with pytest.raises(ValueError, match="No matching owner-bound"):
        entry(SimpleNamespace(), object(), object(), *args)


def test_fixed_pairs_cannot_cross_product_or_expand_global_allowlist():
    s = session()
    pairs = export.publication_pairs(identity(), receipt())
    s._publication_pairs = frozenset((hashlib.sha256(sql.encode()).hexdigest(), parameter_keys(params))
                                      for sql, params in pairs)
    for sql, params in pairs:
        s.execute(sql, params)
    for sql, params in ((export.PUBLICATION_MODE_SQL, ("local", "original-job")),
                        (export.PUBLICATION_LINK_SQL, ("original-job",)),
                        (export.PUBLICATION_LINK_SQL, ("local", "other-job"))):
        with pytest.raises(ValueError, match="pair"):
            s.execute(sql, params)
    assert not s.allowed and not s.parameters
    s.read_only = False
    with pytest.raises(ValueError, match="pair"):
        s.execute(*pairs[0])


def test_registration_rereads_actual_receipt_before_grant(monkeypatch):
    s = session()
    @contextmanager
    def transaction(**kwargs):
        assert kwargs == {"read_only": True}
        yield
    s.transaction = transaction
    s.execute = lambda sql, params=None: SimpleNamespace(fetchall=lambda: [
        {"readonly": "on", "isolation": "repeatable read"}])
    calls = []
    def actual(connection, bound, expected, **kwargs):
        calls.append((connection, bound, expected, kwargs))
        return receipt()
    monkeypatch.setattr(readback, "read_receipt", actual)
    assert s.register_contract_publication(identity(), receipt()) == 3
    assert calls[0][2]["source_hash"] == "b" * 64
    monkeypatch.setattr(readback, "read_receipt", lambda *a, **k: {**receipt(), "source_hash": "c" * 64})
    with pytest.raises(ValueError, match="receipt differs"):
        s.register_contract_publication(identity(), receipt())


@pytest.mark.parametrize("readonly,bound", [(False, identity()), (True, None), (True, {})])
def test_maintenance_recovery_or_unbound_session_cannot_register(readonly, bound):
    s = session()
    s.read_only, s._publication_identity = readonly, bound
    with pytest.raises(ValueError, match="Original runtime"):
        s.register_contract_publication(identity(), receipt())


def test_auth_keeps_original_return_and_real_context():
    api = CandidateAPI.__new__(CandidateAPI)
    api.identity = SimpleNamespace(user_id="user", org_id="local")
    user = dict(user_id="user", org_id="local", role="admin", project_ids=["S0047"],
                display_name="Actual User", force_password_change=False)
    api._request = lambda *a: user
    assert api.authenticate() is None
    assert api.auth_me_user == user and api.auth_me_user is not user
    user["project_ids"].append("changed")
    with pytest.raises(ValueError):
        api.authenticate()


def _orchestration_fixture(monkeypatch):
    """Pure control-flow fixture. No DB, API, renderer, admission or protocol claim."""
    from datetime import UTC, datetime, timedelta

    events = []
    actor = SimpleNamespace(**identity(), bearer='never-log-bearer',
                            actor_session_id='never-log-session', preview_token='never-log-preview')
    owner = object()
    io = SimpleNamespace(contract_input_phase='preflight', input_stream=object(),
                         deadline=datetime.now(UTC)+timedelta(seconds=60),
                         clock=lambda: datetime.now(UTC), guard=lambda owner: None)
    api = CandidateAPI.__new__(CandidateAPI)
    api.io, api.owner, api.identity = io, owner, actor
    api.auth_me_user = {'user_id': 'owner', 'org_id': 'local'}
    api.authenticate = lambda: events.append('authenticate')
    binding = dict(client_source_hash='b' * 64, candidate_image='sha256:' + 'a' * 64, run_id=actor.run_id,
                   rebuild_id=actor.rebuild_id, deadline=io.deadline.isoformat(),
                   org_id='local', project_id='S0047', nonce='e'*64,
                   protocol='costflow.native_export_duplex.live.v1')
    state = dict(phase='probed', binding=binding, writer=object(), reference={'schema': 'costflow.native_export_qualified_render.v1', 'input_identity': {}},
                 proof={'reference': {'sha256': 'b' * 64}}, modules={})
    def checked_state(*args):
        assert state['phase'] in args[-1]
        return state
    monkeypatch.setattr(export, '_state', checked_state)
    def database(*args):
        events.append('database')
        return {'fresh_transaction': events.count('database')}
    monkeypatch.setattr(export, '_database_inputs', database)
    monkeypatch.setattr(export, '_bind_capture', lambda value: events.append('bind_capture') or {})
    manifest = SimpleNamespace(revision='1', content_hash='c' * 64)
    def capture(unused):
        events.append('http')
        return {'project_facts': (manifest, {}), 'cost_summary': (manifest, {})}
    packet = {'capture_scope': 'live_post_transition', 'binding': binding}
    def write(*args):
        events.append('write_capture')
        return export._sha(b'canonical')
    def read(*args):
        events.append('read_xlsx')
        return b'actual-returned-by-fixture'
    def render(*args, **kwargs):
        events.append('render')
        assert args[0] == b'actual-returned-by-fixture'
        return dict(xlsx_sha256='d' * 64, readback_content_hash='e' * 64,
                    normalized_input_sha256='f' * 64, cell_checks={'fixture_only': True})
    def eof(unused):
        events.append('eof')
        io.contract_input_phase = 'complete'
    io.finish_contract_input = eof
    state['modules'] = {
        'preflight_protocol': SimpleNamespace(preflight_exchange=lambda *a: {'binding': binding, 'scope': 'native_grid_duplex_probe_only'}),
        'capture_current': SimpleNamespace(capture_current=capture),
        'export_capture_protocol': SimpleNamespace(packet_from_capture=lambda *a, **k: packet,
                                                   canonical=lambda value: b'canonical', write_capture=write),
        'export_input_identity': SimpleNamespace(require_qualified_input=lambda *a, **k: events.append('reference')),
        'export_packet': SimpleNamespace(read_return=read),
        'verify_rendered_bytes': SimpleNamespace(verify_qualified_render_bytes=render),
    }
    state['core'] = export._NativeExportState(io, owner, binding, state['reference'], state['modules'], state['writer'])
    state['core'].probe(io, owner)
    io.contract_input_phase = 'export'
    business = {'scope': 'database_only_not_export_qualification', 'receipt': receipt()}
    return io, owner, actor, api, business, state, events


def test_pure_orchestration_orders_fresh_reads_reference_render_and_eof(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    result = export.verify_live_native_export(io, owner, actor, api, business)
    assert events == ['authenticate', 'database', 'http', 'database', 'bind_capture',
                      'reference', 'write_capture', 'read_xlsx', 'render', 'eof']
    assert state['before']['fresh_transaction'] == 1
    assert state['after']['fresh_transaction'] == 2
    assert state['core']._raw == b'actual-returned-by-fixture'
    assert export.validate_native_export_result(io, owner, actor, business, result) == result
    assert events[-2:] == ['bind_capture', 'render']
    with pytest.raises(ValueError, match='retained actual'):
        export.validate_native_export_result(io, owner, actor, business, {**result, 'xlsx_sha256': '0' * 64})


def test_reference_mismatch_does_not_send_capture_or_consume_xlsx(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    def reject(*args, **kwargs):
        raise ValueError('reference mismatch')
    state['modules']['export_input_identity'].require_qualified_input = reject
    with pytest.raises(ValueError, match='reference mismatch'):
        export.verify_live_native_export(io, owner, actor, api, business)
    assert state['phase'] == 'failed'
    assert 'write_capture' not in events and 'eof' not in events


def test_eof_failure_never_retains_success_result(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    def trailing(unused):
        raise ValueError('unexpected suffix')
    io.finish_contract_input = trailing
    with pytest.raises(ValueError, match='unexpected suffix'):
        export.verify_live_native_export(io, owner, actor, api, business)
    assert state['phase'] == 'failed' and 'result' not in state
    assert 'render' in events


def test_reviewed_old_or_collapsed_protocol_cannot_reach_preflight():
    with pytest.raises(ValueError, match='implementation missing'):
        export._require_live_protocol(SimpleNamespace())
    constants = dict(LIVE_PROTOCOL='costflow.native_export_duplex.live.v1',
                     ISOLATED_PROTOCOL='costflow.native_export_duplex.v1')
    with pytest.raises(ValueError, match='not distinct'):
        export._require_live_protocol(SimpleNamespace(**constants, protocol_scope=lambda _: 'isolated_rehearsal'))
    export._require_live_protocol(SimpleNamespace(**constants, protocol_scope=lambda protocol:
        'live_post_transition' if protocol == constants['LIVE_PROTOCOL'] else 'isolated_rehearsal'))


def test_shared_core_owner_and_probe_are_not_replayable(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    core = state['core']
    core.validate_probe(io, owner, state['binding'])
    assert events == []
    with pytest.raises(ValueError, match='owner or phase'):
        core.probe(io, owner)
    with pytest.raises(ValueError, match='owner or phase'):
        core.validate_probe(io, object(), state['binding'])
    with pytest.raises(ValueError, match='owner or phase'):
        core.finish_input(io, owner)
    assert events == []


def test_shared_core_retains_exact_packet_and_rendered_proof(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    export.verify_live_native_export(io, owner, actor, api, business)
    with pytest.raises(ValueError, match='retained result'):
        state['core'].validate_result(io, owner, {**state['packet'], 'extra': True}, state['rendered'])
    with pytest.raises(ValueError, match='retained result'):
        state['core'].validate_result(io, owner, state['packet'], {**state['rendered'], 'cell_checks': {}})


def test_shared_core_probe_return_cannot_mutate_retained_binding(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    io.contract_input_phase = 'preflight'
    state['modules']['preflight_protocol'].preflight_exchange = lambda out, reader, binding: {
        'binding': binding, 'scope': 'native_grid_duplex_probe_only'}
    core = export._NativeExportState(io, owner, state['binding'], state['reference'], state['modules'], state['writer'])
    result = core.probe(io, owner)
    result['binding']['nonce'] = '0' * 64
    core.validate_probe(io, owner, state['binding'])
    with pytest.raises(ValueError, match='binding changed'):
        core.validate_probe(io, owner, result['binding'])


def test_shared_core_rejects_proposal_before_pipe_activity(monkeypatch):
    io, owner, actor, api, business, state, events = _orchestration_fixture(monkeypatch)
    reference = dict(state['reference'], schema='costflow.isolated_render_reference_proposal.v1')
    before = list(events)
    with pytest.raises(ValueError, match='owner-bound render reference schema'):
        export._NativeExportState(io, owner, state['binding'], reference, state['modules'], state['writer'])
    assert events == before


def test_production_gate_is_unconditional_after_isolated_evidence():
    with pytest.raises(export.ProductionExportNotReady) as caught:
        export._require_registered_dependencies()
    assert caught.value.missing == export.MISSING_DEPENDENCIES
    assert all('production' in item for item in caught.value.missing)
