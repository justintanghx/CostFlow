"""Scoped facts reject stale inputs without waiting on unrelated projects."""

import pytest

from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import _build_with_transaction_reader
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("initial_jit", ["on", "off"])
@pytest.mark.parametrize("fail", [False, True])
def test_latency_reader_restores_jit_and_outer_transaction(postgres_dsn, initial_jit, fail):
    from psycopg.errors import DivisionByZero

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.transaction():
                    async with conn.cursor() as cur:
                        await cur.execute("select set_config('jit',%s,true)", (initial_jit,))
                        await cur.execute("select set_config('max_parallel_workers_per_gather','3',true)")
                        await cur.execute("create temporary table jit_survivor(value integer) on commit drop")
                        await cur.execute("insert into jit_survivor values(7)")

                        def build(fetch):
                            assert fetch("select current_setting('jit') as jit", ())[0]["jit"] == "off"
                            assert fetch("show max_parallel_workers_per_gather", ())[0]["max_parallel_workers_per_gather"] == "0"
                            if fail:
                                fetch("select 1/0", ())
                            return fetch("select value from jit_survivor", ())

                        if fail:
                            with pytest.raises(DivisionByZero):
                                await _build_with_transaction_reader(cur, build, disable_jit=True)
                        else:
                            assert await _build_with_transaction_reader(cur, build, disable_jit=True) == [{"value": 7}]
                        await cur.execute("select current_setting('jit') as jit,value from jit_survivor")
                        assert await cur.fetchone() == {"jit": initial_jit, "value": 7}
                        await cur.execute("show max_parallel_workers_per_gather")
                        assert (await cur.fetchone())["max_parallel_workers_per_gather"] == "3"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_latency_reader_cancellation_drains_then_restores_setting(postgres_dsn):
    import asyncio
    from threading import Event

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        release = Event()
        try:
            async with repository._pool.connection() as conn:
                async with conn.transaction():
                    async with conn.cursor() as cur:
                        await cur.execute("select set_config('jit','on',true)")
                        started = asyncio.Event()
                        loop = asyncio.get_running_loop()

                        def build(fetch):
                            assert fetch("select current_setting('jit') as jit", ())[0]["jit"] == "off"
                            loop.call_soon_threadsafe(started.set)
                            assert release.wait(5)
                            fetch("select 1", ())

                        task = asyncio.create_task(_build_with_transaction_reader(cur, build, disable_jit=True))
                        try:
                            await asyncio.wait_for(started.wait(), 5)
                            task.cancel()
                            await asyncio.sleep(0)
                            task.cancel()
                            await asyncio.sleep(0)
                            assert not task.done()
                        finally:
                            release.set()
                        with pytest.raises(asyncio.CancelledError):
                            await asyncio.wait_for(task, 5)
                        await cur.execute("select current_setting('jit') as jit")
                        assert (await cur.fetchone())["jit"] == "on"
        finally:
            release.set()
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["076"], indirect=True)
def test_source_job_lookup_migration_preserves_existing_jobs_and_rolls_back(postgres_dsn):
    import os
    from pathlib import Path

    from psycopg import Connection, conninfo

    async def seed_job():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await _queue_job(conn, "before-index", ["project-1"], status="dead")
                await conn.execute("""update business_compute_jobs set job_type='rebuild_split_rows',
                    request_scope='{"source_records":[{"source_key":"ramp","record_key":"one"}]}'
                    where job_id='before-index'""")
        finally:
            await repository._pool.close()
    _run_async(seed_job())
    options = conninfo.conninfo_to_dict(postgres_dsn)["options"]
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=options)
    with Connection.connect(admin_dsn, autocommit=True) as admin:
        schema = admin.execute("select current_schema()").fetchone()[0]
        migration = Path("business_api/sql/077_source_job_record_lookup.sql").read_text(encoding="utf-8").replace(
            "public.", f'"{schema}".')
        original = admin.execute("select job_id,request_scope,status,xmin::text from business_compute_jobs").fetchall()
        with admin.transaction(force_rollback=True):
            admin.execute(migration)
            assert admin.execute("select to_regclass('business_compute_jobs_source_records_gin') is not null").fetchone()[0]
            assert admin.execute("select to_regclass('business_compute_jobs_legacy_source_scope_idx') is not null").fetchone()[0]
        assert admin.execute("select to_regclass('business_compute_jobs_source_records_gin')").fetchone()[0] is None
        assert admin.execute("select to_regclass('business_compute_jobs_legacy_source_scope_idx')").fetchone()[0] is None
        assert admin.execute("select to_regprocedure('business_source_job_record_tokens(jsonb)')").fetchone()[0] is None
        with admin.transaction():
            admin.execute(migration)
            admin.execute(migration)  # Reapplying the additive access index is safe.
        assert admin.execute("select job_id,request_scope,status,xmin::text from business_compute_jobs").fetchall() == original
        assert admin.execute("select job_id from business_compute_jobs where "
            "business_source_job_record_tokens(request_scope) && array['[\"ramp\", \"one\"]']").fetchall() == [("before-index",)]


def test_source_job_lookup_keeps_pair_identity_and_ignores_malformed_refs(postgres_dsn):
    import json

    from psycopg.types.json import Jsonb

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    pairs = (("a", "b:c"), ("a:b", "c"), ('quote"', "换行\nUnicode"))
                    refs = [{"source_key": source, "record_key": record} for source, record in pairs]
                    refs += [refs[0], {"source_key": 1, "record_key": "c"},
                             {"source_key": "a", "record_key": None}, {"record_key": "c"}, "text"]
                    await cur.execute("select business_source_job_record_tokens(%s) as tokens",
                                      (Jsonb({"source_records": refs}),))
                    tokens = (await cur.fetchone())["tokens"]
                    assert {tuple(json.loads(token)) for token in tokens} == set(pairs)
                    assert len(tokens) == len(pairs)
                    for malformed in ({}, {"source_records": []}, {"source_records": None},
                                      {"source_records": {}}, {"source_records": "text"}):
                        await cur.execute("select business_source_job_record_tokens(%s) as tokens", (Jsonb(malformed),))
                        assert (await cur.fetchone())["tokens"] == []
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("explicit", [False, True])
def test_input_coverage_remains_bounded_before_import_statistics(postgres_dsn, explicit):
    """Fresh imports must not repeatedly scan the full source or leaf set."""
    import os

    from psycopg import Connection, conninfo
    from psycopg.rows import dict_row

    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
                                     options=conninfo.conninfo_to_dict(postgres_dsn)["options"])
    tables = ("source_transactions", "business_flow_projection_leaf_rows",
              "business_source_fingerprint_rows", "business_vendor_resolution_rows")
    prior_options = {}
    try:
        with Connection.connect(admin_dsn) as admin:
            for table in tables:
                options = admin.execute("select reloptions from pg_class where oid=%s::regclass", (table,)).fetchone()[0] or []
                prior_options[table] = next((option.split("=", 1)[1] for option in options
                                            if option.startswith("autovacuum_enabled=")), None)
                assert prior_options[table] in {None, "true", "false"}
                admin.execute(f"alter table {table} set (autovacuum_enabled=false)")
            admin.execute("insert into source_transactions(source_key,record_key) "
                          "select 'speed_lark','cold-'||n from generate_series(1,30000) n")
            admin.execute("insert into business_flow_projection_leaf_rows"
                          "(org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,"
                          "recognized_project_id,output_revision) "
                          "select 'local','speed_lark','cold-'||((n-1)%30000+1),(n-1)%30000+1,"
                          "'cold-leaf-'||n,0,n,true,'project-1',1 from generate_series(1,40000) n")
            admin.execute("insert into business_source_fingerprint_rows(source_key,record_key,row_fingerprint,output_revision) "
                          "select 'speed_lark','cold-'||n,'stale',1 from generate_series(1,30000) n")
            admin.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,"
                          "flow_output_revision,output_revision) "
                          "select 'local','speed_lark','cold-'||n,n,1,1 from generate_series(1,30000) n")
            estimates = admin.execute("select reltuples from pg_class where oid=any(%s::regclass[])",
                                     (list(tables),)).fetchall()
            assert len(estimates) == len(tables) and all(row[0] < 0 for row in estimates)
        with Connection.connect(postgres_dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cur:
                cur.execute("set local statement_timeout='5s'")

                def fetchall(query, params):
                    cur.execute(query, params)
                    return cur.fetchall()

                provider = PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                kwargs = {"source_records": tuple(("speed_lark", f"cold-{n}") for n in range(1, 30001))} if explicit else {}
                coverage = provider.project_input_coverage(project_ids=("project-1",), **kwargs)
                assert coverage["active_source_count"] == 30000
                assert coverage["missing_counts"] == {"source.fingerprint": 30000, "vendor.current_rows": 30000}
    finally:
        with Connection.connect(admin_dsn) as admin:
            for table, previous in prior_options.items():
                if previous is None:
                    admin.execute(f"alter table {table} reset (autovacuum_enabled)")
                else:
                    admin.execute(f"alter table {table} set (autovacuum_enabled={previous})")


async def _coverage(cur, **kwargs):
    return await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True).project_input_coverage(
            project_ids=("project-1",), **kwargs))


@pytest.mark.parametrize("postgres_dsn", ["085"], indirect=True)
def test_version_bound_fingerprints_skip_bodies_but_revalidate_changed_inputs(postgres_dsn):
    from business_api.authority_jobs import fingerprint_source_rows

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    captured = []

                    def read(fetchall):
                        def measured(query, params):
                            rows = fetchall(query, params)
                            if "/* project_input_coverage */" in query:
                                captured.extend(rows)
                            return rows
                        return PostgresReadModelProvider("", query_runner=measured,
                            query_runner_trust_jsonb=True).project_input_coverage(project_ids=("project-1",),
                                source_records=(("ramp", "published-1"),))

                    async def coverage():
                        captured.clear()
                        return await _build_with_transaction_reader(cur, read)

                    assert (await coverage())["complete"]
                    await cur.execute("select source.fingerprint_input_version::text as version, proof.input_binding, "
                        "proof.row_fingerprint from source_transactions source join business_source_fingerprint_rows proof "
                        "using(org_id,source_key,record_key) where source.source_key='ramp' and source.record_key='published-1'")
                    binding = await cur.fetchone()
                    assert captured[0]["fingerprint_input_verified"] is True, binding
                    assert set(captured[0]["source_row"]) == {
                        "source_key", "record_key", "is_deleted", "source_batch_id"}
                    await cur.execute("select fingerprint_input_version from source_transactions "
                        "where source_key='ramp' and record_key='published-1'")
                    version = (await cur.fetchone())["fingerprint_input_version"]
                    # Repeated source writes share one transaction, but must not
                    # reuse its already-verified input version, even if requested.
                    await cur.execute("savepoint bound_input")
                    for amount in ("123", "456"):
                        await cur.execute("update source_transactions set amount=%s,fingerprint_input_version=%s "
                            "where source_key='ramp' and record_key='published-1'", (amount, version))
                        assert (await coverage())["missing_counts"] == {"source.fingerprint": 1}
                        assert captured[0]["fingerprint_input_verified"] is False
                        assert "raw_json" in captured[0]["source_row"]
                    await cur.execute("rollback to savepoint bound_input")
                    assert (await coverage())["complete"]
                    assert captured[0]["fingerprint_input_verified"] is True
                    for mutation, expected in (
                        ("input_binding=null", {}),
                        ("input_binding='damaged'", {}),
                        ("row_fingerprint='damaged'", {"source.fingerprint": 1}),
                    ):
                        await cur.execute("savepoint proof_binding")
                        await cur.execute("update business_source_fingerprint_rows set " + mutation +
                            " where source_key='ramp' and record_key='published-1'")
                        assert (await coverage())["missing_counts"] == expected
                        assert captured[0]["fingerprint_input_verified"] is not True
                        assert "raw_json" in captured[0]["source_row"]
                        await cur.execute("rollback to savepoint proof_binding")
                    # Recompute only the affected record and regain the compact
                    # verification path without changing unrelated proof rows.
                    await cur.execute("update source_transactions set amount='123' "
                        "where source_key='ramp' and record_key='published-1'")
                    await fingerprint_source_rows(cur, {"job_id": "bound-scope", "source_key": "ramp",
                        "request_scope": {"source_records": [{"source_key": "ramp", "record_key": "published-1"}]}})
                    assert (await coverage())["complete"]
                    assert captured[0]["fingerprint_input_verified"] is True
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["084"], indirect=True)
def test_input_version_migration_preserves_old_sources_proofs_and_rollback(postgres_dsn):
    import os
    from pathlib import Path

    from psycopg import Connection, conninfo

    async def seed():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
        finally:
            await repository._pool.close()
    _run_async(seed())
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
        options=conninfo.conninfo_to_dict(postgres_dsn)["options"])
    with Connection.connect(admin_dsn, autocommit=True) as admin:
        schema = admin.execute("select current_schema()").fetchone()[0]
        migration = Path("business_api/sql/085_source_fingerprint_input_versions.sql").read_text(
            encoding="utf-8").replace("public.", f'"{schema}".')
        sources = admin.execute("select to_jsonb(source) from source_transactions source "
            "order by source_key,record_key").fetchall()
        proofs = admin.execute("select to_jsonb(proof) from business_source_fingerprint_rows proof "
            "order by org_id,source_key,record_key").fetchall()
        with admin.transaction(force_rollback=True):
            admin.execute(migration)
            assert admin.execute("select count(*) from source_transactions "
                "where fingerprint_input_version is not null").fetchone()[0] == len(sources)
        assert admin.execute("select count(*) from pg_attribute where attrelid='source_transactions'::regclass "
            "and attname='fingerprint_input_version' and not attisdropped").fetchone()[0] == 0
        with admin.transaction():
            admin.execute(migration)
            versions = admin.execute("select fingerprint_input_version from source_transactions "
                "order by source_key,record_key").fetchall()
            admin.execute(migration)
            assert admin.execute("select fingerprint_input_version from source_transactions "
                "order by source_key,record_key").fetchall() == versions
        assert admin.execute("select to_jsonb(source)-'fingerprint_input_version' from source_transactions source "
            "order by source_key,record_key").fetchall() == sources
        assert admin.execute("select to_jsonb(proof)-'input_binding' from business_source_fingerprint_rows proof "
            "order by org_id,source_key,record_key").fetchall() == proofs
        assert admin.execute("select count(*) from business_source_fingerprint_rows "
            "where input_binding is not null").fetchone()[0] == 0
    provider = PostgresReadModelProvider(postgres_dsn)
    try:
        assert provider.project_input_coverage(project_ids=("project-1",))["complete"]
    finally:
        provider.close()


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
                    await _queue_job(connection, "legacy-pending", ["project-1"], status="dead",
                                     job_type="fingerprint_source_rows")
                    await cur.execute("update business_compute_jobs set source_key='' where job_id='legacy-pending'")
                    coverage = await _coverage(cur)
                    assert not coverage["complete"]
                    assert coverage["missing_counts"]["source.project_jobs_pending"] == 2
                    await cur.execute("update business_compute_jobs set request_scope="
                                      "'{\"source_records\":[]}'::jsonb where job_id='legacy-pending'")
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


def test_record_coverage_preserves_source_values_and_full_proof_identity(postgres_dsn):
    from tests.test_project_analysis_outputs_postgres import _seal_source_inputs

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("""update source_transactions set amount='-32.78',source_row=0,
                        raw_json='{"zero":0,"disabled":false,"empty":null,"text":""}'::jsonb,
                        revision=revision+1 where source_key='ramp' and record_key='published-1'""")
                    await _seal_source_inputs(cur)
                    scope = {"source_records": (("ramp", "published-1"),)}
                    assert (await _coverage(cur, **scope))["complete"]
                    for mutation, expected in (
                        ("update business_source_fingerprint_rows set org_id='foreign' "
                         "where source_key='ramp' and record_key='published-1'", "source.fingerprint"),
                        ("update business_source_fingerprint_rows set source_key='speed_lark' "
                         "where source_key='ramp' and record_key='published-1'", "source.fingerprint"),
                        ("update business_vendor_resolution_rows set org_id='foreign' "
                         "where source_key='ramp' and record_key='published-1'", "vendor.current_rows"),
                        ("update business_vendor_resolution_rows set source_key='speed_lark' "
                         "where source_key='ramp' and record_key='published-1'", "vendor.current_rows"),
                        ("update source_transactions set is_deleted=1,revision=revision+1 "
                         "where source_key='ramp' and record_key='published-1'", "leaf.extra_rows"),
                    ):
                        await cur.execute("savepoint proof_identity")
                        await cur.execute(mutation)
                        coverage = await _coverage(cur, **scope)
                        assert coverage["active_source_count"] == 1
                        assert coverage["missing_counts"] == {expected: 1}
                        await cur.execute("rollback to savepoint proof_identity")
                    assert (await _coverage(cur, **scope))["complete"]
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


def test_project_coverage_does_not_rescan_large_import_history_for_every_record(postgres_dsn, record_testsuite_property):
    """A bulk import's JSON record list must not make project publication quadratic."""
    import json
    import uuid

    from business_api.authority_jobs import fingerprint_source_rows
    from business_api.vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

    class PlanCursor:
        def __init__(self, cursor):
            self.cursor = cursor
        def __getattr__(self, key):
            return getattr(self.cursor, key)
        async def execute(self, query, params=None):
            if "scoped_job_ids as materialized" in query:
                await self.cursor.execute("explain (analyze, buffers, format json) " + query, params)
                plan = (await self.cursor.fetchone())["QUERY PLAN"][0]["Plan"]
                def summarize(node):
                    return {**{key: node[key] for key in (
                        "Node Type", "Relation Name", "Index Name", "Plan Rows", "Total Cost", "Subplan Name",
                        "Actual Rows", "Actual Loops", "Actual Total Time"
                    ) if key in node}, "Plans": [summarize(child) for child in node.get("Plans", [])]}
                record_testsuite_property("coverage_job_plan", json.dumps(summarize(plan)))
                nodes = [plan]
                for node in nodes:
                    nodes.extend(node.get("Plans", []))
                job_states = [node for node in nodes if node.get("Subplan Name") == "CTE jobs"]
                assert len(job_states) == 1 and job_states[0]["Actual Rows"] == 4
                expanded = [node for node in nodes if node.get("Subplan Name") == "CTE expanded"]
                assert len(expanded) == 1 and expanded[0]["Actual Rows"] == 56000
            return await self.cursor.execute(query, params)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("""insert into source_transactions(source_key,record_key,payee,amount)
                        select 'speed_lark','bulk-'||i,'Recipient A','1' from generate_series(1,4000) i""")
                    await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
                        record_id,row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision)
                        select 'local','speed_lark','bulk-'||i,10000+i,'bulk-leaf-'||i,0,i,true,'project-1',1,1
                        from generate_series(1,4000) i""")
                    await cur.execute("""insert into business_vendor_resolution_rows(org_id,source_key,record_key,
                        record_id,raw_payee,effective_match_key,recognition_schema_version,
                        recognized_vendor_id,recognized_vendor_name,output_revision,flow_output_revision)
                        select 'local','speed_lark','bulk-'||i,10000+i,'Recipient A','recipient a',%s,'A','Recipient A',1,1
                        from generate_series(1,4000) i""", (VENDOR_RECOGNITION_SCHEMA_VERSION,))
                    await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": "speed_lark"})
                    for index, job_type in enumerate(("fingerprint_source_rows", "rebuild_split_rows",
                                                     "rebuild_project_resolution", "rebuild_vendor_resolution")):
                        job_id = f"bulk-history-{index}"
                        await _queue_job(conn, job_id, ["project-1"], status="succeeded", age=20-index)
                        await cur.execute("""update business_compute_jobs set job_type=%s,request_scope=
                            jsonb_build_object('source_records',(select jsonb_agg(jsonb_build_object(
                              'source_key','speed_lark','record_key','bulk-'||i)) from generate_series(1,14000) i))
                            where job_id=%s""", (job_type, job_id))
                    for index in range(2):
                        job_id = f"unrelated-bulk-history-{index}"
                        await _queue_job(conn, job_id, ["project-1"], status="dead", age=1)
                        await cur.execute("""update business_compute_jobs set job_type='rebuild_split_rows',request_scope=
                            jsonb_build_object('source_records',(select jsonb_agg(jsonb_build_object(
                              'source_key','speed_lark','record_key','unrelated-'||i)) from generate_series(1,14000) i))
                            where job_id=%s""", (job_id,))
                    await cur.execute("set local statement_timeout='8s'")
                    await cur.execute("select pg_relation_size('business_compute_jobs_source_records_gin') as index_bytes,"
                        "pg_relation_size('business_compute_jobs_legacy_source_scope_idx') as legacy_index_bytes,"
                        "sum(octet_length(request_scope::text)) as scope_json_bytes from business_compute_jobs")
                    record_testsuite_property("coverage_job_index_storage", json.dumps(await cur.fetchone()))
                    assert (await _coverage(PlanCursor(cur)))["complete"]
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
