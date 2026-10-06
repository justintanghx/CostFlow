from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from test_phase9_synthetic_api_rehearsal import ten_model as shared_ten_model

from scripts import phase9_synthetic_api_rehearsal as mod
from scripts import ten_service_cloud_ci as controller

ten_model = shared_ten_model


@pytest.fixture
def session_model(monkeypatch):
    now = datetime(2026, 10, 6, tzinfo=UTC)
    guard = [(UUID(int=n), UUID(int=10), '', '', '', '', now, now, None, '', '') for n in (1, 2)]
    binding = {'run_id': 'owned', 'user_id': str(UUID(int=20)), 'session_id': str(UUID(int=30))}
    owner = SimpleNamespace(run_id='owned', seed_session_guard=guard, protocol_session_binding=binding)
    model = SimpleNamespace(owner=owner, sessions=copy.deepcopy(guard), rows=1, revoked=True,
        total=3, operators=2, factors=1, acl=(False, False, False, True, True, True),
        policies=[('costflow_business_session_select', 'SELECT', 'true', None),
                  ('costflow_business_session_update', 'UPDATE', 'true', 'true')], calls=[])

    class Cursor:
        def __init__(self, value):
            self.value = value
        def fetchone(self):
            return self.value
        def fetchall(self):
            return self.value

    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            pass
        def execute(self, query, params=()):
            model.calls.append((query, params))
            if query.startswith('select session_id,user_id,username'):
                assert params == ([row[0] for row in guard],)
                return Cursor(model.sessions)
            if 'has_table_privilege' in query:
                return Cursor(model.acl)
            if 'pg_policies' in query:
                return Cursor(model.policies)
            if query.startswith('select count(*),bool_and'):
                assert params == (binding['user_id'], binding['session_id'])
                return Cursor((model.rows, model.revoked))
            if query.startswith('select count(*) from public.cloud_sessions'):
                return Cursor((model.total,))
            if 'auth.users' in query:
                return Cursor((model.operators,))
            if 'auth.mfa_factors' in query:
                return Cursor((model.factors,))
            assert query == 'set transaction read only'
            return Cursor(None)

    monkeypatch.setattr(mod.psycopg, 'connect', lambda *_args, **_kw: Connection())
    return model


def test_current_protocol_session_is_scoped_and_other_seed_rows_preserved(session_model):
    m = session_model
    result = mod._ten_admin_sql(m.owner, 'private-dsn')
    assert result['session_rows'] == 1 and result['session_revoked'] is True
    assert result['session_scope'] == 'current_protocol' and result['total_session_rows'] == 3
    assert result['seed_session_rows'] == 2 and result['seed_sessions_unchanged'] is True
    assert result['session_acl_verified'] is True
    assert result['operator_users'] == 2 and result['verified_totp_factors'] == 1
    assert m.calls[0] == ('set transaction read only', ())
    assert all(q.split()[0].lower() in {'set', 'select'} for q, _ in m.calls)
    rendered = json.dumps(result)
    assert m.owner.protocol_session_binding['user_id'] not in rendered
    assert m.owner.protocol_session_binding['session_id'] not in rendered
    assert 'private-dsn' not in rendered


@pytest.mark.parametrize(('field', 'value', 'reason'), [
    ('rows', 0, 'ten_service_session_and_mfa_sql'),
    ('rows', 2, 'ten_service_session_and_mfa_sql'),
    ('revoked', False, 'ten_service_session_and_mfa_sql'),
    ('revoked', None, 'ten_service_session_and_mfa_sql'),
    ('operators', 1, 'ten_service_session_and_mfa_sql'),
    ('factors', 0, 'ten_service_session_and_mfa_sql'),
    ('factors', 2, 'ten_service_session_and_mfa_sql'),
    ('total', 4, 'ten_service_unexpected_session_rows'),
])
def test_strict_session_MFA_and_partition_negatives(session_model, field, value, reason):
    setattr(session_model, field, value)
    with pytest.raises(mod.smoke.SmokeFailure, match=reason):
        mod._ten_admin_sql(session_model.owner, 'private-dsn')


@pytest.mark.parametrize('change', ['delete', 'revoke', 'identity', 'presence'])
def test_seed_sessions_cannot_change(session_model, change):
    m = session_model
    if change == 'delete':
        m.sessions.pop()
    else:
        row = list(m.sessions[0])
        row[{'revoke': 8, 'identity': 1, 'presence': 7}[change]] = 'changed'
        m.sessions[0] = tuple(row)
    with pytest.raises(mod.smoke.SmokeFailure, match='ten_service_seed_sessions_changed'):
        mod._ten_admin_sql(m.owner, 'private-dsn')


@pytest.mark.parametrize('index', range(6))
def test_session_ACL_and_RLS_cannot_drift(session_model, index):
    acl = list(session_model.acl)
    acl[index] = not acl[index]
    session_model.acl = tuple(acl)
    with pytest.raises(mod.smoke.SmokeFailure, match='ten_service_session_acl_changed'):
        mod._ten_admin_sql(session_model.owner, 'private-dsn')


def test_session_policy_shape_cannot_drift(session_model):
    session_model.policies.pop()
    with pytest.raises(mod.smoke.SmokeFailure, match='ten_service_session_acl_changed'):
        mod._ten_admin_sql(session_model.owner, 'private-dsn')


@pytest.mark.parametrize('change', ['missing', 'owner', 'invalid_UUID', 'seed_collision'])
def test_protocol_identity_binding_failures_do_not_read_database(session_model, change):
    m = session_model
    if change == 'missing':
        m.owner.protocol_session_binding = None
    else:
        m.owner.protocol_session_binding = dict(m.owner.protocol_session_binding)
        m.owner.protocol_session_binding[{'owner': 'run_id', 'invalid_UUID': 'user_id',
            'seed_collision': 'session_id'}[change]] = str(m.owner.seed_session_guard[0][0]) if change == 'seed_collision' else 'wrong'
    with pytest.raises(mod.smoke.SmokeFailure, match='ten_service_protocol_(session_binding|seed_session_collision)'):
        mod._ten_admin_sql(m.owner, 'private-dsn')
    assert not m.calls


def test_safe_SQL_counts_survive_repeated_reduction_without_private_identity(session_model):
    m = session_model
    m.factors = 0
    with pytest.raises(mod.smoke.SmokeFailure) as caught:
        mod._ten_admin_sql(m.owner, 'private-dsn')
    m.owner.sql_probe.update(user_id=m.owner.protocol_session_binding['user_id'], token='private-token', rows=[('private-row',)])
    value = mod._ten_failure(caught.value, m.owner.stage, m.owner)
    for _ in range(3):
        value = controller.runtime_failure_metadata(mod.ROOT, value)
    assert value['sql_probe']['verified_totp_factors'] == 0
    assert value['sql_probe']['total_session_rows'] == 3
    assert value['sql_probe']['session_revoked'] is True
    rendered = json.dumps(value)
    assert not any(v in rendered for v in ('private-token', 'private-row', m.owner.protocol_session_binding['user_id']))


@pytest.mark.parametrize(('key', 'value'), [('session_rows', True), ('session_rows', -1),
    ('session_rows', 2**31), ('session_rows', 'private-token'), ('session_revoked', 1),
    ('session_acl_verified', 'private-token'), ('user_id', 'private-token')])
def test_SQL_probe_malformed_values_are_dropped(key, value):
    diagnostic = {'stage': 'admin_sql', 'reason': 'ten_service_session_and_mfa_sql',
        'exception_type': 'SmokeFailure', 'sql_probe': {key: value, 'seed_session_rows': 2}}
    reduced = controller.runtime_failure_metadata(mod.ROOT, diagnostic)
    assert reduced['sql_probe'] == {'seed_session_rows': 2}
    assert 'private-token' not in json.dumps(reduced)


@pytest.mark.parametrize(('field', 'value'), [('session_scope', 'global'), ('seed_session_rows', 1),
    ('seed_sessions_unchanged', False), ('session_acl_verified', False), ('operator_users', 1),
    ('verified_totp_factors', 0), ('total_session_rows', 4)])
def test_final_oracle_requires_scoped_session_baseline_ACL_and_MFA(ten_model, field, value):
    ten_model.record['readback'][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match='ten_service_protocol_readback'):
        mod.ten_service_acceptance(ten_model.record, expected_commit=ten_model.commit, expected_tree=ten_model.tree)


def test_protocol_binds_only_the_current_identity_after_TLS_readback(monkeypatch, tmp_path):
    from scripts import real_auth_recovery as recovery
    uid = str(UUID(int=20))
    owner = SimpleNamespace(run_id='owned', check=lambda: None, verify_relays=lambda: None,
        owned_loopback_port=lambda *_a, **_k: 12345)
    cert = tmp_path / 'synthetic-public-certificate'
    cert.write_text('synthetic-public-fixture')
    monkeypatch.setattr(recovery, 'tls_material', lambda *_a: (cert, cert))
    monkeypatch.setattr(recovery, 'verified_context', lambda *_a: True)
    monkeypatch.setattr(recovery, 'tls_rejections', lambda *_a: None)
    async def wait(*_a, **_k):
        pass
    monkeypatch.setattr(mod.auth_stack, 'wait_http', wait)
    async def protocol(*_a, **kw):
        await kw['on_active_session'](uid, kw['identity'], 'private-token')
        return {'protocol_checks': ['synthetic'] * 15}
    monkeypatch.setattr(mod.auth_stack.contract, 'protocol', protocol)
    async def workflow(*_a, **_kw):
        return dict(create=True, reset=True, disable=True, role_denied=True)
    monkeypatch.setattr(mod, '_ten_admin_workflow', workflow)
    def sql_readback(actual_owner, _dsn):
        b = actual_owner.protocol_session_binding
        assert b['run_id'] == 'owned' and b['user_id'] == uid
        assert UUID(b['session_id']).version == 4
        return dict(session_rows=1, session_revoked=True)
    monkeypatch.setattr(mod, '_ten_admin_sql', sql_readback)
    def handler(request):
        if request.url.scheme == 'https':
            return httpx.Response(200, json={'user_id': uid})
        return httpx.Response(401 if request.url.path == '/admin/users' else 404, json={})
    original = httpx.AsyncClient
    monkeypatch.setattr(mod.httpx, 'AsyncClient', lambda **kw: original(**kw, transport=httpx.MockTransport(handler)))
    owner.container_ids = dict(business_api='business-container', admin_service='admin-container')
    result = asyncio.run(mod._ten_protocol(owner, 'private-dsn', 'private-anon', 'private-service'))
    assert result['session_rows'] == 1 and result['tls_versions'] == ['TLSv1.2', 'TLSv1.3']
    assert 'private-token' not in json.dumps(result)
    assert uid not in json.dumps(result)
