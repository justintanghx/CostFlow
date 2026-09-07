"""Scoped facts reject stale inputs without waiting on unrelated projects."""

from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import _build_with_transaction_reader
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn


async def _coverage(cur, **kwargs):
    return await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True).project_input_coverage(
            project_ids=("project-1",), **kwargs))


def test_record_coverage_checks_other_project_leaves_and_missing_leaf_identity(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("update business_flow_projection_leaf_rows set recognized_project_id='foreign-project',"
                                      "output_revision=2 where row_id='published-1-1'")
                    assert (await _coverage(cur))["missing_counts"] == {"vendor.current_rows": 1}
                    await cur.execute("update business_vendor_resolution_rows set flow_output_revision=2 "
                                      "where source_key='ramp' and record_key='published-1'")
                    assert (await _coverage(cur))["complete"]
                    await cur.execute("savepoint foreign_leaf_batch")
                    await cur.execute("update business_flow_projection_leaf_rows set source_batch_id='stale' "
                                      "where row_id='published-1-1'")
                    assert (await _coverage(cur))["missing_counts"] == {"leaf.stale_rows": 1}
                    await cur.execute("rollback to savepoint foreign_leaf_batch")
                    await cur.execute("delete from business_flow_projection_leaf_rows "
                                      "where source_key='ramp' and record_key='published-1'")
                    missing_leaf = await _coverage(cur, source_records=(("ramp", "published-1"),))
                    assert missing_leaf["active_source_count"] == 1
                    assert missing_leaf["missing_counts"] == {
                        "source.fingerprint": 1, "leaf.stale_rows": 1, "vendor.current_rows": 1,
                        "leaf.missing_or_stale_rows": 1,
                    }, "A source's fingerprint cannot stand in for missing projected leaf identity"
                    missing_source = await _coverage(cur, source_records=(("ramp", "missing"),))
                    assert missing_source["missing_counts"] == {"leaf.extra_rows": 1}
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_scoped_input_proofs_and_unrelated_pending_project(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    assert (await _coverage(cur))["complete"]
                    await _queue_job(connection, "foreign-work", ["foreign-project"])
                    await cur.execute("update business_compute_jobs set job_type='rebuild_split_rows' where job_id='foreign-work'")
                    assert (await _coverage(cur))["complete"], "Foreign project work does not invalidate this project's inputs"
                    for mutation, missing in (
                        ("delete from business_source_fingerprint_rows where record_key='published-1'", "source.fingerprint"),
                        ("update business_flow_projection_leaf_rows set source_batch_id='stale' where record_key='published-1'", "leaf.stale_rows"),
                        ("update business_vendor_resolution_rows set effective_match_key=null where record_key='published-1'", "vendor.current_rows"),
                    ):
                        await cur.execute("savepoint incomplete_input")
                        await cur.execute(mutation)
                        coverage = await _coverage(cur)
                        assert not coverage["complete"] and coverage["missing_counts"][missing] == 1
                        await cur.execute("rollback to savepoint incomplete_input")
                    await cur.execute("insert into source_transactions(source_key,record_key) values('ramp','new-unresolved')")
                    coverage = await _coverage(cur)
                    assert not coverage["complete"] and coverage["missing_counts"]["source.unknown_project_pending"] == 1
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','foreign-project','Foreign property')")
                    await cur.execute("update source_transactions set desc_project='Foreign property' where record_key='new-unresolved'")
                    assert (await _coverage(cur))["complete"], "A proven foreign source may still be awaiting its own projection"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_dead_record_job_requires_that_record_to_be_repaired(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    for job_id, record, status, age in (
                        ("failed-first", "published-1", "dead", 3),
                        ("repaired-other", "published-2", "succeeded", 2),
                    ):
                        await _queue_job(connection, job_id, ["project-1"], status=status, age=age)
                        await cur.execute("update business_compute_jobs set job_type='rebuild_split_rows',request_scope="
                                          "jsonb_build_object('source_records',jsonb_build_array(jsonb_build_object("
                                          "'source_key','ramp','record_key',%s::text))) where job_id=%s", (record, job_id))
                    coverage = await _coverage(cur)
                    assert not coverage["complete"] and coverage["missing_counts"]["source.project_jobs_pending"] == 1
                    await _queue_job(connection, "repaired-first", ["project-1"], status="succeeded", age=1)
                    await cur.execute("update business_compute_jobs set job_type='rebuild_split_rows',request_scope="
                                      "jsonb_build_object('source_records',jsonb_build_array(jsonb_build_object("
                                      "'source_key','ramp','record_key','published-1'))) where job_id='repaired-first'")
                    assert (await _coverage(cur))["complete"]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_project_coverage_does_not_rescan_large_import_history_for_every_record(postgres_dsn):
    """A bulk import's JSON record list must not make project publication quadratic."""
    import uuid

    from business_api.authority_jobs import fingerprint_source_rows
    from business_api.vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("""insert into source_transactions(source_key,record_key,payee,amount)
                        select 'speed_lark','bulk-'||i,'Recipient A','1' from generate_series(1,2000) i""")
                    await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
                        record_id,row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision)
                        select 'local','speed_lark','bulk-'||i,10000+i,'bulk-leaf-'||i,0,i,true,'project-1',1,1
                        from generate_series(1,2000) i""")
                    await cur.execute("""insert into business_vendor_resolution_rows(org_id,source_key,record_key,
                        record_id,raw_payee,effective_match_key,recognition_schema_version,
                        recognized_vendor_id,recognized_vendor_name,output_revision,flow_output_revision)
                        select 'local','speed_lark','bulk-'||i,10000+i,'Recipient A','recipient a',%s,'A','Recipient A',1,1
                        from generate_series(1,2000) i""", (VENDOR_RECOGNITION_SCHEMA_VERSION,))
                    await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": "speed_lark"})
                    for index, job_type in enumerate(("fingerprint_source_rows", "rebuild_split_rows",
                                                     "rebuild_project_resolution", "rebuild_vendor_resolution")):
                        job_id = f"bulk-history-{index}"
                        await _queue_job(conn, job_id, ["project-1"], status="succeeded", age=20-index)
                        await cur.execute("""update business_compute_jobs set job_type=%s,request_scope=
                            jsonb_build_object('source_records',(select jsonb_agg(jsonb_build_object(
                              'source_key','speed_lark','record_key','bulk-'||i)) from generate_series(1,14000) i))
                            where job_id=%s""", (job_type, job_id))
                    await cur.execute("set local statement_timeout='8s'")
                    assert (await _coverage(cur))["complete"]
                    await _queue_job(conn, "bulk-latest-dead", ["foreign-project"], status="dead")
                    await cur.execute("""update business_compute_jobs set job_type='rebuild_project_resolution',
                        request_scope='{"source_records":[{"source_key":"speed_lark","record_key":"bulk-1"}]}'
                        where job_id='bulk-latest-dead'""")
                    assert (await _coverage(cur))["missing_counts"] == {"source.project_jobs_pending": 1}
                    await cur.execute("""update business_compute_jobs set request_scope='{"source_records":[]}'
                        where job_id='bulk-latest-dead'""")
                    assert (await _coverage(cur))["complete"], "Explicit empty records cannot fall back to project scope"
        finally:
            await repository._pool.close()

    _run_async(scenario())
