"""Compact wire contract and read-only server evidence checks."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy

import pytest
from pydantic import ValidationError

from business_api.models import CompactMutationReceiptRequest, MutationBatchRequest, UserContext
from business_api.mutation_batches import batch_request_hash
from business_api.mutation_receipts import read_compact_mutation_receipt
from business_api.repository import MutationRejected
from costflow.services.cloud_runtime import MutationCommand
from costflow.services.mutation_receipt_query import compact_receipt_query
from costflow.services.pending_edit import pending_edit_request


def original(count=1):
    return pending_edit_request(tuple(MutationCommand(operation='upsert', entity_type='project_profile',
        entity_id=f'project-{i}', field_key='project_type', expected_revision='7',
        payload={'field_key': 'project_type', 'new_value': '保密 secret' * 2000},
        idempotency_key=f'id-{i}', client_mutation_id=f'client-{i}') for i in range(count)))


def test_hash_compatibility_and_payload_size():
    for count in (1, 2):
        request = original(count)
        saved = deepcopy(request)
        compact = compact_receipt_query(request)
        assert request == saved
        assert len(str(compact)) < 600
        assert 'secret' not in str(compact)
        CompactMutationReceiptRequest.model_validate(compact)
        if count > 1:
            assert compact['request_hash'] == batch_request_hash(MutationBatchRequest.model_validate(
                {key: value for key, value in request.items() if key != 'kind'}))
        changed = deepcopy(request)
        changed['commands'][0]['expected_revision'] = '8'
        assert compact_receipt_query(changed)['request_hash'] != compact['request_hash']
        changed = deepcopy(request)
        changed['commands'][0]['payload']['new_value'] = 'changed'
        assert compact_receipt_query(changed)['request_hash'] != compact['request_hash']


def test_compact_schema_forbids_content_and_duplicate_ids():
    value = compact_receipt_query(original())
    with pytest.raises(ValidationError):
        CompactMutationReceiptRequest.model_validate({**value, 'payload': {'new_value': 'no'}})
    value['commands'][0]['payload'] = {}
    with pytest.raises(ValidationError):
        CompactMutationReceiptRequest.model_validate(value)


class Repository:
    def __init__(self, request):
        self.rows = []
        for index, command in enumerate(request['commands']):
            self.rows.append({**command, 'expected_revision': int(command['expected_revision']),
                              'revision': 8, 'audit_id': f'audit-{index}', 'user_id': 'alice'})
        self.events = [{'event_sequence': 1, 'org_id': 'local', 'scope_key': 'project-0'}]
        self.sql = []
        self.batch = {'request_hash': compact_receipt_query(request)['request_hash'],
                      'result': {'mutations': [{'audit_id': row['audit_id'], 'revision': 8} for row in self.rows]}}
        self._pool = self

    @asynccontextmanager
    async def connection(self):
        yield self

    @asynccontextmanager
    async def cursor(self):
        yield self

    async def execute(self, sql, args=None):
        self.sql.append(sql)
        assert sql.startswith(('select ', 'set transaction isolation level repeatable read read only'))

    async def fetchall(self):
        return self.events

    async def fetchone(self):
        return self.batch

    async def _mutation_by_idempotency_key(self, cur, key):
        return next((row for row in self.rows if row['idempotency_key'] == key), None)


@pytest.mark.parametrize('count', [1, 2])
@pytest.mark.parametrize('change,status', [('none', 200), ('hash', 409), ('user', 409), ('org', 409),
    ('scope', 403), ('missing_event', 503), ('client', 409), ('missing_row', 200)])
def test_read_only_receipt_checks_server_evidence(count, change, status):
    request = original(count)
    repository = Repository(request)
    value = compact_receipt_query(request)
    user = UserContext(user_id='alice', project_ids=['project-0', 'project-1'])
    if change == 'hash':
        value['request_hash'] = '0' * 64
    if change == 'user':
        user = user.model_copy(update={'user_id': 'bob'})
    if change == 'org':
        user = user.model_copy(update={'org_id': 'different'})
    if change == 'scope':
        user = user.model_copy(update={'project_ids': []})
    if change == 'missing_event':
        repository.events = []
    if change == 'client':
        value['commands'][0]['client_mutation_id'] = 'wrong'
    if change == 'missing_row':
        repository.rows = []
    if count == 2 and change == 'missing_row':
        status = 503
    async def run():
        body = CompactMutationReceiptRequest.model_validate(value)
        if status != 200:
            with pytest.raises(MutationRejected) as caught:
                await read_compact_mutation_receipt(repository, body, user=user)
            assert caught.value.status_code == status
        else:
            result = await read_compact_mutation_receipt(repository, body, user=user)
            assert result['state'] == ('unknown' if change == 'missing_row' else 'committed')
        assert repository.sql[0].endswith('read only')
    asyncio.run(run())


def test_batch_order_and_member_link_are_not_forged():
    request = original(2)
    repository = Repository(request)
    value = compact_receipt_query(request)
    value['commands'].reverse()
    with pytest.raises(MutationRejected):
        asyncio.run(read_compact_mutation_receipt(repository, CompactMutationReceiptRequest.model_validate(value),
            user=UserContext(user_id='alice', role='admin')))


class ScopeEvidenceRepository(Repository):
    """Keep immutable event evidence separate from today's movable row scope."""

    def __init__(self, request, *, events, current_projects):
        super().__init__(request)
        self.events = events
        self.current_projects = current_projects

    async def fetchall(self):
        if 'business_change_events' in self.sql[-1]:
            return self.events
        assert 'from split_rows' in self.sql[-1]
        return [{'project_id': project} for project in self.current_projects]


@pytest.mark.parametrize('entity_type,event_scopes,current_projects,authorized,role,status', [
    pytest.param('split_row', [(10, None)], [], [], 'editor', 503, id='expired-original-row-missing'),
    pytest.param('split_row', [(10, None)], ['project-b'], ['project-b'], 'editor', 503,
                 id='expired-original-row-moved'),
    pytest.param('split_row', [(10, 'project-a')], ['project-b'], ['project-b'], 'editor', 403,
                 id='live-original-project-revoked'),
    pytest.param('split_row', [(10, 'project-a')], ['project-b'], ['project-a', 'project-b'], 'editor', 200,
                 id='live-original-and-current-project-authorized'),
    pytest.param('split_row', [(10, None), (10, 'project-a')], ['project-b'],
                 ['project-a', 'project-b'], 'editor', 200, id='live-same-event-binds-legacy-receipt'),
    pytest.param('split_row', [(10, None), (11, 'project-b')], ['project-b'], ['project-b'], 'editor', 503,
                 id='different-live-event-cannot-bind-missing-scope'),
    pytest.param('user_column_pref', [(10, '__org__')], [], [], 'editor', 200,
                 id='explicit-organization-scope-is-valid'),
    pytest.param('user_column_pref', [(10, None), (10, '__org__')], [], [], 'editor', 200,
                 id='live-same-organization-event-binds-legacy-receipt'),
    pytest.param('user_column_pref', [(10, None)], [], [], 'editor', 503,
                 id='unproven-legacy-organization-scope-stays-pending'),
    pytest.param('project_profile', [(10, None)], [], ['synthetic-row'], 'editor', 503,
                 id='unproven-legacy-fixed-project-scope-stays-pending'),
    pytest.param('split_row', [(10, None)], ['project-b'], [], 'admin', 200,
                 id='administrator-does-not-require-project-membership'),
])
def test_legacy_receipt_requires_its_own_original_scope_evidence(
    entity_type, event_scopes, current_projects, authorized, role, status,
):
    # The old request contains no project hint. A later reassignment or removal
    # must not substitute today's project for the expired original event scope.
    command = MutationCommand(operation='update' if entity_type == 'split_row' else 'upsert',
        entity_type=entity_type, entity_id='synthetic-row', field_key='remark', expected_revision='7',
        payload={'field_key': 'remark', 'new_value': 'Original input'},
        idempotency_key='legacy-original', client_mutation_id='legacy-original-client')
    request = pending_edit_request((command,))
    saved = deepcopy(request)
    repository = ScopeEvidenceRepository(request, current_projects=current_projects, events=[
        {'event_sequence': sequence, 'org_id': 'local', 'scope_key': scope}
        for sequence, scope in event_scopes])
    user = UserContext(user_id='alice', role=role, project_ids=authorized)

    async def run():
        body = CompactMutationReceiptRequest.model_validate(compact_receipt_query(request))
        if status != 200:
            with pytest.raises(MutationRejected) as caught:
                await read_compact_mutation_receipt(repository, body, user=user)
            assert caught.value.status_code == status
            assert caught.value.code == ('mutation_receipt_incomplete' if status == 503 else 'project_access_denied')
        else:
            result = await read_compact_mutation_receipt(repository, body, user=user)
            assert result['state'] == 'committed'
            assert result['confirmations'] == [{'idempotency_key': command.idempotency_key,
                'client_mutation_id': command.client_mutation_id, 'revision': '8'}]
        assert repository.sql[0].endswith('read only')

    asyncio.run(run())
    assert request == saved


def test_incomplete_scope_receipt_preserves_only_its_original_pending_target():
    import json
    from dataclasses import replace

    import httpx

    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady
    from costflow.services.pending_edit import pending_requests_conflict, reconcile_pending_edits

    command = MutationCommand(operation='update', entity_type='split_row', entity_id='original-row',
        field_key='remark', expected_revision='7', payload={'field_key': 'remark', 'new_value': 'Retained input'},
        idempotency_key='uncertain-original', client_mutation_id='uncertain-original-client')
    request = pending_edit_request((command,))
    saved = deepcopy(request)
    repository = ScopeEvidenceRepository(request, current_projects=['project-b'], events=[
        {'event_sequence': 10, 'org_id': 'local', 'scope_key': None}])
    user = UserContext(user_id='alice', project_ids=['project-b'])
    calls = []

    class Store:
        def read_all(self, identity):
            assert identity == ('local', 'alice')
            return (request,)

        def clear(self, identity, pending):
            raise AssertionError('an incomplete receipt must not clear the original request')

    def handle(message):
        assert message.method == 'POST' and message.url.path == '/mutations/receipt/compact'
        assert message.headers['X-CostFlow-Expected-User-Id'] == 'alice'
        value = json.loads(message.content)
        assert value == compact_receipt_query(saved) and b'Retained input' not in message.content
        calls.append(value)
        try:
            result = asyncio.run(read_compact_mutation_receipt(repository,
                CompactMutationReceiptRequest.model_validate(value), user=user))
        except MutationRejected as error:
            return httpx.Response(error.status_code, json={'detail': {'code': error.code, 'message': error.message}})
        return httpx.Response(200, json=result)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        adapter = HttpxCloudRuntimeAdapter(base_url='https://synthetic.invalid', token_provider=lambda: 'synthetic',
            session_id_provider=lambda: 'new-session', session_registrar=lambda: SessionReady('alice', 'new-session', True),
            client=client)
        store = Store()
        for _ in range(2):
            assert reconcile_pending_edits(adapter, store, ('local', 'alice')) == ((), (), True)
            assert store.read_all(('local', 'alice')) == (saved,)
    assert calls == [compact_receipt_query(saved)] * 2
    assert request == saved
    independent = pending_edit_request((replace(command, entity_id='independent-row',
        idempotency_key='independent', client_mutation_id='independent-client'),))
    same_target = pending_edit_request((replace(command,
        idempotency_key='same-target-new-input', client_mutation_id='same-target-new-input-client'),))
    assert not pending_requests_conflict(request, independent)
    assert pending_requests_conflict(request, same_target)


@pytest.mark.parametrize('status', [404, 405, 422, 503])
def test_old_server_never_falls_back_to_full_content(status):
    import httpx

    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        HttpxCloudRuntimeAdapter,
        SessionReady,
    )
    from costflow.services.pending_edit import edit_commands
    request = original()
    before = deepcopy(request)
    calls = []
    def handle(message):
        calls.append(message)
        assert message.url.path == '/mutations/receipt/compact'
        assert b'secret' not in message.content
        return httpx.Response(status, json={'detail': 'unsupported'})
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        adapter = HttpxCloudRuntimeAdapter(base_url='https://synthetic.invalid', token_provider=lambda: 'synthetic',
            session_id_provider=lambda: 'new-session', session_registrar=lambda: SessionReady('alice', 'new-session', True),
            client=client)
        with pytest.raises(CloudRuntimeError, match="unsupported") as caught:
            adapter.get_mutation_receipt(request, expected_user_id='alice')
    assert caught.value.status_code == status
    assert caught.value.code == "http_error"
    assert len(calls) == 1
    assert request == before
    assert edit_commands(request)
