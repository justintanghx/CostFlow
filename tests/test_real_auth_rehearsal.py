"""Offline contracts only: transport/SQL doubles are not real auth acceptance."""
import asyncio
import copy
import json
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest

from scripts import real_auth_rehearsal as rehearsal


def manifest():
    return json.loads(rehearsal.MANIFEST.read_text())


def test_owner_versions_and_unresolved_identities():
    value = manifest()
    assert value['source_base_commit'] == rehearsal.BASE
    for name in ('gotrue', 'kong', 'postgrest'):
        assert value['images'][name]['digest'] is None
        assert f'{name}:immutable_digest' in rehearsal.blockers(value)
    assert 'postgres:auth_stack_compatibility' in rehearsal.blockers(value)
    assert value['real_auth_accepted'] is False


def test_claimed_readiness_cannot_enable_runtime():
    value = manifest()
    for image in value['images'].values():
        image['digest'] = 'sha256:' + 'a' * 64
    value['images']['postgres']['auth_stack_compatibility'] = 'verified'
    value['readiness'] = dict.fromkeys(rehearsal.READINESS, True)
    from scripts import real_auth_stack
    assert all(f'{name}:digest_approval' in real_auth_stack.manifest_blockers(value)
               for name in rehearsal.TAGS)


@pytest.mark.parametrize('mutation,expected', [
    (lambda m: m.update(platform='linux/arm64'), 'platform'),
    (lambda m: m['images'].pop('postgrest'), 'required_images'),
    (lambda m: m['images']['gotrue'].update(tag='supabase/gotrue:latest'), 'gotrue:owner_version'),
    (lambda m: m['images']['kong'].update(digest='sha256:' + 'g' * 64), 'kong:immutable_digest'),
    (lambda m: m.update(readiness={}), 'readiness_schema'),
])
def test_fail_closed_manifest(mutation, expected):
    value = copy.deepcopy(manifest())
    mutation(value)
    assert expected in rehearsal.blockers(value)


def test_cli_plan_and_run_have_no_external_actions(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail('offline CLI attempted external action')
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(httpx.AsyncClient, 'request', forbidden)
    monkeypatch.setattr(sys, 'argv', ['rehearsal'])
    assert rehearsal.main() == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'offline_preparation'
    monkeypatch.setattr(sys, 'argv', ['rehearsal', '--run'])
    assert rehearsal.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'blocked' and result['real_auth_accepted'] is False


def test_synthetic_identity_does_not_repr_password():
    left, right = rehearsal.SyntheticIdentity(), rehearsal.SyntheticIdentity()
    assert left.username != right.username and left.session_id != right.session_id
    assert left.email.endswith('@costflow.local')
    assert left.password not in repr(left)


async def exercise(failure=None, separate_clients=False, *, invalid_token_contract="gateway_401",
                   invalid_status=401, invalid_error_code=None, invalid_payload=None,
                   invalid_business_status=401, invalid_business_code='invalid_token',
                   invalid_business_payload=None, recovery_scheme=None):
    user = str(uuid4())
    identity = rehearsal.SyntheticIdentity()
    state = {'registered': False, 'revoked': False}
    paths = []
    rejected_requests = 0
    secret = 'never-print-this-token'

    def response(request, status=200, body=None):
        if failure == request.url.path and request.url.path != '/business/auth/me':
            return httpx.Response(503, json={'private': secret})
        return httpx.Response(status, json=body)

    def handler(request):
        nonlocal rejected_requests
        path = request.url.path
        if request.url.port == 12346:
            path = '/business' + path
        elif request.url.port == 12347:
            path = '/admin' + path
        paths.append(path)
        if path.startswith('/business/'):
            assert request.headers['X-CostFlow-Client-Version'] == rehearsal.CLIENT_VERSION
        if failure == 'malformed_json_shape':
            return httpx.Response(200, json=['private-' + secret])
        if path == '/auth/v1/admin/users':
            body = json.loads(request.content)
            assert body['email'] == identity.email and body['email_confirm'] is True
            return response(request, body={'id': 12 if failure == 'malformed_user_id' else user})
        if path == '/business/auth/login':
            body = json.loads(request.content)
            if body['password'] != identity.password:
                return response(request, 401, {'code': 'login_rejected'})
            return response(request, body={'user_id': user, 'access_token': secret})
        if path == '/auth/v1/user':
            if request.headers['Authorization'] == 'Bearer invalid':
                rejected_requests += 1
                return response(request, invalid_status, {'private': secret, 'error_code': invalid_error_code,
                                                          **(invalid_payload or {})})
            return response(request, body={'id': 'wrong' if failure == 'token_identity' else user})
        if path == '/business/auth/me':
            if request.headers.get('Authorization') == 'Bearer invalid':
                rejected_requests += 1
                return response(request, invalid_business_status, {'code': invalid_business_code,
                                                                   **(invalid_business_payload or {})})
            code = ('actor_session_id_required' if 'X-CostFlow-Actor-Session-Id' not in request.headers
                    else 'session_unknown' if not state['registered'] else
                    'session_revoked' if state['revoked'] else None)
            if code:
                if failure == 'revocation_bypassed' and code == 'session_revoked':
                    return response(request, body={'user_id': user})
                return response(request, 401, {'code': code})
            return response(request, body={'user_id': user})
        if path == '/admin/sessions/heartbeat':
            if state['revoked']:
                return response(request, 403, {'detail': {'code': 'session_revoked'}})
            state['registered'] = True
            return response(request, body={'ok': True, 'active': True, 'user_id': user})
        if path == '/rest/v1/cloud_sessions':
            assert request.url.params['session_id'] == 'eq.' + identity.session_id
            return response(request, body=(['scalar'] if failure == 'rest_scalar' else []) if failure in ('rest_row', 'rest_scalar') else [
                {'session_id': identity.session_id, 'user_id': user, 'revoked_at': None}])
        if path == '/business/auth/logout':
            state['revoked'] = True
            return response(request, body={'ok': True})
        raise AssertionError('unexpected protocol route')

    async def read_session(uid, sid):
        assert uid == user and sid == identity.session_id
        if failure == 'sql_failure':
            raise RuntimeError('postgresql://private-password-' + secret)
        if failure == 'denial_side_effect' and rejected_requests:
            return {'user_id': user, 'revoked': False}
        if failure == 'existing_session':
            return {'user_id': user, 'revoked': False}
        if not state['registered']:
            return None
        return {'user_id': user, 'revoked': False if failure == 'sql_revocation' else state['revoked']}

    async with httpx.AsyncClient(base_url='http://127.0.0.1:12345', trust_env=False,
                                 transport=httpx.MockTransport(handler)) as client:
        async with httpx.AsyncClient(base_url='http://127.0.0.1:12346', trust_env=False,
                                     transport=httpx.MockTransport(handler)) as business:
            async with httpx.AsyncClient(base_url='http://127.0.0.1:12347', trust_env=False,
                                         transport=httpx.MockTransport(handler)) as admin:
                options = {}
                from contextlib import AsyncExitStack
                async with AsyncExitStack() as recovered_clients:
                    if recovery_scheme is not None:
                        async def recovered(uid, actor, token):
                            assert uid == user and actor is identity and token == secret
                            assert state == {'registered': True, 'revoked': False}
                            assert paths[-1] == '/business/auth/me'
                            return tuple([await recovered_clients.enter_async_context(httpx.AsyncClient(
                                base_url=f'{recovery_scheme}://127.0.0.1:{port}', trust_env=False,
                                transport=httpx.MockTransport(handler))) for port in (12346, 12347)])
                        options['on_active_session'] = recovered
                    result = await rehearsal.protocol(client, anon_key='synthetic-anon',
                        service_key='synthetic-service', identity=identity, read_session=read_session,
                        business_client=business if separate_clients else None,
                        admin_client=admin if separate_clients else None,
                        invalid_token_contract=invalid_token_contract, **options)
    assert secret not in json.dumps(result) and identity.password not in json.dumps(result)
    return result, paths


def test_recovery_resumes_all_retained_logout_revocation_checks():
    result, paths = asyncio.run(exercise(separate_clients=True, recovery_scheme='https',
        invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
        invalid_status=403, invalid_error_code='bad_jwt'))
    assert len(result['protocol_checks']) == 15
    assert result['protocol_checks'][-4:] == ['logout', 'postgres_revocation_readback', 'revoked_session', 'revoked_heartbeat']
    assert '/business/auth/logout' in paths and result['real_auth_accepted'] is False


def test_recovery_refuses_plaintext_resume():
    with pytest.raises(rehearsal.RehearsalBlocked, match='recovery:loopback_tls_required'):
        asyncio.run(exercise(separate_clients=True, recovery_scheme='http',
            invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
            invalid_status=403, invalid_error_code='bad_jwt'))


def test_native_default_protocol_cannot_enable_container_recovery():
    with pytest.raises(rehearsal.RehearsalBlocked, match='recovery:container_contract_required'):
        asyncio.run(exercise(recovery_scheme='https'))


def test_complete_protocol_contract_is_never_acceptance():
    result, paths = asyncio.run(exercise())
    assert result['real_auth_accepted'] is False
    assert result['protocol_checks'] == [
        'synthetic_user', 'rejected_password', 'login', 'provider_token_validation',
        'invalid_token', 'missing_session', 'unknown_session', 'heartbeat',
        'postgrest_session_readback', 'postgres_session_readback', 'protected_api',
        'logout', 'postgres_revocation_readback', 'revoked_session', 'revoked_heartbeat']
    assert paths.index('/admin/sessions/heartbeat') < paths.index('/rest/v1/cloud_sessions')


@pytest.mark.parametrize('failure,stage', [
    ('/auth/v1/admin/users', 'synthetic_user:unexpected_status_503'),
    ('/admin/sessions/heartbeat', 'heartbeat:unexpected_status_503'),
    ('token_identity', 'provider_token_validation:identity_mismatch'),
    ('rest_row', 'postgrest_session_readback:row_mismatch'),
    ('rest_scalar', 'postgrest_session_readback:row_mismatch'),
    ('sql_revocation', 'postgres_revocation_readback:row_mismatch'),
    ('revocation_bypassed', 'revoked_session:unexpected_status_200'),
    ('malformed_json_shape', 'synthetic_user:invalid_json_shape'),
    ('malformed_user_id', 'synthetic_user:invalid_identity'),
    ('sql_failure', 'session:sql_readback_failed'),
])
def test_protocol_rejects_false_positive_and_sanitizes(failure, stage):
    with pytest.raises(rehearsal.RehearsalBlocked) as error:
        asyncio.run(exercise(failure))
    assert str(error.value) == stage
    assert 'never-print-this-token' not in str(error.value)


@pytest.mark.parametrize('url', ['https://production.invalid', 'http://localhost:1234',
                                 'http://127.0.0.1:1234?dsn=private'])
def test_protocol_refuses_nonliteral_loopback_before_request(url):
    def forbidden(request):
        pytest.fail('unsafe protocol target received a request')

    async def attempt():
        async with httpx.AsyncClient(base_url=url, trust_env=False,
                                     transport=httpx.MockTransport(forbidden)) as client:
            await rehearsal.protocol(client, anon_key='unused', service_key='unused',
                                     identity=rehearsal.SyntheticIdentity(), read_session=None)

    with pytest.raises(rehearsal.RehearsalBlocked, match='loopback_gateway_required'):
        asyncio.run(attempt())


def test_client_version_matches_shipping_source():
    from costflow import __version__
    assert rehearsal.CLIENT_VERSION == __version__


def test_native_business_admin_prefixes_are_stripped_for_separate_loopback_clients():
    result, paths = asyncio.run(exercise(separate_clients=True))
    assert len(result['protocol_checks']) == 15 and result['real_auth_accepted'] is False
    assert '/business/auth/login' in paths and '/admin/sessions/heartbeat' in paths


def test_native_gotrue_requires_exact_403_bad_jwt_contract():
    result, _ = asyncio.run(exercise(invalid_token_contract="native_gotrue_403_bad_jwt",
                                    invalid_status=403, invalid_error_code="bad_jwt"))
    assert result["real_auth_accepted"] is False
    assert "invalid_token" in result["protocol_checks"]


@pytest.mark.parametrize("status,code", [(200,"bad_jwt"), (401,"bad_jwt"), (403,"unrelated")])
def test_native_gotrue_rejects_wrong_status_or_error_code(status, code):
    with pytest.raises(rehearsal.RehearsalBlocked, match="invalid_token:"):
        asyncio.run(exercise(invalid_token_contract="native_gotrue_403_bad_jwt",
                             invalid_status=status, invalid_error_code=code))


def test_default_gateway_contract_still_rejects_403():
    with pytest.raises(rehearsal.RehearsalBlocked, match="invalid_token:unexpected_status_403"):
        asyncio.run(exercise(invalid_status=403, invalid_error_code="bad_jwt"))


@pytest.mark.parametrize('flags', [[], ['--run'], ['--compatibility-probe']])
def test_kong_diagnostic_cli_requires_both_explicit_flags(monkeypatch, capsys, flags):
    monkeypatch.setattr(sys, 'argv', ['rehearsal', '--diagnose-kong-startup', *flags])
    assert rehearsal.main() == 2
    assert json.loads(capsys.readouterr().out)['reason'] == 'startup_explicit_run_probe_required'


def test_versioned_container_requires_provider_semantics_shipping_denial_and_no_session_effects():
    result, paths = asyncio.run(exercise(invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
        invalid_status=403, invalid_error_code='bad_jwt', separate_clients=True))
    assert len(result['protocol_checks']) == 15
    assert result['invalid_token_rejection'] == {
        'contract': 'kong_3_9_1_gotrue_2_189_0_403_bad_jwt', 'provider_status': 403,
        'provider_error_code': 'bad_jwt', 'business_status': 401, 'business_error_code': 'invalid_token',
        'identity_and_token_absent': True, 'independent_session_absent_before_and_after': True}
    assert paths.count('/business/auth/me') == 5  # Includes independent malformed-bearer rejection.
    assert result['real_auth_accepted'] is False


@pytest.mark.parametrize('status,code', [(200, 'bad_jwt'), (401, 'bad_jwt'), (400, 'bad_jwt'),
    (404, 'bad_jwt'), (500, 'bad_jwt'), (403, 'no_authorization'), (403, None),
    (403, 'private-sentinel-code'), (403, ['private-sentinel-code'])])
def test_container_rejects_wrong_provider_status_code_and_sanitizes_failure(status, code):
    with pytest.raises(rehearsal.RehearsalBlocked) as error:
        asyncio.run(exercise(invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
                            invalid_status=status, invalid_error_code=code))
    assert f'invalid_token:status_{status}_provider_' in str(error.value)
    assert 'sentinel' not in str(error.value) and 'never-print' not in str(error.value)


@pytest.mark.parametrize('payload', [{'id': 'private-id'}, {'access_token': 'private-token'},
    {'data': {'user': {'id': 'private-id'}}}, {'data': [{'refresh_token': 'private-token'}]}, {'session': None}])
def test_container_rejects_identity_or_token_fields_even_on_403_bad_jwt(payload):
    with pytest.raises(rehearsal.RehearsalBlocked, match='identity_or_token_present'):
        asyncio.run(exercise(invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
            invalid_status=403, invalid_error_code='bad_jwt', invalid_payload=payload))


@pytest.mark.parametrize('options,stage', [
    ({'invalid_business_status': 200}, 'invalid_token_business:unexpected_status_200'),
    ({'invalid_business_status': 403}, 'invalid_token_business:unexpected_status_403'),
    ({'invalid_business_code': 'wrong'}, 'invalid_token_business:unexpected_error_code'),
    ({'invalid_business_payload': {'data': {'user_id': 'private-id'}}}, 'invalid_token_business:identity_or_token_present'),
    ({'failure': 'denial_side_effect'}, 'invalid_token:session_side_effect'),
    ({'failure': 'existing_session'}, 'invalid_token:unexpected_existing_session'),
])
def test_container_rejects_access_or_session_side_effects(options, stage):
    with pytest.raises(rehearsal.RehearsalBlocked, match=stage):
        asyncio.run(exercise(invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
                            invalid_status=403, invalid_error_code='bad_jwt', **options))


@pytest.mark.parametrize('field', ['email', 'sub', 'token', 'identity', 'identities', 'claims',
                                  'session_id', 'jwt', 'bearer_token'])
def test_container_rejects_other_identity_fields_in_nested_denial(field):
    with pytest.raises(rehearsal.RehearsalBlocked, match='identity_or_token_present'):
        asyncio.run(exercise(invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
            invalid_status=403, invalid_error_code='bad_jwt', invalid_payload={'data': {field: 'private'}}))


@pytest.mark.parametrize('payload', [{'data': [{}] * 257}, {'data': [[[[[[[[[{}]]]]]]]]]}])
def test_container_denial_structure_is_bounded_and_fails_closed(payload):
    with pytest.raises(rehearsal.RehearsalBlocked, match='denial_body_structure_limit'):
        asyncio.run(exercise(invalid_token_contract=rehearsal.CONTAINER_INVALID_TOKEN_CONTRACT,
                            invalid_status=403, invalid_error_code='bad_jwt', invalid_payload=payload))
