"""Focused real PostgreSQL/API acceptance, isolated retained fixture only."""
import httpx
import pytest

from business_api.app import create_app
from business_api.config import Settings
from costflow.services.mutation_receipt_query import compact_receipt_query
from tests.test_business_api_contracts import FakeSessionChecker
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _split_history

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize('postgres_dsn', ['production_occ'], indirect=True)


def test_compact_receipt_real_postgres_is_read_only(postgres_dsn):
    async def scenario(repository, user, edit, state):
        committed = await edit('recognized_cost_code', '02-00-0000', 1)
        async with repository._pool.connection() as connection:
            row = await (await connection.execute('select * from business_mutations where audit_id=%s',
                (committed.audit_id,))).fetchone()
        command = {key: row[key] for key in ('operation', 'entity_type', 'entity_id', 'field_key',
            'expected_revision', 'revision_scope', 'payload', 'idempotency_key', 'client_mutation_id')}
        compact = compact_receipt_query({'kind': 'mutation_single', 'idempotency_key': command['idempotency_key'],
                                        'commands': [command]})
        async def inventory():
            async with repository._pool.connection() as connection:
                return tuple([(await (await connection.execute(f'select count(*) as n from {table}')).fetchone())['n']
                    for table in ('business_mutations', 'business_change_events', 'business_compute_jobs', 'business_edit_history')])
        class Auth:
            async def user_from_bearer(self, token):
                if token == 'bob':
                    return user.model_copy(update={'user_id': 'bob'})
                if token == 'other-org':
                    return user.model_copy(update={'org_id': 'other-org'})
                return user if token == 'alice' else user.model_copy(update={'project_ids': [], 'role': 'editor'})
        app = create_app(Settings(api_version='0.1.0', min_client_version='2.2.0',
            supabase_url='http://unused-auth', supabase_anon_key='synthetic'), auth_backend=Auth(),
            session_checker=FakeSessionChecker(), repository=repository)
        headers = {'Authorization': 'Bearer alice', 'X-CostFlow-Actor-Session-Id': 'new-session',
            'X-CostFlow-Expected-User-Id': 'alice', 'X-CostFlow-Client-Version': '2.4.8'}
        before = await inventory()
        original_state = await state()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            for _ in range(2):
                response = await client.post('/mutations/receipt/compact', json=compact, headers=headers)
                assert response.status_code == 200, response.text
                assert response.json()['confirmations'][0]['revision'] == str(committed.revision)
            bad = {**compact, 'request_hash': '0' * 64}
            assert (await client.post('/mutations/receipt/compact', json=bad, headers=headers)).status_code == 409
            assert (await client.post('/mutations/receipt/compact', json=compact,
                headers={**headers, 'Authorization': 'Bearer revoked'})).status_code == 403
            for changed_command in ({**command, 'expected_revision': command['expected_revision'] + 1},
                                    {**command, 'client_mutation_id': 'wrong-client'}):
                changed = compact_receipt_query({'kind': 'mutation_single', 'idempotency_key': command['idempotency_key'],
                                                'commands': [changed_command]})
                assert (await client.post('/mutations/receipt/compact', json=changed, headers=headers)).status_code == 409
            missing_command = {**command, 'idempotency_key': 'never-submitted', 'client_mutation_id': 'never-submitted'}
            missing = compact_receipt_query({'kind': 'mutation_single', 'idempotency_key': 'never-submitted',
                                            'commands': [missing_command]})
            response = await client.post('/mutations/receipt/compact', json=missing, headers=headers)
            assert response.status_code == 200 and response.json()['state'] == 'unknown'
            for token, expected_user in (('bob', 'bob'), ('other-org', 'alice')):
                response = await client.post('/mutations/receipt/compact', json=compact,
                    headers={**headers, 'Authorization': 'Bearer ' + token, 'X-CostFlow-Expected-User-Id': expected_user})
                assert response.status_code == 409
        assert await inventory() == before
        assert await state() == original_state
    _run_async(_split_history(postgres_dsn, scenario=scenario))

def test_compact_batch_real_postgres_preserves_atomic_original(postgres_dsn):
    import copy
    import uuid

    from business_api.models import MutationBatchRequest, MutationDryRunRequest

    async def scenario(repository, user, edit, state):
        commands = [MutationDryRunRequest(operation='upsert', entity_type='project_profile', entity_id='project-1',
            expected_revision=0, revision_scope='row', field_key='project_type',
            payload={'field_key': 'project_type', 'new_value': value},
            idempotency_key=uuid.uuid4().hex, client_mutation_id=uuid.uuid4().hex)
            for value in ('Synthetic first', 'Synthetic second')]
        body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands)
        original = {'kind': 'mutation_batch', **body.model_dump(mode='json')}
        saved = copy.deepcopy(original)
        # Commit once, discard the ACK as a disconnected client would do.
        await repository.commit_mutation_batch(body, user=user, operation_id='synthetic-batch', diagnostics_id='synthetic-batch')
        compact = compact_receipt_query(original)
        async with repository._pool.connection() as connection:
            audits = await (await connection.execute('select idempotency_key,expected_revision,revision from business_mutations '
                'where idempotency_key=any(%s::text[]) order by revision', ([c.idempotency_key for c in commands],))).fetchall()
        assert [r['expected_revision'] for r in audits] == [0, 1]
        assert [r['revision'] for r in audits] == [1, 2]
        assert [c['expected_revision'] for c in original['commands']] == [0, 0]
        async def inventory():
            async with repository._pool.connection() as connection:
                # Exact persisted rows, not merely counts: catches revision/content rewrites.
                return tuple([(await (await connection.execute(
                    f'select coalesce(jsonb_agg(to_jsonb(t) order by to_jsonb(t)::text), \'[]\'::jsonb) as rows from {table} t')).fetchone())['rows']
                    for table in ('business_mutations', 'business_change_events', 'business_compute_jobs',
                                  'business_edit_history', 'business_mutation_batches', 'cloud_project_profile')])
        class Auth:
            async def user_from_bearer(self, token): return user
        app = create_app(Settings(api_version='0.1.0', min_client_version='2.2.0',
            supabase_url='http://unused-auth', supabase_anon_key='synthetic'), auth_backend=Auth(),
            session_checker=FakeSessionChecker(), repository=repository)
        headers = {'Authorization': 'Bearer alice', 'X-CostFlow-Actor-Session-Id': 'after-lost-ack',
                   'X-CostFlow-Expected-User-Id': 'alice', 'X-CostFlow-Client-Version': '2.4.8'}
        before = await inventory()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as client:
            for _ in range(3):
                result = await client.post('/mutations/receipt/compact', json=compact, headers=headers)
                assert result.status_code == 200, result.text
                assert [c['revision'] for c in result.json()['confirmations']] == ['1', '2']
                assert [c['client_mutation_id'] for c in result.json()['confirmations']] == [c.client_mutation_id for c in commands]
                assert await inventory() == before
            bad_cases = []
            bad_cases.append(({**compact, 'request_hash': '0' * 64}, 409))
            bad_cases.append(({**compact, 'commands': list(reversed(compact['commands']))}, 409))
            bad_cases.append(({**compact, 'commands': compact['commands'][:1]}, 503))
            changed = copy.deepcopy(compact)
            changed['commands'][0]['client_mutation_id'] = 'wrong-client'
            bad_cases.append((changed, 409))
            changed = copy.deepcopy(compact)
            changed['commands'][0]['idempotency_key'] = 'absent-audit-key'
            bad_cases.append((changed, 503))
            for bad, status in bad_cases:
                result = await client.post('/mutations/receipt/compact', json=bad, headers=headers)
                assert result.status_code == status, result.text
                assert await inventory() == before
        assert original == saved
    _run_async(_split_history(postgres_dsn, scenario=scenario))
