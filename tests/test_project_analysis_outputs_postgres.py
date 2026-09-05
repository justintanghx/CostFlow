"""Shared project publication and bounded readers against real PostgreSQL."""

import asyncio
import uuid

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from business_api.read_models import InvalidReadModelCursor, ReadModelUnavailable
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


async def _seed(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_master set project_name='Published project' where project_id='project-1'")
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                              "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
            await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','A','Recipient A'),('local','B','Recipient B')")
            for index, amount in ((1, 50), (2, 20)):
                await cur.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_type,status) "
                                  "values('ramp',%s,'2026083101',%s,%s,'Ramp','Approved')",
                                  (f"published-{index}", "Recipient A" if index == 1 else "Recipient B", str(amount)))
                await cur.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,"
                                  "recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,output_revision,flow_output_revision) "
                                  "values('local','ramp',%s,%s,%s,%s,'confirmed',1,1)",
                                  (f"published-{index}", index + 900, "A" if index == 1 else "B", "Recipient A" if index == 1 else "Recipient B"))
                for split_index in range(2 if index == 1 else 1):
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                        "level,sort_order,is_leaf,recognized_project_id,recognized_project_name,recognized_project_state,"
                        "recognized_cost_code,recognized_cost_code_state,cost_code,split_amount,output_revision) "
                        "values('local','ramp',%s,%s,%s,0,%s,true,'project-1','Published project','confirmed',"
                        "'01-01-0010','confirmed','01-01-0010',%s,1)",
                        (f"published-{index}", index + 900, f"published-{index}-{split_index}", split_index,
                         amount / 2 if index == 1 else amount))
            parent_id = uuid.uuid4()
            await cur.execute("insert into cloud_off_process_cost(id,off_process_cost_id,org_id,project_id,project_name,"
                              "cost_code,amount,payee,pay_date,include_in_dynamic) values"
                              "('cost',%s,'local','project-1','Published project','01-01-0010','50','Recipient C','2026-08-31','yes')",
                              (parent_id,))
            await cur.execute("insert into cloud_off_process_payments(org_id,off_process_cost_id,amount,paid_at,idempotency_key) "
                              "values('local',%s,20,'2026-08-31','paid'),('local',%s,-5,'2026-08-31','refund')",
                              (parent_id, parent_id))
            await cur.execute("insert into business_flow_projection_outputs(output_revision) values(1)")
            await cur.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                              "values(1,'contract-output','recalculate_contract_rollups',0)")


def _read(dsn, **kwargs):
    from psycopg import Connection
    from psycopg.rows import dict_row

    from business_api.postgres_read_models import PostgresReadModelProvider

    queries = []
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        def fetchall(sql, params):
            queries.append(sql)
            assert "business_project_analysis_" in sql
            return conn.execute(sql, params).fetchall()

        result = PostgresReadModelProvider(dsn, query_runner=fetchall).analysis_projection(project_ids=("project-1",), max_limit=1000, **kwargs)
    assert len(queries) == (3 if kwargs["view_key"] in ("cost_code", "payment") else 2)
    return result


def test_project_publishes_subject_supplier_fee_and_payment_once_with_atomic_failure(postgres_dsn):
    _run_async(_publication(postgres_dsn))


async def _publication(dsn):
    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
            await cur.execute("select manifest from business_project_analysis_heads where project_id='project-1'")
            manifest = (await cur.fetchone())["manifest"]
    assert set(manifest["views"]) == {"cost_code", "fee_category", "supplier", "payment:month", "payment:week", "payment:half_month", "payment:quarter"}
    supplier = await asyncio.to_thread(_read, dsn, view_key="supplier", limit=1)
    first = supplier
    rows = []
    while True:
        rows.extend(supplier["rows"])
        if not supplier["has_more"]:
            break
        supplier = await asyncio.to_thread(_read, dsn, view_key="supplier", limit=1, cursor=supplier["next_cursor"])
    assert sum(row["values"]["split_amount"] for row in rows) == 120
    assert rows[0]["values"]["flow_count"] == 1  # Two subject splits, one flow.
    payment = await asyncio.to_thread(_read, dsn, view_key="payment")
    assert sum(row["values"]["payment_amount"] for row in payment["rows"]) == 85
    subject = await asyncio.to_thread(_read, dsn, view_key="cost_code", limit=1000)
    fee = await asyncio.to_thread(_read, dsn, view_key="fee_category", limit=1000)
    assert subject["projection_revision"] == fee["projection_revision"] == payment["projection_revision"] == supplier["projection_revision"]
    assert subject["rows"] and fee["rows"]
    assert subject["contract_links"]["projection_revision"] == subject["projection_revision"]
    assert payment["widget_payload"]["incurred_total_by_project"]["project-1"] == 120
    await asyncio.to_thread(_api_read, dsn, first)
    # A later failure after building/writing all views cannot move the head.
    with pytest.raises(RuntimeError, match="later job failure"):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
                raise RuntimeError("later job failure")
    assert (await asyncio.to_thread(_read, dsn, view_key="supplier", limit=1)) == first
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    with pytest.raises(InvalidReadModelCursor):
        await asyncio.to_thread(_read, dsn, view_key="supplier", cursor=first["next_cursor"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update business_project_analysis_rows set payload=jsonb_set(payload,'{values,split_amount}','999'::jsonb) "
                              "where view_key='supplier' and ordinal=0")
    with pytest.raises(ReadModelUnavailable, match="hash mismatch"):
        await asyncio.to_thread(_read, dsn, view_key="supplier")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
            await cur.execute("select count(distinct revision) as generations from business_project_analysis_rows")
            assert (await cur.fetchone())["generations"] == 2
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("delete from business_project_analysis_rows where view_key='supplier' and ordinal=0")
    with pytest.raises(ReadModelUnavailable, match="incomplete"):
        await asyncio.to_thread(_read, dsn, view_key="supplier")
    await repository._pool.close()


def _api_read(dsn, expected):
    from fastapi.testclient import TestClient

    from business_api import create_app
    from business_api.config import Settings
    from business_api.postgres_read_models import PostgresReadModelProvider
    from tests.test_analysis_projection_read_model import _Auth, _headers

    provider = PostgresReadModelProvider(dsn)
    try:
        with TestClient(create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
            supabase_url="http://kong:8000", supabase_anon_key="anon"), auth_backend=_Auth(),
            read_model_provider=provider)) as client:
            url = "/read-models/analysis/supplier"
            params = {"project_ids": "project-1", "limit": 1}
            assert client.get(url, params=params, headers={"X-CostFlow-Client-Version": "2.2.0"}).status_code == 401
            first = client.get(url, params=params, headers=_headers("user-1"))
            assert first.status_code == 200, first.text
            assert first.json()["payload"] == expected
            assert client.get(url, params=params, headers={**_headers("user-1"), "If-None-Match": first.headers["etag"]}).status_code == 304
            # Read authority is organization-wide for authenticated users; own
            # edit permissions remain enforced by mutation endpoints.
            second = client.get(url, params=params, headers=_headers("user-2"))
            assert second.json()["payload"] == first.json()["payload"]
            bad = client.get("/read-models/analysis/cost_code", params={**params, "cursor": expected["next_cursor"]}, headers=_headers("user-1"))
            assert bad.status_code == 400 and bad.json()["code"] == "invalid_cursor"
    finally:
        provider.close()


def test_concurrent_payment_change_aborts_publication_then_retry_converges(postgres_dsn, monkeypatch):
    _run_async(_concurrent_payment(postgres_dsn, monkeypatch))


async def _concurrent_payment(dsn, monkeypatch):
    import business_api.project_analysis_outputs as outputs

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async def publish():
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                return await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    await publish()
    old = await asyncio.to_thread(_read, dsn, view_key="payment")
    written, release = asyncio.Event(), asyncio.Event()
    original = outputs.publish_project_analysis
    async def paused(*args, **kwargs):
        result = await original(*args, **kwargs)
        written.set()
        await asyncio.wait_for(release.wait(), 10)
        return result
    monkeypatch.setattr(outputs, "publish_project_analysis", paused)
    running = asyncio.create_task(publish())
    try:
        await asyncio.wait_for(written.wait(), 10)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_off_process_payments set amount=25,revision=revision+1 where idempotency_key='paid'")
        release.set()
        with pytest.raises(ReadModelUnavailable, match="inputs changed"):
            await running
    finally:
        release.set()
        if not running.done():
            await running
        monkeypatch.setattr(outputs, "publish_project_analysis", original)
    assert await asyncio.to_thread(_read, dsn, view_key="payment") == old
    await publish()
    latest = await asyncio.to_thread(_read, dsn, view_key="payment")
    assert sum(row["values"]["payment_amount"] for row in latest["rows"]) == 90
    assert latest["projection_revision"] != old["projection_revision"]
    await repository._pool.close()
