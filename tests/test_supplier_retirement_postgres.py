"""Archived source rows, supplier migration and code retention are one transaction."""

import asyncio
import os
import uuid

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.supplier_retirement import attach_retained_recognition, ensure_supplier_retirement
from tests.test_business_api_postgres_roundtrip import (
    _ADMIN_DSN_ENV,
    _run_async,
    _schema_scoped_sql,
)
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def _apply_retirement_schema(dsn, schema):
    from scripts.phase9_shadow_gate import discover_migrations

    admin_dsn = make_conninfo(os.environ[_ADMIN_DSN_ENV], options=conninfo_to_dict(dsn)["options"])
    with psycopg.connect(admin_dsn) as connection:
        # Exercise the actual 055-to-current upgrade before current readers run.
        for migration in discover_migrations():
            if migration.version >= "056":
                connection.execute(_schema_scoped_sql(f"business_api/sql/{migration.filename}", schema))


@pytest.mark.parametrize("postgres_dsn", ["055"], indirect=True)
def test_retirement_retains_only_eligible_recognition_across_fetch_boundaries(postgres_dsn):
    _run_async(_retire_multiple_batches(postgres_dsn))


async def _retire_multiple_batches(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select current_schema() as name")
                schema = (await cur.fetchone())["name"]
                await cur.execute("insert into cloud_worker_master(id,org_id,worker_name,scope_cost_code) "
                                  "values('batch-worker','local','Recipient A','01-01-0010')")
                # More than two fetches, with ineligible rows around the batch
                # edges. Excluding these rows must not truncate later results.
                await cur.execute("""insert into source_transactions(source_key,record_key,payee,amount,is_deleted)
                    select 'ramp','batch-' || lpad(n::text,4,'0'),
                           case when n=1000 then 'Recipient B' else 'Recipient A' end,
                           '10',case when n=1 then 1 else 0 end
                    from generate_series(0,1004) n""")
                await cur.execute("""insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,cost_code,split_amount,output_revision)
                    select 'local','ramp','batch-' || lpad(n::text,4,'0'),n+10000,
                           'batch-' || lpad(n::text,4,'0'),0,n,n<>999,
                           'project-1','Published project','confirmed',
                           case when n=500 then '' when n=1001 then '01-01-0000' else '01-01-0010' end,
                           case when n=499 then 'user' else 'confirmed' end,'01-01-0010',10,1
                    from generate_series(0,1004) n""")
                await cur.execute("select * from source_transactions order by source_key,record_key")
                sources_before = await cur.fetchall()
                await cur.execute("select * from business_flow_projection_leaf_rows order by source_key,record_key,row_id")
                leaves_before = await cur.fetchall()
        await asyncio.to_thread(_apply_retirement_schema, dsn, schema)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select * from source_transactions order by source_key,record_key")
                upgraded_sources = await cur.fetchall()
                # Migration 085 adds OCC metadata; every pre-existing source
                # field must survive the upgrade, and retirement must preserve
                # the entire current row, including the new version token.
                for before, after in zip(sources_before, upgraded_sources, strict=True):
                    assert set(after) - set(before) == {"fingerprint_input_version"}
                    assert {key: after[key] for key in before} == before
                    assert isinstance(after["fingerprint_input_version"], uuid.UUID)
                assert await ensure_supplier_retirement(cur)
                expected = {f"batch-{n:04d}" for n in range(1005) if n not in {1, 499, 500, 999, 1000, 1001}}
                expected.update({"published-1-0", "published-1-1"})
                await cur.execute("select row_id from business_retained_flow_recognition")
                assert {row["row_id"] for row in await cur.fetchall()} == expected
                await cur.execute("select summary from business_supplier_retirement")
                assert (await cur.fetchone())["summary"]["retained_codes"] == len(expected) == 1001
                assert not await ensure_supplier_retirement(cur)
                await cur.execute("select * from source_transactions order by source_key,record_key")
                assert await cur.fetchall() == upgraded_sources
                await cur.execute("select * from business_flow_projection_leaf_rows order by source_key,record_key,row_id")
                assert await cur.fetchall() == leaves_before
    finally:
        await repository._pool.close()


@pytest.mark.parametrize("postgres_dsn", ["055"], indirect=True)
def test_retirement_preserves_costs_and_rolls_back_partial_migration(postgres_dsn):
    _run_async(_retire(postgres_dsn))


async def _retire(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select current_schema() as name")
                schema = (await cur.fetchone())["name"]
                await cur.execute("insert into cloud_worker_master(id,org_id,worker_name,labor_trade,scope_cost_code,day_rate) "
                                  "values('old-worker','local','Recipient A','Labor','01-01-0010',200)")
                await cur.execute("select row_id,recognized_cost_code,split_amount from business_flow_projection_leaf_rows order by row_id")
                before = await cur.fetchall()
        await asyncio.to_thread(_apply_retirement_schema, dsn, schema)
        with pytest.raises(RuntimeError, match="later failure"):
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await ensure_supplier_retirement(cur)
                    raise RuntimeError("later failure")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from business_supplier_retirement")
                assert (await cur.fetchone())["count"] == 0
                await cur.execute("select revision from business_dependency_revisions where org_id='local' and scope_key='global'")
                assert await cur.fetchone() is None
                await cur.execute("select count(*) as count from business_retained_flow_recognition")
                assert (await cur.fetchone())["count"] == 0
                assert await ensure_supplier_retirement(cur)
                assert not await ensure_supplier_retirement(cur)
                await cur.execute("select revision from business_dependency_revisions where org_id='local' and scope_key='global'")
                assert (await cur.fetchone())["revision"] == 1
                await cur.execute("select row_id,recognized_cost_code,split_amount from business_flow_projection_leaf_rows order by row_id")
                assert await cur.fetchall() == before
                for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                    await cur.execute("select has_table_privilege(current_user, 'business_retired_worker_master', %s) as writable", (privilege,))
                    assert not (await cur.fetchone())["writable"]
                await cur.execute("select * from business_retired_worker_master where id='old-worker'")
                assert (await cur.fetchone())["day_rate"] == 200
                await cur.execute("select vendor_id,scope_cost_codes from cloud_vendor_master where vendor_id='A'")
                assert (await cur.fetchone())["scope_cost_codes"] == "01-01-0010"
                await cur.execute("select summary from business_supplier_retirement")
                assert (await cur.fetchone())["summary"] == {"archived_rows": 1, "active_links": 1,
                    "suppliers": 1, "conflicts": 0, "retained_codes": 2}
                await cur.execute("select * from source_transactions order by record_key")
                sources = await attach_retained_recognition(cur, [dict(row) for row in await cur.fetchall()])
                assert len(sources[0]["_retained_recognition"]) == 2
                assert "_retained_recognition" not in sources[1]
                await cur.execute("select count(*) as count from business_mutations where user_id='system:supplier-retirement'")
                assert (await cur.fetchone())["count"] == 1
    finally:
        await repository._pool.close()

@pytest.mark.parametrize("postgres_dsn", ["055"], indirect=True)
def test_retained_code_survives_real_rebuild_only_while_source_identity_matches(postgres_dsn):
    _run_async(_rebuild_retired_source(postgres_dsn))


async def _rebuild_retired_source(dsn):
    from business_api.analysis_projections import _load_supplier_rows
    from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
    from business_api.project_analysis_outputs import _build_with_transaction_reader

    repository = PostgresBusinessRepository(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select current_schema() as name")
                schema = (await cur.fetchone())["name"]
                await cur.execute("insert into cloud_worker_master(id,org_id,worker_name,labor_trade,scope_cost_code) "
                                  "values('retained-worker','local','Acme','Labor','01-00-0010')")
                await cur.execute("update cloud_project_master set project_name='Project One' where project_id='project-1'")
                await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                  "values('local','01-00-0010','Framing Labor',3)")
                await cur.execute("insert into source_transactions(source_key,record_key,payee,amount,sw_project_addr,flow_type,status) "
                                  "values('speed_lark','retained-source','Acme','100','Project One','Speed Lark','Approved')")
        await asyncio.to_thread(_apply_retirement_schema, dsn, schema)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=1) == 1
                # Seed the previously persisted legacy fallback, using the actual
                # SplitEngine identity produced from the unchanged source.
                await cur.execute("select recognized_project_id from business_flow_projection_leaf_rows where is_leaf")
                assert (await cur.fetchone())["recognized_project_id"] == "project-1"
                await cur.execute("update business_flow_projection_leaf_rows set recognized_cost_code='01-00-0010', "
                                  "recognized_cost_code_state='confirmed' where is_leaf")
                assert await ensure_supplier_retirement(cur)
                await cur.execute("select split_amount from business_flow_projection_leaf_rows where is_leaf")
                assert float((await cur.fetchone())["split_amount"]) == 100
                masters = await _build_with_transaction_reader(cur, lambda fetch: _load_supplier_rows(fetch, org_id="local", project_ids=()))
                master = next(row["values"] for row in masters if row["values"]["vendor_id"] == "vendor-1")
                assert master["retirement_notes"][0]["worker_name"] == "Acme"
                await cur.execute("update source_transactions set amount='150' where record_key='retained-source'")
                assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=2) == 1
                await cur.execute("select recognized_cost_code,split_amount from business_flow_projection_leaf_rows where is_leaf")
                row = await cur.fetchone()
                assert row["recognized_cost_code"] == "01-00-0010" and float(row["split_amount"]) == 150
                await cur.execute("update source_transactions set desc_details='Changed source without a code' where record_key='retained-source'")
                assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=3) == 1
                await cur.execute("select recognized_cost_code,split_amount from business_flow_projection_leaf_rows where is_leaf")
                row = await cur.fetchone()
                assert not row["recognized_cost_code"] and float(row["split_amount"]) == 150
    finally:
        await repository._pool.close()
