"""The Lark renewal predicate must hold with the production PostgreSQL role."""

import asyncio
import json
import os
import uuid

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from business_api.lark_login_store import PostgresLarkStore
from business_api.postgres_pool import AsyncPostgresPool
from tests.test_business_api_cloud_authority_real_postgres import _scoped_admin_dsn
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_lark_renewal_is_bounded_and_cannot_revive_expired_or_revoked_session(postgres_dsn):
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario():
        admin = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        pool = AsyncPostgresPool(postgres_dsn)
        token_hashes = ("a" * 64, "b" * 64)
        session_ids = (str(uuid.uuid4()), str(uuid.uuid4()))
        try:
            async with admin.cursor() as cur:
                await cur.execute("""create table business_lark_sessions (
                    token_hash text primary key, session_id uuid not null unique,
                    user_id uuid not null, identity jsonb not null,
                    proof_hash text not null, expires_at double precision not null,
                    revoked boolean not null default false)""")
                await cur.execute("grant select, update on business_lark_sessions to costflow_business")
                await cur.execute("alter table business_lark_sessions enable row level security")
                await cur.execute("""create policy lark_session_runtime on business_lark_sessions
                    for all to costflow_business using (true) with check (true)""")
                for token_hash, session_id in zip(token_hashes, session_ids, strict=True):
                    await cur.execute("""insert into business_lark_sessions
                        (token_hash,session_id,user_id,identity,proof_hash,expires_at)
                        values (%s,%s,%s,%s::jsonb,%s,%s)""", (
                            token_hash, session_id, str(uuid.uuid4()),
                            json.dumps({"provider": "lark"}), "synthetic-proof", 4600.0,
                        ))
            await admin.commit()
            store = PostgresLarkStore(pool)
            assert await store.session(token_hashes[0], 2800.0)
            assert await store.renew_session(token_hashes[0], session_ids[0], 2800.0, 6400.0)
            assert await store.session(token_hashes[0], 4601.0)
            assert await store.session(token_hashes[1], 4601.0) is None
            assert not await store.renew_session(token_hashes[1], session_ids[1], 4601.0, 8200.0)
            async with admin.cursor() as cur:
                await cur.execute(
                    "update business_lark_sessions set revoked=true where token_hash=%s",
                    (token_hashes[0],),
                )
            await admin.commit()
            assert not await store.renew_session(token_hashes[0], session_ids[0], 5000.0, 8600.0)
            assert await store.session(token_hashes[0], 5000.0) is None
        finally:
            await pool.close()
            await admin.close()

    asyncio.run(scenario())
