"""Real PostgreSQL worker publication and metadata-only runtime reads."""
import gzip
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.read_models import ReadModelUnavailable
from business_api.runtime_query_transfers import read_runtime_query, runtime_query
from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("trusted", [False, True])
def test_sql_scalar_conversion_preserves_values_and_structured_types(trusted):
    from collections import UserDict
    from datetime import date, datetime
    from decimal import Decimal
    from uuid import UUID

    from business_api.postgres_read_models import _row_dict

    raw = {"text": "  原始备注  ", "broken_json": " [not JSON ", "empty": None,
           "integer": 7, "flag": False, "number": 1.25, "money": Decimal("12.50"),
           "date": date(2026, 9, 13), "timestamp": datetime(2026, 9, 13, 12, 30),
           "uuid": UUID(int=1), "json_text": '["原文",1,null]',
           "tuple": (Decimal("2.5"), date(2026, 9, 12)), "mapping": UserDict({"amount": Decimal("3.5")})}
    converted = _row_dict(raw, trust_jsonb=trusted)
    assert converted == {"text": "  原始备注  ", "broken_json": " [not JSON ", "empty": None,
        "integer": 7, "flag": False, "number": 1.25, "money": 12.5, "date": "2026-09-13",
        "timestamp": "2026-09-13T12:30:00", "uuid": "00000000-0000-0000-0000-000000000001",
        "json_text": raw["json_text"] if trusted else ["原文", 1, None],
        "tuple": [2.5, "2026-09-12"], "mapping": {"amount": 3.5}}
    assert raw["money"] == Decimal("12.50") and raw["json_text"] == '["原文",1,null]'


@pytest.mark.parametrize("trusted", [False, True])
def test_transaction_reader_preserves_published_jsonb_text_and_hash(trusted):
    from datetime import date
    from decimal import Decimal

    document = {"flows": [{"contract_ids_json": "[]", "remark": "[1,2]"}]}
    provider = PostgresReadModelProvider("", query_runner=lambda _sql, _params: [{
        "payload": document, "amount": Decimal("10.5"), "date": date(2026, 9, 7),
    }], query_runner_trust_jsonb=trusted)
    row = provider._fetchall("select payload,amount,date", ())[0]
    assert row["amount"] == 10.5 and row["date"] == "2026-09-07"
    if trusted:
        assert row["payload"] == document
        assert canonical_snapshot_content_hash(row["payload"]) == canonical_snapshot_content_hash(document)
    else:
        assert row["payload"]["flows"][0] == {"contract_ids_json": [], "remark": [1, 2]}


def test_real_postgres_reader_preserves_json_shaped_source_text(postgres_dsn):
    provider = PostgresReadModelProvider(postgres_dsn)
    raw_text = '  ["原文", 1, null]  '
    document = {"remark": raw_text, "nested": [raw_text]}
    query = "select %s::text as remark, %s::jsonb as payload, %s::jsonb as scalar_json, %s::jsonb as array_json"
    params = (raw_text, json.dumps(document), json.dumps(raw_text), json.dumps([raw_text]))
    try:
        expected = [{"remark": raw_text, "payload": document, "scalar_json": raw_text, "array_json": [raw_text]}]
        assert provider._fetchall(query, params) == expected
        assert list(provider._iter_rows(query, params)) == expected
    finally:
        provider.close()


def test_runtime_query_shares_business_views_but_isolates_personal_permissions():
    alice = UserContext(user_id="alice", role="editor", project_ids=["p1"])
    bob = UserContext(user_id="bob", role="viewer", project_ids=[])
    common = dict(scope_key="__org__", event_scope_keys=("__org__", "p1"))
    assert runtime_query(view_key="flow", user=alice, **common) == runtime_query(view_key="flow", user=bob, **common)
    assert runtime_query(view_key="permissions", user=alice, **common)[0] != runtime_query(view_key="permissions", user=bob, **common)[0]
    with pytest.raises(ValueError, match="unsupported runtime view"):
        runtime_query(view_key="unknown", user=alice, **common)
    with pytest.raises(ValueError, match="do not accept a page cursor"):
        runtime_query(view_key="cost_summary", cursor="stale", user=alice, **common)


@pytest.mark.parametrize("view", ["cost_code_dict", "project_info", "supplier", "cost_code", "cost_summary"])
def test_manifest_queues_once_then_reads_persisted_metadata_across_provider_restart(postgres_dsn, view):
    from psycopg import Connection
    from psycopg.rows import dict_row

    user = UserContext(user_id="reader", role="editor", project_ids=["project-1"])
    key, query = runtime_query(view_key=view, scope_key="__org__", user=user,
                              event_scope_keys=("__org__", "project-1"))
    async def seed():
        from business_api.project_analysis_outputs import rebuild_project_analysis
        from business_api.vendor_supplier_jobs import rebuild_vendor_resolution
        from tests.test_project_analysis_outputs_postgres import _seed
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_vendor_resolution(cur, {"job_id": "runtime-vendors", "project_ids": []})
                    await rebuild_project_analysis(cur, {"job_id": "runtime-inputs", "project_ids": ["project-1"]})
        finally:
            await repository._pool.close()
    _run_async(seed())
    provider = PostgresReadModelProvider(postgres_dsn)
    try:
        def request():
            with pytest.raises(ReadModelUnavailable, match="publication pending"):
                provider.runtime_query_snapshot(query_key=key, query=query)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: request(), range(4)))
        with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
            jobs = conn.execute("select job_id from business_compute_jobs where job_type='publish_runtime_transfer'").fetchall()
            assert len(jobs) == 1
        async def publish():
            repository = PostgresBusinessRepository(postgres_dsn)
            try:
                async with repository._pool.connection() as conn:
                    return await run_compute_projection_jobs(conn, target_job_id=jobs[0]["job_id"],
                                                             worker_id="runtime-transfer-test", max_jobs=1)
            finally:
                await repository._pool.close()
        result = _run_async(publish())
        assert len(result.items) == 1 and result.items[0].status == "succeeded", result
        first = provider.runtime_query_snapshot(query_key=key, query=query)
    finally:
        provider.close()
    # A new process/provider performs only generation and small-manifest SELECTs.
    queries = []
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        def read(sql, params):
            queries.append(sql)
            return conn.execute(sql, params).fetchall()
        second, _generation = read_runtime_query(read, query_key=key, query=query)
        assert second == first
        assert len(queries) == 2 and "payload_gzip" not in " ".join(queries)
        encoded, _generation = read_runtime_query(read, query_key=key, query=query, encoded=True, expected_hash=first[1])
        payload = json.loads(gzip.decompress(encoded[0]["_published_payload_gzip"]))
        assert canonical_snapshot_content_hash(payload) == first[1]
        # Transfer jobs must not advance FLOW paging or emit business invalidations.
        assert conn.execute("select count(*) as n from business_change_events where field_key='publish_runtime_transfer'").fetchone()["n"] == 0
        # A real edit invalidation rejects old bytes and requires a new publication.
        conn.execute("insert into business_change_events(event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,"
                     "operation,entity_type,entity_id,field_key,revision_scope,revision,actor_id,actor_display_name,"
                     "authoritative_result,content_hash,is_deleted) values"
                     "('runtime-edit','local','__org__','edit','edit','edit','update','project_master','project-1','project_name',"
                     "'row',1,'editor','editor','{}',%s,false)", ("a" * 64,))
        stale, _generation = read_runtime_query(read, query_key=key, query=query)
        assert stale is None


    if view == "cost_summary":
        async def fail_after_edit():
            from business_api.impact import ImpactGraph
            from business_api.models import MutationDryRunRequest
            repo = PostgresBusinessRepository(postgres_dsn)
            try:
                body = MutationDryRunRequest(operation="upsert", entity_type="cost_code_override",
                    entity_id="project-1:01-00-0000:unincurred", client_mutation_id="terminal-input",
                    payload={"project_id": "project-1", "cost_code": "01-00-0000", "cost_code_level": 1,
                             "field_key": "unincurred", "new_value": "600"})
                result = await repo.commit_mutation(body, user=UserContext(user_id="editor", role="super_admin"),
                    impact=ImpactGraph().resolve("upsert", "cost_code_override"), operation_id="terminal-input", diagnostics_id="test")
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("update business_compute_jobs set status='dead',finished_at=now() where job_id=any(%s::text[])",
                                          ([job.job_id for job in result.queued_jobs],))
            finally:
                await repo._pool.close()
        _run_async(fail_after_edit())
        guarded = PostgresReadModelProvider(postgres_dsn)
        try:
            with pytest.raises(ReadModelUnavailable, match="awaiting publication"):
                guarded.runtime_query_snapshot(query_key=key, query=query)
        finally:
            guarded.close()


def test_transfer_generation_rejects_late_commit_before_and_after_delivery(postgres_dsn):
    from psycopg import Connection
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    from business_api.event_delivery import publish_event_batch
    from business_api.runtime_query_transfers import GENERATION_SQL

    user = UserContext(user_id="reader", role="editor")
    key, query = runtime_query(view_key="cost_code_dict", scope_key="__org__", user=user, event_scope_keys=("__org__",))
    sql = ("insert into business_change_events(event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,"
           "operation,entity_type,entity_id,field_key,revision_scope,revision,actor_id,actor_display_name,"
           "authoritative_result,content_hash,is_deleted) values"
           "(%s,'local','__org__','edit','edit','edit','update','project_master','project-1','project_name',"
           "'row',1,'editor','editor','{}',%s,false) returning event_sequence")
    async def deliver():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            await publish_event_batch(repo._pool)
        finally:
            await repo._pool.close()
    with Connection.connect(postgres_dsn, row_factory=dict_row) as late, Connection.connect(postgres_dsn, row_factory=dict_row) as early:
        low = late.execute(sql, ("late", "a" * 64)).fetchone()["event_sequence"]
        high = early.execute(sql, ("early", "b" * 64)).fetchone()["event_sequence"]
        assert low < high
        early.commit()
        _run_async(deliver())
        generation = early.execute(GENERATION_SQL, ("local", ["__org__"])).fetchone()["generation"]
        manifest = {"projection_revision": "test", "generated_at": "test", "state": "ready"}
        early.execute("insert into business_runtime_query_transfers(org_id,query_key,generation,job_id,manifest,content_hash,payload_gzip,byte_count) "
                      "values('local',%s,%s,'test',%s,%s,%s,2)", (key, generation, Jsonb(manifest), "c" * 64, b"{}"))
        early.commit()
        def reader(sql, params):
            return early.execute(sql, params).fetchall()
        assert read_runtime_query(reader, query_key=key, query=query)[0] is not None
        late.commit()
        assert early.execute("select max(event_sequence) as n from business_change_events").fetchone()["n"] == high
        assert read_runtime_query(reader, query_key=key, query=query)[0] is None  # pending delivery is not a cache hit
        early.commit()
        _run_async(deliver())
        current = early.execute(GENERATION_SQL, ("local", ["__org__"])).fetchone()
        assert current["generation"] > generation and current["pending"] == 0
        assert read_runtime_query(reader, query_key=key, query=query)[0] is None
