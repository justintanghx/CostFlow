"""Inventory duplicate detection preserves exact parent and organization scope."""
import pytest

from business_api.models import SourceInventoryRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_identity import record_id_for_key
from costflow.services.source_delta import build_source_inventory
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize('postgres_dsn', ['production_occ'], indirect=True)
@pytest.mark.parametrize('mode', ['snapshot', 'incremental'])
@pytest.mark.parametrize('subset', ['all', 'alias', 'unique'])
def test_inventory_collision_scope_with_aliases_and_unmatched_numbers(postgres_dsn, mode, subset):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        primary = [('unique', 'Unique'), ('alias', 'Alias'), ('cross', 'Cross'),
                   ('spaced', ' Mixed '), ('blank', ''), ('zero', '0'),
                   ('none', 'none'), ('nan', 'nan'), ('deleted-peer', 'Deleted'),
                   ('other-org', 'Other')]
        peers = [('local', 'speed_lark', 'alias-peer', 'alias', 0),
                 ('local', 'payment_lark', 'cross-peer', 'cross', 0),
                 ('local', 'payment_lark', 'spaced-peer', 'mixed', 0),
                 ('local', 'speed_lark', 'blank-peer', '', 0),
                 ('local', 'speed_lark', 'zero-peer', '0', 0),
                 ('local', 'speed_lark', 'none-peer', 'none', 0),
                 ('local', 'speed_lark', 'nan-peer', 'nan', 0),
                 ('local', 'speed_lark', 'deleted', 'Deleted', 1),
                 ('other', 'payment_lark', 'org-peer', 'Other', 0),
                 ('local', 'payment_lark', 'unmatched-a', 'Unmatched', 0),
                 ('local', 'payment_lark', 'unmatched-b', 'Unmatched', 0)]
        try:
            async with repository._pool.connection() as conn:
                for org, source, key, number, deleted in [('local', 'speed_lark', k, n, 0) for k, n in primary] + peers:
                    await conn.execute('insert into source_transactions(org_id,source_key,record_key,request_no,is_deleted,source_record_id) values(%s,%s,%s,%s,%s,%s)',
                                       (org, source, key, number, deleted, str(record_id_for_key(key))))
                rows = await (await conn.execute('select * from source_transactions where org_id=%s and source_key=%s and record_key=any(%s)',
                                                  ('local', 'speed_lark', [k for k, _n in primary]))).fetchall()
            if subset != 'all':
                rows = [r for r in rows if r['record_key'] == subset]
            inventory = SourceInventoryRequest.model_validate(build_source_inventory([dict(r) for r in rows],
                source_key='speed_lark', base_revision=0, import_mode=mode))
            result = await repository.compare_source_inventory(inventory, user=UserContext(user_id='inventory-test', role='super_admin'))
            submitted = {r['record_key'] for r in rows}
            conflicts = sorted(submitted & {'alias', 'cross', 'spaced'})
            assert result.upload_record_keys == conflicts
            assert result.unchanged_count == len(rows) - len(conflicts)
            active = {k for k, _n in primary} | {k for org, source, k, _n, deleted in peers
                if org == 'local' and source == 'speed_lark' and not deleted}
            assert result.removed_record_keys == (sorted(active - submitted) if mode == 'snapshot' else [])
        finally:
            await repository._pool.close()
    _run_async(scenario())
