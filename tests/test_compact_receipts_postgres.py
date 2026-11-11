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


def test_compact_client_recovers_lost_ack_without_reverting_a_later_edit(postgres_dsn, tmp_path):
    import asyncio
    import copy
    import json
    import uuid
    from dataclasses import replace

    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        MutationCommand,
        SessionReady,
    )
    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.pending_edit import (
        pending_edit_request,
        reconcile_pending_edits,
        submit_pending_edit,
    )
    from tests.test_cloud_runtime import _Protector

    async def scenario(repository, user, edit, state):
        # Preserve the actual desktop input. Never reconstruct it from an audit
        # row, which would hide differences in server normalization and hashing.
        command = MutationCommand(operation='update', entity_type='split_row', entity_id='history-split-0',
            field_key='recognized_cost_code', expected_revision='1', revision_scope='row',
            payload={'row_id': 'history-split-0', 'project_id': 'project-1',
                     'field_key': 'recognized_cost_code', 'new_value': '02-00-0000'},
            idempotency_key=uuid.uuid4().hex, client_mutation_id=uuid.uuid4().hex)
        original = pending_edit_request((command,))
        saved = copy.deepcopy(original)
        identity = (user.org_id, user.user_id)
        store = PendingHistoryStore(tmp_path, protector=_Protector())
        acting_user = user.model_copy(update={'role': 'editor'})

        class Auth:
            async def user_from_bearer(self, token):
                assert token == acting_user.user_id
                return acting_user

        app = create_app(Settings(api_version='0.1.0', min_client_version='2.2.0',
            supabase_url='http://unused-auth', supabase_anon_key='synthetic'), auth_backend=Auth(),
            session_checker=FakeSessionChecker(), repository=repository)
        tables = ('split_rows', 'business_flow_projection_leaf_rows', 'source_transactions', 'business_revisions',
                  'business_mutations', 'business_change_events', 'business_mutation_event_receipts',
                  'business_event_delivery_counter', 'business_event_scope_heads', 'business_compute_jobs',
                  'business_edit_history', 'business_mutation_batches')

        async def inventory():
            async with repository._pool.connection() as connection:
                await connection.execute('set transaction isolation level repeatable read read only')
                return {table: (await (await connection.execute(
                    f"select coalesce(jsonb_agg(to_jsonb(t) order by to_jsonb(t)::text), '[]'::jsonb) as rows from {table} t"
                )).fetchone())['rows'] for table in tables}

        loop = asyncio.get_running_loop()
        calls, lost_ack_revisions = [], []
        session_id = ['before-lost-ack']
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://isolated') as server:
            def transport(message):
                assert message.method == 'POST' and message.url.path in {'/mutations', '/mutations/receipt/compact'}
                assert message.headers['X-CostFlow-Expected-User-Id'] == user.user_id
                body = json.loads(message.content)
                calls.append((message.url.path, body))
                # The adapter runs in a worker thread. ASGI and psycopg stay on
                # this scenario's Windows-compatible loop; no loop is blocked.
                response = asyncio.run_coroutine_threadsafe(server.request(message.method, str(message.url),
                    headers=message.headers, content=message.content), loop).result(timeout=30)
                assert response.status_code == 200, response.text
                if message.url.path == '/mutations' and body['idempotency_key'] == command.idempotency_key:
                    assert not lost_ack_revisions, 'an uncertain mutation was replayed'
                    lost_ack_revisions.append(str(response.json()['revision']))
                    raise httpx.ReadTimeout('synthetic ACK lost after the real commit', request=message)
                if message.url.path == '/mutations/receipt/compact':
                    assert 'payload' not in body and all(set(item) == {'idempotency_key', 'client_mutation_id'}
                        for item in body['commands'])
                # ASGI's response body is already decoded; do not attach its
                # former compression header to the synchronous transport copy.
                headers = {key: value for key, value in response.headers.items()
                           if key not in {'content-encoding', 'content-length'}}
                return httpx.Response(response.status_code, content=response.content, headers=headers, request=message)

            with httpx.Client(transport=httpx.MockTransport(transport)) as client:
                adapter = HttpxCloudRuntimeAdapter(base_url='http://isolated', token_provider=lambda: user.user_id,
                    session_id_provider=lambda: session_id[0],
                    session_registrar=lambda: SessionReady(user.user_id, session_id[0], True), client=client)
                with pytest.raises(CloudRuntimeError) as caught:
                    await asyncio.to_thread(submit_pending_edit, adapter, original, store, identity)
                assert caught.value.code == 'transport_unavailable'
                assert lost_ack_revisions == ['2']
                assert store.read_all(identity) == (saved,)
                first, _ = await state()
                assert first['revision'] == 2 and first['recognized_cost_code'] == '02-00-0000'

                # A separate explicit intent wins after the lost ACK. The old
                # confirmation must not rebase its saved input or write it back.
                later = replace(command, expected_revision='2',
                    payload={**command.payload, 'new_value': '01-00-0000'},
                    idempotency_key=uuid.uuid4().hex, client_mutation_id=uuid.uuid4().hex)
                session_id[0] = 'after-lost-ack'
                later_result = await asyncio.to_thread(adapter.submit_mutation, later, expected_user_id=user.user_id)
                assert later_result.revision == '3'
                newest = await state()
                assert newest[0]['recognized_cost_code'] == '01-00-0000' and newest[0]['revision'] == 3
                unrelated = pending_edit_request((replace(command, entity_id='history-split-1',
                    payload={**command.payload, 'row_id': 'history-split-1'},
                    idempotency_key=uuid.uuid4().hex, client_mutation_id=uuid.uuid4().hex),))
                assert store.claim(identity, unrelated) == unrelated
                baseline = await inventory()

                for _ in range(3):
                    receipt = await asyncio.to_thread(adapter.get_mutation_receipt, original,
                                                     expected_user_id=user.user_id)
                    assert receipt['state'] == 'committed'
                    assert [item.revision for item in receipt['results']] == ['2']
                    assert store.read_all(identity) == (saved, unrelated)
                    assert await inventory() == baseline
                    assert await state() == newest

                confirmed, results, checked = await asyncio.to_thread(reconcile_pending_edits, adapter, store, identity)
                assert checked and confirmed == (command,) and [item.revision for item in results] == ['2']
                assert PendingHistoryStore(tmp_path, protector=_Protector()).read_all(identity) == (unrelated,)
                assert original == saved
                assert await inventory() == baseline
                assert await state() == newest
                assert [body['idempotency_key'] for path, body in calls if path == '/mutations'] == [
                    command.idempotency_key, later.idempotency_key]
                assert [body for path, body in calls if path == '/mutations/receipt/compact'] == [
                    *([compact_receipt_query(saved)] * 4), compact_receipt_query(unrelated)]

    _run_async(_split_history(postgres_dsn, scenario=scenario))
