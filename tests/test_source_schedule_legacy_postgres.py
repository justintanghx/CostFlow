"""Verify the in-place 093 path with the real scheduler and a schema-only legacy fixture."""
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, Connection, errors, sql
from psycopg.rows import dict_row

from business_api.api_source_nightly_schedule import ApiSourceNightlySchedule
from business_api.source_schedule_schema import schema_readback_sql, validate_schema_readback
from tests.test_business_api_postgres_roundtrip import _SHADOW_SCHEMA_RE, _run_async
from tests.test_source_contract_sync_postgres import USER
from tests.test_source_contract_sync_postgres import gates as _gates
from tests.test_source_contract_sync_postgres import import_dsn as _import_dsn
from tests.test_source_contract_sync_postgres import postgres_dsn as _postgres_dsn

gates, import_dsn, postgres_dsn = _gates, _import_dsn, _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
def test_legacy_project_and_vendor_schedules_keep_history_and_publish(import_dsn, gates):
    with Connection.connect(import_dsn) as db:
        base = db.execute("select current_schema()").fetchone()[0]
    assert _SHADOW_SCHEMA_RE.fullmatch(base)
    name = "costflow_lane_a_" + uuid4().hex
    assert _SHADOW_SCHEMA_RE.fullmatch(name)
    legacy = Path("tests/fixtures/source_schedule_before_093.sql").read_text(encoding="utf-8")
    upgrade = Path("business_api/sql/093_source_schedule_persistence.sql").read_text(encoding="utf-8")

    async def exercise():
        db = await AsyncConnection.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], row_factory=dict_row)
        try:
            # The DDL, sample history and temporary platform roles all roll back together.
            for role in ("anon", "authenticated"):
                if not await (await db.execute("select 1 from pg_roles where rolname=%s", (role,))).fetchone():
                    await db.execute(sql.SQL("create role {}").format(sql.Identifier(role)))
            await db.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
            await db.execute(sql.SQL("set local search_path to {},{}").format(sql.Identifier(name), sql.Identifier(base)))
            await db.execute(sql.SQL("grant usage on schema {} to costflow_business").format(sql.Identifier(name)))
            await db.execute(legacy.replace("public.", f'"{name}".'))
            await db.execute("""insert into business_api_source_schedule_configs
                (org_id,source_id,enabled,publish_enabled,config_revision,activated_at)
                select 'local',s,true,true,4,now()-interval '3 days'
                from unnest(array['project_master','vendor_master']) s""")
            await db.execute("""insert into business_api_source_schedule_heads
                select org_id,source_id from business_api_source_schedule_configs""")
            await db.execute("""insert into business_api_source_schedule_slots
                (org_id,source_id,slot_date,config_revision,state,generation,claim_id,lease_until,
                 publication_receipt,trigger_key,trigger_kind,request_hash,created_at)
                select org_id,source_id,current_date-2,4,'published',1,gen_random_uuid(),now(),
                       '{"historical":true}','nightly:prior','nightly',repeat('a',64),now()
                from business_api_source_schedule_heads""")
            read_history = """select to_jsonb(s)-'progress' as fields from business_api_source_schedule_slots s
                where trigger_key='nightly:prior' order by source_id"""
            before = await (await db.execute(read_history)).fetchall()
            assert len(before) == 2 and all(row["fields"]["actor_session_id"] is None for row in before)
            scoped = upgrade.replace("public.", f'"{name}".')
            for change, reason in (
                ("alter table business_api_source_schedule_slots add column unknown text", "unrecognized pre-093"),
                ("update business_api_source_schedule_slots set state='running', publication_receipt=null", "unfinished runs"),
            ):
                with pytest.raises(errors.RaiseException, match=reason):
                    async with db.transaction():
                        await db.execute(change)
                        await db.execute(scoped)
                assert await (await db.execute(read_history)).fetchall() == before
            await db.execute(scoped)
            await db.execute("set local role costflow_business")
            checks = await (await db.execute(schema_readback_sql().replace("public.", f'"{name}".'))).fetchone()
            validate_schema_readback(checks)
            assert await (await db.execute(read_history)).fetchall() == before

            @asynccontextmanager
            async def connection():
                yield db

            schedule = ApiSourceNightlySchedule(SimpleNamespace(connection=connection))
            for source_id in ("project_master", "vendor_master"):
                claim = await schedule.claim(source_id, user=USER)
                assert claim is not None
                await schedule.heartbeat(claim, user=USER)
                receipt = dict(source_id=source_id, slot_date=claim.slot_date.isoformat(),
                               claim_id=claim.claim_id, batch_id="isolated-"+source_id,
                               source_hash="b"*64, dependency_hash="c"*64)
                async with db.cursor() as cur:
                    await schedule.mark_published(cur, claim, user=USER, receipt=receipt)
                assert await schedule.published_receipt(claim, user=USER) == receipt
                assert await schedule.claim(source_id, user=USER) is None
            assert await (await db.execute(read_history)).fetchall() == before
            assert not await (await db.execute("""select 1 from business_api_source_schedule_configs
                where source_id='sfh_contracts'""")).fetchone()
        finally:
            await db.rollback()
            await db.close()

    _run_async(exercise())
