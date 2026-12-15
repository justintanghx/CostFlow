"""Cold requests share committed facts; clients alone materialize project views."""

import asyncio
import gzip
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import (
    _seed,
    _show_fixture_projects_in_cost_summary,
)

postgres_dsn = _postgres_dsn


def test_bundled_upgrade_preserves_manual_code_and_supersedes_only_automatic_repair(postgres_dsn):
    from business_api.cost_code_projection_jobs import ensure_bundled_cost_codes

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("""insert into cloud_cost_code_dict(org_id,code,description,source)
                    values ('local','07-10-0020','Custom materials','manual')""")
                await conn.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
                    entity_key,operation,entity_type,base_revision,revision)
                    values ('prior','prior','test','system:projection-bootstrap','test','bootstrap','compute_projection',0,1)""")
                await conn.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,
                    job_type,status,request_scope) values
                    ('old','prior','prior','test','recalculate_project_rollups','failed',
                        '{"bootstrap":true,"scope_kind":"projects","scope_version":2}'),
                    ('other','prior','prior','test','recalculate_project_rollups','queued','{}')""")
            result = await ensure_bundled_cost_codes(repo)
            assert await ensure_bundled_cost_codes(repo) is None
            async with repo._pool.connection() as conn:
                codes = await (await conn.execute("select code,description from cloud_cost_code_dict")).fetchall()
                assert {r["code"]: r["description"] for r in codes}.items() >= {
                    "07-10-0020": "Custom materials", "07-46-0030": "Siding Subcontractor"}.items()
                jobs = await (await conn.execute("select * from business_compute_jobs where operation_id='prior' "
                                                 "order by job_id")).fetchall()
                assert [j["status"] for j in jobs] == ["cancelled", "queued"]
                assert jobs[0]["request_scope"]["superseded_by_job_id"] == result["queued_jobs"][-1]["job_id"]
        finally:
            await repo._pool.close()
    _run_async(scenario())


def test_policy_check_inherits_contract_and_scalar_publications_only_after_full_run(postgres_dsn):
    from business_api.compute_projection_jobs import (
        _STALE_PROJECT_POLICY_SQL,
        PROJECT_IDENTITY_POLICY,
    )

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repo)
            async with repo._pool.connection() as conn, conn.cursor() as cur:
                async def stale(policy=PROJECT_IDENTITY_POLICY):
                    await cur.execute("select " + _STALE_PROJECT_POLICY_SQL + " as stale", (policy,))
                    return (await cur.fetchone())["stale"]

                await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
                    entity_key,operation,entity_type,base_revision,revision)
                    values ('run','run','test','test','test','import','cost_code',0,1)""")
                await cur.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,
                    job_type,status,output_revision,output_detail) values
                    ('full','run','run','test','rebuild_project_resolution','succeeded',1,
                      jsonb_build_object('project_identity_policy',%s::text)),
                    ('correct','run','run','test','recalculate_contract_rollups','succeeded',9,
                      '{"source_contract_attribution":{"flow_successor_revision":2}}')""", (PROJECT_IDENTITY_POLICY,))
                await cur.execute("""insert into business_flow_projection_outputs
                    (output_revision,source_key,leaf_rows,detail_rows) values (2,'',2,1),(3,'ramp',1,1)""")
                await cur.execute("""update business_flow_projection_leaf_rows set output_revision=2
                                     where record_key='published-1'""")
                assert await stale()  # Missing contract publication.
                await cur.execute("""insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count)
                                     values (9,'correct','recalculate_contract_rollups',1)""")
                assert not await stale()
                await cur.execute("""update business_flow_projection_leaf_rows set output_revision=3,is_user_modified=true
                                     where record_key='published-2'""")
                assert not await stale()
                assert await stale("another-policy")
                await cur.execute("""update business_compute_jobs set request_scope='{"source_records":[]}'
                                     where job_id='full'""")
                assert await stale()
        finally:
            await repo._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("published", [False, True])
def test_replacing_split_retires_exact_contract_links_before_last_fingerprint_disappears(postgres_dsn, published):
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
        read_financial_leaf_baseline,
    )

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repo)
            scope = dict(org_id="local", source_key="ramp", source_records=(("ramp", "published-1"),))
            async with repo._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("""insert into business_contract_attribution_rows
                    (org_id,row_id,project_id,contract_ids_json,output_revision)
                    select org_id,row_id,recognized_project_id,'["fixture"]',1 from business_flow_projection_leaf_rows""")
                await publish_financial_leaf_baseline(cur, **scope, before=FinancialLeafBaseline({}, 0))
                if published:
                    await publish_resolved_financial_leaf_outputs(cur, **scope)
                before = await read_financial_leaf_baseline(cur, **scope)
                await cur.execute("""update business_flow_projection_leaf_rows set is_leaf=false
                                     where row_id='published-1-1'""")
                await publish_financial_leaf_baseline(cur, **scope, before=before)
                await publish_resolved_financial_leaf_outputs(cur, **scope)
                await cur.execute("select row_id from business_contract_attribution_rows order by row_id")
                assert [r["row_id"] for r in await cur.fetchall()] == ["published-1-0", "published-2-0"]
        finally:
            await repo._pool.close()

    _run_async(scenario())


def test_bootstrap_recheck_accepts_published_facts_and_repairs_missing_bundle(postgres_dsn):
    """The shipping worker rechecks its outputs after draining, not just before publication."""
    from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await _show_fixture_projects_in_cost_summary(conn, "project-1")
                await conn.execute("insert into business_flow_projection_outputs"
                                   "(output_revision,detail_rows,rollup_rows,leaf_rows) values(1,0,0,0)")
                await conn.execute("update business_projection_revisions set revision=1 where projection_key='flow'")
                async with conn.cursor() as cur:
                    assert await ensure_required_projection_bootstrap_jobs(cur)
            completed = await repository.run_queued_compute_jobs(max_jobs=20)
            assert completed.items and all(item.status == "succeeded" for item in completed.items)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
                    for mutation in (
                        "delete from business_project_runtime_snapshots where view_key='project_facts'",
                        "update business_project_runtime_snapshots set payload='{}'::jsonb,payload_gzip=''::bytea where view_key='project_facts'",
                        "update business_project_runtime_snapshots set content_hash=repeat('0',64) where view_key='project_facts'",
                        "update business_project_runtime_snapshots set contract_version='obsolete' where view_key='project_facts'",
                        "update business_project_runtime_snapshots set manifest=jsonb_set(manifest,'{total_count}','1') where view_key='project_facts'",
                        "update business_project_analysis_heads set manifest=jsonb_set(manifest,'{views}','{}')",
                    ):
                        await cur.execute("savepoint incomplete_facts")
                        await cur.execute(mutation)
                        assert await ensure_required_projection_bootstrap_jobs(cur) == ("recalculate_project_rollups",)
                        await cur.execute("rollback to savepoint incomplete_facts")
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
        finally:
            await repository._pool.close()

    _run_async(scenario())



@pytest.mark.parametrize("terminal", ["succeeded", "dead", "cancelled"])
def test_bundle_integrity_repair_has_one_stable_budget(postgres_dsn, terminal):
    """Lost output after success gets one repair, never an unbounded fresh target."""
    from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs
    from business_api.postgres_read_models import PostgresReadModelProvider

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await _show_fixture_projects_in_cost_summary(cur, "project-1")
                await cur.execute("insert into business_flow_projection_outputs"
                                  "(output_revision,detail_rows,rollup_rows,leaf_rows) values(1,0,0,0)")
                await cur.execute("update business_projection_revisions set revision=1 where projection_key='flow'")
                assert await ensure_required_projection_bootstrap_jobs(cur)
            completed = await repository.run_queued_compute_jobs(max_jobs=20)
            assert all(item.status == "succeeded" for item in completed.items)
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select to_jsonb(t) as row from source_transactions t order by source_key,record_key")
                source_before = await cur.fetchall()
                await cur.execute("delete from business_project_runtime_snapshots where view_key='project_facts'")
                assert cur.rowcount > 0
                for old_status in ("dead", "cancelled", "queued", "running"):
                    await cur.execute("savepoint original_terminal")
                    await cur.execute("update business_compute_jobs set status=%s "
                                      "where job_type='recalculate_project_rollups'", (old_status,))
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
                    await cur.execute("rollback to savepoint original_terminal")
            async def admit():
                async with repository._pool.connection() as conn, conn.cursor() as cur:
                    return await ensure_required_projection_bootstrap_jobs(cur)
            admissions = await asyncio.gather(admit(), admit(), admit())
            assert sum(value == ("recalculate_project_rollups",) for value in admissions) == 1
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select audit_id,payload from business_mutations where payload ? 'integrity_repair_of'")
                repairs = await cur.fetchall()
                assert len(repairs) == 1 and repairs[0]["payload"]["integrity_repair_of"]
                if terminal != "succeeded":
                    await cur.execute("update business_compute_jobs set status=%s where audit_id=%s",
                                      (terminal, repairs[0]["audit_id"]))
            if terminal == "succeeded":
                completed = await repository.run_queued_compute_jobs(max_jobs=20)
                assert len(completed.items) == 1 and completed.items[0].status == "succeeded"
                provider = PostgresReadModelProvider(postgres_dsn)
                try:
                    assert provider.project_runtime_snapshot(project_id="project-1", view_key="project_facts")
                finally:
                    provider.close()
                assert await admit() == ()
                async with repository._pool.connection() as conn:
                    await conn.execute("delete from business_project_runtime_snapshots where view_key='project_facts'")
            assert await admit() == ()
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select count(*) as n from business_mutations where payload ? 'integrity_repair_of'")
                assert (await cur.fetchone())["n"] == 1
                await cur.execute("select to_jsonb(t) as row from source_transactions t order by source_key,record_key")
                assert await cur.fetchall() == source_before
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_large_published_project_is_shared_by_concurrent_readers(postgres_dsn, monkeypatch, record_property):
    import business_api.app as app_module

    async def forbidden_build(*args, **kwargs):
        raise AssertionError("concurrent desktop reads must not reconstruct published costs")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("""insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_type,status)
                    select 'speed_lark','load-'||i,i::text,'Recipient A','1','Speed Lark','Approved'
                    from generate_series(10000,19999) i""")
                await cur.execute("""insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,
                    recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,output_revision,flow_output_revision)
                    select 'local','speed_lark','load-'||i,i,'A','Recipient A','confirmed',1,1 from generate_series(10000,19999) i""")
                await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,
                    level,sort_order,is_leaf,recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,cost_code,split_amount,output_revision)
                    select 'local','speed_lark','load-'||i,i,'load-leaf-'||i,0,i,true,'project-1','Published project','confirmed',
                    '01-01-0010','confirmed','01-01-0010',1,1 from generate_series(10000,19999) i""")
                await cur.execute("update business_flow_projection_outputs set detail_rows=10002,rollup_rows=10002,leaf_rows=10003")
                from business_api.authority_jobs import fingerprint_source_rows
                from business_api.vendor_supplier_jobs import (
                    VENDOR_RECOGNITION_SCHEMA_VERSION,
                    _effective_vendor_match_key,
                )
                await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": "speed_lark"})
                await cur.execute("update business_vendor_resolution_rows set raw_payee='Recipient A',effective_match_key=%s,"
                                  "recognition_schema_version=%s where source_key='speed_lark'",
                                  (_effective_vendor_match_key("Recipient A", "Recipient A"), VENDOR_RECOGNITION_SCHEMA_VERSION))
                started = time.perf_counter()
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
                record_property("publish_10003_leaves_seconds", round(time.perf_counter() - started, 3))
        monkeypatch.setattr(app_module, "_runtime_complete_snapshot_payload", forbidden_build)
        await asyncio.to_thread(_concurrent_project_reads, postgres_dsn, record_property)
        await repository._pool.close()

    _run_async(scenario())


def test_directory_change_reuses_many_project_facts_and_publishes_matching_client_hashes(postgres_dsn, monkeypatch):
    """A scoped edit must not re-encode every foreign fact body during preparation."""
    import gzip
    import hashlib
    import json

    from psycopg import AsyncCursor

    import business_api.project_facts_publication as publication
    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_facts import project_facts_content_hash
    from tests.test_master_edit_history_postgres import _commit
    from tests.test_project_analysis_outputs_postgres import _seal_source_inputs

    projects = ("project-1", *(f"directory-peer-{i}" for i in range(1, 9)))
    encoded_fact_bodies = []
    compact_fact_bodies = []
    encoded_shared_directories = []
    prepared_shared_directories = []
    project_directory_reads = []
    encode = publication.encode_project_facts
    encode_directory = publication.encode_published_payload
    preencode = publication.preencode_project_json
    execute = AsyncCursor.execute

    def measured_encode(payload, **kwargs):
        if "leaves" in payload or "leaves" in payload.get("facts", {}):
            facts = payload if "leaves" in payload else payload["facts"]
            encoded_fact_bodies.append((facts.get("project_id"), "compact" if "facts" in payload else "full"))
            shared = kwargs.get("shared_subtrees", {})
            frozen_directory = encoded_shared_directories[-1]
            directory = json.loads(gzip.decompress(frozen_directory))
            if "facts" in payload:
                compact_fact_bodies.append(1)
                assert payload["_shared_directory_hash"] == hashlib.sha256(frozen_directory).hexdigest()
                assert "project_master_rows" not in facts["scope"]
                assert not set(directory["candidate_sources"]) & set(facts["presentation_context"]["candidate_sources"])
            else:
                # Full publication restores the frozen directory, including the
                # private decoded path which deliberately has new object IDs.
                assert facts["scope"]["project_master_rows"] == directory["project_master_rows"]
                for key, source in directory["candidate_sources"].items():
                    assert facts["presentation_context"]["candidate_sources"][key] == source
                for key in ("authority", "leaves", "source_records", "payment_facts"):
                    assert shared[id(facts[key])][0] is facts[key], "every final project must reuse its unchanged JSON members"
        return encode(payload, **kwargs)

    def measured_directory(payload, **kwargs):
        encoded = encode_directory(payload, **kwargs)
        if "project_master_rows" in payload:
            shared = kwargs["shared_subtrees"]
            for value in (payload["project_master_rows"], *payload["candidate_sources"].values()):
                assert shared[id(value)][0] is value
            encoded_shared_directories.append(encoded)
        return encoded

    def measured_preencode(values, **kwargs):
        prepared_shared_directories.append(1)
        return preencode(values, **kwargs)

    async def measured_execute(cur, statement, parameters=None, **kwargs):
        normalized = " ".join(str(statement).split())
        if (normalized.startswith("select project_id,project_number,project_name,raw_json from cloud_project_master")
                or normalized.startswith("select m.project_id,m.project_number,m.project_name,m.raw_json,p.show_in_cost_summary")
                ) and "limit" not in normalized:
            project_directory_reads.append(1)
        return await execute(cur, statement, parameters, **kwargs)

    def independent_readback():
        result = []
        for _ in range(2):
            provider = PostgresReadModelProvider(postgres_dsn)
            try:
                hashes = {}
                for project in projects:
                    payload, digest, revision, _ = provider.project_runtime_snapshot(
                        project_id=project, view_key="project_facts", metadata_only=False)
                    assert project_facts_content_hash(payload) == digest
                    options = payload["presentation_context"]["candidate_sources"]["project_info"]["options"]
                    assert "Changed project" in {row["label"] for row in options}
                    hashes[project] = (digest, revision)
                result.append(hashes)
            finally:
                provider.close()
        assert result[0] == result[1]

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository, seed_profile=False)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                      "select 'local','directory-peer-'||i,'Peer '||i from generate_series(1,8) i")
                    await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                      "select org_id,project_id,'yes' from cloud_project_master where org_id='local'")
                    await cur.execute("update cloud_project_master set project_name='286 Cedar Spur Rd' where project_id='project-1'")
                    await cur.execute("update source_transactions set sw_project_addr='286 Cedar Spur Rd', "
                                      "sw_cost_code='01-01-0010' where record_key in ('published-1','published-2')")
                    await cur.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_type,status,"
                                      "sw_project_addr,sw_cost_code) select 'ramp','directory-'||i,i::text,'Recipient A','1',"
                                      "'Ramp','Approved','Peer '||(1+i%8),'01-01-0010' from generate_series(1,80) i")
                    await cur.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,recognized_vendor_id,"
                                      "recognized_vendor_name,recognized_vendor_state,output_revision,flow_output_revision) "
                                      "select 'local','ramp','directory-'||i,1000+i,'A','Recipient A','confirmed',1,1 from generate_series(1,80) i")
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,level,sort_order,"
                                      "is_leaf,recognized_project_id,recognized_project_name,recognized_project_state,recognized_cost_code,"
                                      "recognized_cost_code_state,cost_code,split_amount,output_revision) "
                                      "select 'local','ramp','directory-'||i,1000+i,'directory-leaf-'||i,0,i,true,'directory-peer-'||(1+i%8),"
                                      "'Peer '||(1+i%8),'confirmed','01-01-0010','confirmed','01-01-0010',1,1 from generate_series(1,80) i")
                    await cur.execute("update business_flow_projection_outputs set detail_rows=82,rollup_rows=82,leaf_rows=83")
                    await _seal_source_inputs(cur)
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                    await cur.execute("select project_id,payload_gzip from business_project_runtime_snapshots")
                    before = {row["project_id"]: json.loads(gzip.decompress(row["payload_gzip"])) for row in await cur.fetchall()}
            monkeypatch.setattr(publication, "encode_project_facts", measured_encode)
            monkeypatch.setattr(publication, "encode_published_payload", measured_directory)
            monkeypatch.setattr(publication, "preencode_project_json", measured_preencode)
            monkeypatch.setattr(AsyncCursor, "execute", measured_execute)
            await _commit(repository, UserContext(user_id="editor", role="super_admin"), "project_master", "project-1",
                          revision=1, payload={"field_key": "project_info_project_name", "new_value": "Changed project"})
            completed = await repository.run_queued_compute_jobs(max_jobs=4)
            assert completed.completed == 4, completed
            assert compact_fact_bodies
            # Renaming the only matching master moves its original-text payments into a new group.
            raw_group = "raw:286 Cedar Spur Rd"
            assert {pid for pid, kind in encoded_fact_bodies if kind == "compact"} == {"project-1", raw_group}
            assert sorted(pid for pid, kind in encoded_fact_bodies if kind == "full") == sorted((*projects, raw_group))
            assert len(encoded_shared_directories) == 1
            assert len(prepared_shared_directories) == 1
            # The source-resolution job reads its recognition directory once;
            # all subsequent project publications share one additional read.
            assert len(project_directory_reads) == 2
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select snapshot.project_id,snapshot.payload,snapshot.payload_gzip,snapshot.content_hash "
                    "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
                    "on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision")).fetchall()
            assert {row["project_id"] for row in rows} == {*projects, raw_group}
            for row in rows:
                assert row["payload"] is None
                payload = json.loads(gzip.decompress(row["payload_gzip"]))
                assert project_facts_content_hash(payload) == row["content_hash"]
                if row["project_id"] == raw_group:
                    assert payload["leaves"]
                elif row["project_id"] != "project-1":
                    previous = before[row["project_id"]]
                    for key in ("authority", "source_records", "leaves"):
                        assert payload[key] == previous[key]
                    assert payload["scope"]["facts"] == previous["scope"]["facts"]
                    assert (payload["scope"]["project_financial_rows"][0]["values"]["financial_output_revision"] ==
                            previous["scope"]["project_financial_rows"][0]["values"]["financial_output_revision"])
            await asyncio.to_thread(independent_readback)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def _concurrent_project_reads(dsn, record_property):
    from fastapi.testclient import TestClient

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_fact_snapshot import materialize_project_view
    from costflow.services.project_facts import project_facts_content_hash
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_analysis_projection_read_model import _Auth, _headers

    provider = PostgresReadModelProvider(dsn)
    payload_reads = []
    original_read = provider._fetchall

    def read(sql, params):
        if "snapshot.payload_gzip" in sql:
            payload_reads.append(params)
        assert "select snapshot.payload as payload" not in sql, "HTTP must not expand published row JSON"
        return original_read(sql, params)

    provider._fetchall = read
    provider.user_column_preferences = lambda *, user_id, view_key: {"revision": 1, "preferences": {"owner": user_id}}
    application = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="http://kong:8000",
                                      supabase_anon_key="anon"), auth_backend=_Auth(), read_model_provider=provider)
    try:
        with TestClient(application) as client:
            async def finish_startup():
                task = application.state.flow_projection_warm_task
                if task is not None:
                    await asyncio.gather(task, return_exceptions=True)

            client.portal.call(finish_startup)
            views = ("cost_code", "supplier", "fee_category", "payment", "cost_summary_detail")
            import threading
            sample_lock = threading.Lock()
            sample = []

            def load(index):
                user = f"user-{index % 2 + 1}"
                params = {"scope_key": "project-1", "view_key": "project_facts"}
                headers = {**_headers(user), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION,
                           "X-CostFlow-Project-Facts": "project_facts.v2"}
                manifest = client.get("/runtime/snapshots/manifest", headers=headers, params=params)
                assert manifest.status_code == 200, manifest.text
                snapshot = client.get("/runtime/snapshots", headers=headers, params=params)
                assert snapshot.status_code == 200, snapshot.text
                body = snapshot.json()
                assert body["content_hash"] == manifest.json()["content_hash"] == project_facts_content_hash(body["payload"])
                assert all(pref["preferences"]["owner"] == user for pref in body["payload"]["preferences"].values())
                leaf_count = len(body["payload"]["leaves"])
                assert leaf_count == 10004  # 10,003 process leaves plus independent off-process cost.
                with sample_lock:
                    if not sample:
                        sample.append(body)
                return body["revision"], body["content_hash"], leaf_count, len(snapshot.content)

            started = time.perf_counter()
            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(load, range(16)))
            record_property("sixteen_fact_reads_seconds", round(time.perf_counter() - started, 3))
            assert len({result[0] for result in results}) == len({result[1] for result in results}) == 1
            assert len(payload_reads) == 1  # One compressed project generation across users and views.
            cache = application.state.runtime_snapshot_cache
            assert cache._bytes <= 128 * 1024 * 1024 and not cache._pending
            record_property("retained_snapshot_bytes", cache._bytes)
            record_property("retained_snapshot_entries", len(cache._entries))
            record_property("persisted_payload_reads", len(payload_reads))
            record_property("project_fact_leaves", results[0][2])
            # TestClient has already decoded Content-Encoding. This is JSON
            # size, not measured network traffic or retained server memory.
            record_property("project_fact_decoded_bytes", results[0][3])
            assert len(cache._entries) == 1
            assert cache._bytes < 8 * 1024 * 1024
            body = sample[0]
            for view in views:
                started = time.perf_counter()
                local = materialize_project_view(body["payload"], view, expected_hash=body["content_hash"],
                                                 expected_org_id="local", expected_project_id="project-1")
                assert local["state"] == "ready", local["missing_requirements"]
                assert local["source_authority"]["content_hash"] == body["content_hash"]
                assert local["preferences"]["preferences"]["owner"] in {"user-1", "user-2"}
                if view == "cost_code":
                    assert len(local["rows"]) >= 10000, "the actual client view must contain the large fixture"
                record_property(view + "_local_rows", len(local["rows"]))
                record_property(view + "_assemble_seconds", round(time.perf_counter() - started, 3))
            assert len(payload_reads) == 1, "local views must never query the publication store"
    finally:
        provider.close()


def test_cold_desktop_reads_persisted_manifests_and_rejects_pending_generation(postgres_dsn, monkeypatch):
    import business_api.app as app_module

    async def forbidden_build(*args, **kwargs):
        raise AssertionError("desktop reads must never reconstruct this project")

    monkeypatch.setattr(app_module, "_runtime_complete_snapshot_payload", forbidden_build)
    _run_async(_scenario(postgres_dsn))


@pytest.mark.parametrize("operation", ["rename", "delete"])
@pytest.mark.parametrize("canonical", [False, True])
def test_other_project_candidates_update_without_rebuilding_its_costs(postgres_dsn, monkeypatch, operation, canonical):
    if canonical:
        monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    _run_async(_candidate_change(postgres_dsn, monkeypatch, operation))


@pytest.mark.parametrize("terminal", ["dead", "cancelled"])
def test_candidate_copy_cannot_acknowledge_an_unpublished_cost_edit(postgres_dsn, terminal):
    _run_async(_candidate_failed_cost(postgres_dsn, terminal))


async def _candidate_failed_cost(dsn, terminal):
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Other old')")
            await _show_fixture_projects_in_cost_summary(cur)
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            before = json.loads(gzip.decompress((await cur.fetchone())["financial"]))["scope"]["facts"]
    user = UserContext(user_id="editor", role="super_admin")
    command = MutationDryRunRequest(operation="upsert", entity_type="cost_code_override",
        entity_id="project-1:01-00-0000:unincurred", client_mutation_id=uuid.uuid4().hex,
        payload={"project_id": "project-1", "cost_code": "01-00-0000", "cost_code_level": 1,
                 "field_key": "unincurred", "new_value": "25"})
    result = await repository.commit_mutation(command, user=user,
        impact=ImpactGraph().resolve(command.operation, command.entity_type),
        operation_id="failed-cost-edit", diagnostics_id="runtime-test")
    assert [job.job_type for job in result.queued_jobs] == ["recalculate_project_rollups"]
    failed_id = result.queued_jobs[0].job_id
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update business_compute_jobs set status=%s where job_id=%s", (terminal, failed_id))
    await asyncio.to_thread(_api, dsn, pending=True)
    await _commit(repository, user, "project_master", "project-2",
                  payload={"field_key": "project_info_project_name", "new_value": "Other new"})
    run = await repository.run_queued_compute_jobs(max_jobs=4)
    assert len(run.items) == 4 and all(item.status == "succeeded" for item in run.items), run
    # Copying unchanged financial rows for new dropdowns is not cost recovery.
    await asyncio.to_thread(_api, dsn, pending=True)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            assert json.loads(gzip.decompress((await cur.fetchone())["financial"]))["scope"]["facts"] == before
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            assert json.loads(gzip.decompress((await cur.fetchone())["financial"]))["scope"]["facts"] != before
            await cur.execute("select status from business_compute_jobs where job_id=%s", (failed_id,))
            assert (await cur.fetchone())["status"] == terminal
    await asyncio.to_thread(_api, dsn, expected_projects={"Other new", "Published project"})
    await repository._pool.close()


@pytest.mark.parametrize("terminal", ["dead", "cancelled"])
def test_candidate_copy_recovers_a_failed_foreign_master_publication(postgres_dsn, terminal):
    _run_async(_candidate_failed_master(postgres_dsn, terminal))


async def _candidate_failed_master(dsn, terminal):
    from business_api.models import UserContext
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Other old')")
            await _show_fixture_projects_in_cost_summary(cur)
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            before = json.loads(gzip.decompress((await cur.fetchone())["financial"]))["scope"]["facts"]
    result = await _commit(repository, UserContext(user_id="editor", role="super_admin"), "project_master", "project-2",
                           payload={"field_key": "project_info_project_name", "new_value": "Other new"})
    run = await repository.run_queued_compute_jobs(max_jobs=3)
    assert len(run.items) == 3 and all(item.status == "succeeded" for item in run.items), run
    failed_id = next(job.job_id for job in result.queued_jobs if job.job_type == "recalculate_project_rollups")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update business_compute_jobs set status=%s where job_id=%s", (terminal, failed_id))
    await asyncio.to_thread(_api, dsn, pending=True)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-2"]})
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            assert json.loads(gzip.decompress((await cur.fetchone())["financial"]))["scope"]["facts"] == before
            await cur.execute("select status from business_compute_jobs where job_id=%s", (failed_id,))
            assert (await cur.fetchone())["status"] == terminal
    await asyncio.to_thread(_api, dsn, expected_projects={"Other new", "Published project"})
    await repository._pool.close()


async def _candidate_change(dsn, monkeypatch, operation):
    from business_api import analysis_projections, project_facts_publication
    from business_api.models import UserContext
    from costflow.services.project_facts import _unpack_project_scope, project_native_metadata
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Other old')")
            await _show_fixture_projects_in_cost_summary(cur)
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            before_packet = json.loads(gzip.decompress((await cur.fetchone())["financial"]))
            before = _unpack_project_scope(before_packet, "project-1")["facts"]
            before_flow_identity = project_native_metadata(before_packet)["scope_status_summary"]
    await asyncio.to_thread(_api, dsn, expected_projects={"Other old", "Published project"},
                            facts_schema=before_packet["schema_version"])
    original = analysis_projections._load_cost_scope

    def no_unrelated_cost_rebuild(fetchall, **kwargs):
        assert kwargs["project_ids"] != ("project-1",), "global dropdown changes must reuse this project's cost rows"
        return original(fetchall, **kwargs)

    monkeypatch.setattr(analysis_projections, "_load_cost_scope", no_unrelated_cost_rebuild)
    authority = project_facts_publication._authority

    def no_unrelated_authority_rebuild(scope, **kwargs):
        assert scope["project_ids"] != ("project-1",), "directory propagation must reuse unchanged row mutation authority"
        return authority(scope, **kwargs)

    monkeypatch.setattr(project_facts_publication, "_authority", no_unrelated_authority_rebuild)
    await _commit(repository, UserContext(user_id="editor", role="super_admin"), "project_master", "project-2",
        operation="upsert" if operation == "rename" else "delete",
        payload={"field_key": "project_info_project_name", "new_value": "Other new"} if operation == "rename" else {})
    await asyncio.to_thread(_api, dsn, pending=True, facts_schema=before_packet["schema_version"])
    run = await repository.run_queued_compute_jobs(max_jobs=4)
    assert len(run.items) == 4 and all(item.status == "succeeded" for item in run.items), run
    expected = {"Published project", "Other new"} if operation == "rename" else {"Published project"}
    await asyncio.to_thread(_api, dsn, expected_projects=expected, facts_schema=before_packet["schema_version"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select snapshot.payload_gzip as financial from business_project_analysis_heads head join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision where head.project_id='project-1' and snapshot.view_key='project_facts'")
            updated = json.loads(gzip.decompress((await cur.fetchone())["financial"]))
            assert _unpack_project_scope(updated, "project-1")["facts"] == before
            assert updated["authority"] == before_packet["authority"]
            assert updated["leaves"] == before_packet["leaves"]
            updated_flow_identity = project_native_metadata(updated)["scope_status_summary"]
            for key in ("flow_projection_revision", "flow_count"):
                assert updated_flow_identity[key] == before_flow_identity[key]
    await repository._pool.close()


async def _scenario(dsn):
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    first = await asyncio.to_thread(_api, dsn)
    command = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id="project-1",
        expected_revision=0, client_mutation_id=uuid.uuid4().hex,
        payload={"field_key": "latest_progress", "new_value": "Framing"})
    result = await repository.commit_mutation(command, user=UserContext(user_id="editor", role="super_admin"),
        impact=ImpactGraph().resolve(command.operation, command.entity_type), operation_id="runtime-edit", diagnostics_id="runtime-test")
    assert [job.job_type for job in result.queued_jobs] == ["recalculate_project_rollups"]
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            # A source transaction can start before the snapshot and commit
            # afterward. Readiness must not order transactions by created_at.
            await cur.execute("update business_compute_jobs set created_at=created_at-interval '1 day' where job_id=%s",
                              (result.queued_jobs[0].job_id,))
    await asyncio.to_thread(_api, dsn, pending=True)
    for state in ("leased", "running", "failed"):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update business_compute_jobs set status=%s where job_id=%s", (state, result.queued_jobs[0].job_id))
        await asyncio.to_thread(_api, dsn, pending=True)
    run = await repository.run_queued_compute_jobs(max_jobs=1)
    assert len(run.items) == 1 and run.items[0].status == "succeeded", run
    second = await asyncio.to_thread(_api, dsn)
    assert second != first
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            # A late failed job blocks reads until a new publication includes
            # the actual current inputs; the old failure remains auditable.
            await cur.execute("update business_compute_jobs set status='dead' where job_id=%s", (result.queued_jobs[0].job_id,))
    await asyncio.to_thread(_api, dsn, pending=True)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    assert await asyncio.to_thread(_api, dsn) != second
    await repository._pool.close()


def _api(dsn, *, pending=False, expected_projects=None, facts_schema="project_facts.v2"):
    from fastapi.testclient import TestClient

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_fact_snapshot import materialize_project_view
    from costflow.services.project_facts import project_facts_content_hash
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_analysis_projection_read_model import _Auth, _headers

    provider = PostgresReadModelProvider(dsn)
    queries = []
    original = provider._fetchall

    def read(sql, params):
        queries.append(sql)
        return original(sql, params)

    provider._fetchall = read
    provider.user_column_preferences = lambda *, user_id, view_key: {
        "revision": 1, "preferences": {"test_owner": user_id}}
    application = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
        supabase_url="http://kong:8000", supabase_anon_key="anon"), auth_backend=_Auth(), read_model_provider=provider)
    revisions = set()
    try:
        with TestClient(application) as client:
            async def finish_startup():
                task = application.state.flow_projection_warm_task
                if task is not None:
                    await asyncio.gather(task, return_exceptions=True)

            # Measure request queries after the separate retained FLOW warm-up.
            client.portal.call(finish_startup)
            headers = {**_headers("user-1"), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION,
                       "X-CostFlow-Project-Facts": facts_schema}
            params = {"scope_key": "project-1", "view_key": "project_facts"}
            queries.clear()
            manifest = client.get("/runtime/snapshots/manifest", headers=headers, params=params)
            if pending:
                assert manifest.status_code == 503 and "awaiting publication" in manifest.text
                return revisions
            assert manifest.status_code == 200, manifest.text
            assert len(queries) == 1 and "snapshot.manifest as payload" in queries[0]
            assert "snapshot.payload" not in queries[0]
            queries.clear()
            snapshot = client.get("/runtime/snapshots", headers=headers, params=params)
            assert snapshot.status_code == 200, snapshot.text
            body = snapshot.json()
            assert body["content_hash"] == manifest.json()["content_hash"] == project_facts_content_hash(body["payload"])
            assert len(queries) == 2 and all("business_project_runtime_snapshots" in sql for sql in queries)
            for view in ("cost_code", "supplier", "fee_category", "payment", "cost_summary_detail"):
                local = materialize_project_view(body["payload"], view, expected_hash=body["content_hash"],
                                                 expected_org_id="local", expected_project_id="project-1")
                assert local["state"] == "ready", local["missing_requirements"]
                assert local["source_authority"]["content_hash"] == body["content_hash"]
                if view == "cost_code" and expected_projects is not None:
                    options = local["candidate_sources"]["project_info"]["options"]
                    assert {option["label"] for option in options} == expected_projects
                assert local["preferences"]["preferences"]["test_owner"] == "user-1"
                revisions.add(local["projection_revision"])
            other = client.get("/runtime/snapshots", params=params,
                headers={**_headers("user-2"), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION,
                         "X-CostFlow-Project-Facts": facts_schema}).json()
            assert other["content_hash"] == body["content_hash"]
            assert all(pref["preferences"]["test_owner"] == "user-2" for pref in other["payload"]["preferences"].values())
            rejected = client.get("/runtime/snapshots", headers=headers,
                params={**params, "project_ids": "project-2"})
            assert rejected.status_code == 400
            assert len(revisions) == 1
    finally:
        provider.close()
    return revisions
