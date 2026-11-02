"""Real isolated PG/API checks for pending clearing and contract assignment."""
import json
import uuid

import httpx

from business_api.project_analysis_outputs import rebuild_project_analysis
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_note_publication_postgres import _run_jobs, _snapshot, _start, _submit

postgres_dsn = _postgres_dsn


def test_pending_blank_contract_and_amount_publish_and_reject_stale_write(postgres_dsn):
    async def scenario():
        repository, _provider, app, headers = await _start(postgres_dsn, contract=True)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                        "('local','01-51-0000','Temporary Utilities',2),"
                        "('local','01-51-0013','Temp Power',3),"
                        "('local','01-52-0000','Construction Facilities',2),"
                        "('local','01-52-0019','Temp Toilet',3)")
                    await cur.execute("insert into cloud_project_budget_versions(org_id,project_id,version_id,budget_amount,"
                        "snapshot_json,column_label_map_json,recognized_json) values('local','project-1','pending-budget',7550,%s,%s,%s)",
                        (json.dumps({'values': [['01-51-0013', 'Power', 1, 'EA', 6080, 6080],
                                               ['01-52-0019', 'Toilet', 1, 'EA', 1470, 1470]]}),
                         json.dumps({'0': 'cost_code', '1': 'item', '2': 'quantity', '3': 'unit', '4': 'unit_price', '5': 'budget'}),
                         json.dumps({'0': {'cost_code': '01-51-0013 Temp Power'},
                                     '1': {'cost_code': '01-52-0019 Temp Toilet'}})))
                    await rebuild_project_analysis(cur, {'job_id': uuid.uuid4().hex, 'project_ids': ['project-1']})
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                def row(view, key):
                    return next(item for item in view['rows'] if item['row_key'] == key)

                def command(item, field, value):
                    route = item['field_mutations'][field]
                    return {key: route[key] for key in ('operation', 'entity_type', 'entity_id', 'field_key', 'revision_scope')} | {
                        'expected_revision': route['expected_revision'], 'client_mutation_id': uuid.uuid4().hex,
                        'payload': {**route['payload'], 'new_value': value}}

                _body, view = await _snapshot(client, headers)
                pending = row(view, 'scope:01-51-0000')
                assert pending['values']['subject_unincurred_dynamic_cost'] == '6,080.00'
                clear = command(pending, 'subject_unincurred_dynamic_cost', '')
                assert clear['expected_revision'] == 0
                await _submit(client, headers, clear)
                async with repository._pool.connection() as conn:
                    saved = await (await conn.execute("select override_value,revision,is_deleted from cloud_cost_code_overrides "
                        "where org_id='local' and project_id='project-1' and cost_code='01-51-0000' and field_key='unincurred'")).fetchone()
                    assert str(saved['override_value']) == '0' and saved['revision'] == 1 and saved['is_deleted'] == 0
                await _run_jobs(repository)
                first, updated = await _snapshot(client, headers)
                assert row(updated, 'scope:01-51-0000')['values']['subject_unincurred_dynamic_cost'] == ''
                assert row(updated, 'scope:01-51-0000')['values']['subject_dynamic_cost'] == ''
                # Clearing L2 retains its child's source budget. L3 pending is
                # intentionally unavailable, rather than a second forecast.
                child = row(updated, 'scope:01-51-0013')
                assert child['values']['bg_amount'] == '6,080.00'
                assert child['values']['subject_unincurred_dynamic_cost'] == ''
                assert row(updated, 'scope:01-52-0000')['values']['subject_unincurred_dynamic_cost'] == '1,470.00'
                second, independent = await _snapshot(client, headers)
                assert second['content_hash'] == first['content_hash'] and independent == updated
                stale = {**clear, 'client_mutation_id': uuid.uuid4().hex,
                         'payload': {**clear['payload'], 'new_value': '9000'}}
                rejected = await client.post('/mutations', headers={**headers, 'Idempotency-Key': stale['client_mutation_id']}, json=stale)
                assert rejected.status_code == 409

                detail = next(item for item in updated['rows'] if item['values'].get('row_id') == 'published-1-1')
                assignment = command(detail, 'attributed_contract', 'note-line')
                assignment['payload']['expected_allocation_revision'] = 1
                await _submit(client, headers, assignment)
                await _run_jobs(repository)
                _body, assigned = await _snapshot(client, headers)
                detail = next(item for item in assigned['rows'] if item['values'].get('row_id') == 'published-1-1')
                assert detail['values']['allocation_line_id'] == 'note-line'
                assert detail['values']['contract_ids'] == ['note-contract']
                amount = command(detail, 'split_amount', '264')
                await _submit(client, headers, amount)
                await _run_jobs(repository)
                _body, final = await _snapshot(client, headers)
                detail = next(item for item in final['rows'] if item['values'].get('row_id') == 'published-1-1')
                assert float(str(detail['values']['split_amount']).replace(',', '')) == 264
                assert detail['values']['allocation_line_id'] == 'note-line'
                assert row(final, 'scope:01-51-0000')['values']['subject_unincurred_dynamic_cost'] == ''
        finally:
            await repository._pool.close()
    _run_async(scenario())
