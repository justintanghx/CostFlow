"""Fingerprint batches retain exact content/xmin without cached array plans."""

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_import_changes import (
    persist_source_content_fingerprints,
    source_content_hash,
)
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_fingerprint_batches_are_bounded_unprepared_and_exact(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into source_transactions(source_key,record_key,amount,remark,is_deleted) "
                    "select 'speed_lark','hash:'||i::text,'100.01',case when i=0 then '' else '中文' end,"
                    "case when i=1024 then 1 else 0 end from generate_series(0,1024)i")
                await conn.execute("insert into source_transactions(source_key,record_key,amount) "
                                   "values('ramp','hash:0','999')")
                async with conn.cursor() as cur:
                    reads = []

                    class Observed:
                        async def execute(self, query, params=None, **kwargs):
                            if "from source_transactions" in query:
                                reads.append((len(params[1]), kwargs.get("prepare")))
                            return await cur.execute(query, params, **kwargs)

                        def __getattr__(self, name):
                            return getattr(cur, name)

                    keys = [f"hash:{i}" for i in range(1025)] + ["missing", "hash:0"]
                    await persist_source_content_fingerprints(Observed(), source_key="speed_lark", record_keys=keys)
                    assert reads == [(512, False), (512, False), (3, False)]
                    rows = await (await conn.execute("select *,xmin::text as source_xmin from source_transactions "
                        "where source_key='speed_lark' and is_deleted=0")).fetchall()
                    fingerprints = await (await conn.execute("select * from business_source_content_fingerprints")).fetchall()
                    actual = {r["record_key"]: (r["content_hash"], r["source_xmin"]) for r in fingerprints}
                    assert len(actual) == 1024
                    assert actual == {r["record_key"]: (source_content_hash(dict(r), "speed_lark"), r["source_xmin"]) for r in rows}
                    await persist_source_content_fingerprints(Observed(), source_key="speed_lark", record_keys=keys)
                    assert await (await conn.execute("select * from business_source_content_fingerprints order by record_key")).fetchall() == sorted(fingerprints, key=lambda r: r["record_key"])
        finally:
            await repository._pool.close()

    _run_async(scenario())
