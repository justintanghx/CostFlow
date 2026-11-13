"""Real claim-fence regression tests; only disposable 092 schemas are permitted."""
import asyncio
import os
import uuid

import pytest
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from business_api.import_lifecycle import PostgresImportLifecycleStore
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn


@pytest.fixture
def postgres_dsn(request):
    if os.environ.get("COSTFLOW_TEST_POSTGRES_SCHEMA", "").strip():
        pytest.fail("native atomic tests require a fresh schema, never a retained schema")
    from pathlib import Path

    from psycopg import Connection, conninfo, sql

    from tests.test_business_api_postgres_roundtrip import _SHADOW_SCHEMA_RE

    parent = _postgres_dsn.__wrapped__(request)
    try:
        dsn = next(parent)
        # The parent created this schema in this invocation: retained overrides
        # were rejected above. Confirm the runtime binding before adding DDL.
        expected_options = conninfo.conninfo_to_dict(dsn).get("options", "")
        with Connection.connect(dsn) as runtime:
            schema = runtime.execute("select current_schema()").fetchone()[0]
        if not schema or not _SHADOW_SCHEMA_RE.fullmatch(schema):
            raise RuntimeError("native fixture requires its newly created isolated schema")
        if expected_options != f"-c search_path={schema}":
            raise RuntimeError("native fixture runtime schema binding differs")
        admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
                                          options=expected_options)
        with Connection.connect(admin_dsn) as admin:
            admin.execute("set lock_timeout = '2s'")
            admin.execute("set statement_timeout = '15s'")
            for name in ("020_secure_file_import_runs.sql", "023_import_lifecycle.sql",
                         "024_import_lifecycle_payload.sql"):
                ddl = (Path(__file__).resolve().parents[1] / "business_api/sql" / name).read_text(encoding="utf-8")
                admin.execute(ddl.replace("public.", f'"{schema}".'))
            admin.execute(sql.SQL("grant select,insert,update on {}.file_import_runs to costflow_business")
                          .format(sql.Identifier(schema)))
        yield dsn
    finally:
        parent.close()


async def _seed(store):
    preview = await store.persist_preview(
        org_id="atomic-test", user_id="test-owner", actor_session_id="test-session",
        import_type="contract_ledger", project_ids=(), idempotency_key=uuid.uuid4().hex,
        base_revision=0, file_hash="a" * 64, file_bytes=2, parser_version="test",
        preview_token="test-token", preview_report={}, preview_metadata={},
        upload_payload=b"{}", parsed_state={})
    claim = await store.claim_confirmation(run_id=preview["run_id"], org_id="atomic-test",
        user_id="test-owner", token="test-token", base_revision=0)
    return dict(run_id=claim["run_id"], org_id="atomic-test", user_id="test-owner",
                claim_id=claim["apply_claim_id"])


async def _read(conn, key):
    return await (await conn.execute(
        "select status,result,apply_claim_id::text as claim_id,apply_lease_until "
        "from file_import_runs where run_id=%s", (key["run_id"],))).fetchone()


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_atomic_success_and_business_write_rollback(postgres_dsn):
    async def run():
        store = PostgresImportLifecycleStore(postgres_dsn)
        try:
            key = await _seed(store)
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
                with pytest.raises(RuntimeError, match="injected rollback"):
                    async with conn.transaction():
                        async with conn.cursor() as cur:
                            await store.require_active_claim_in_transaction(cur, **key)
                            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                              "values ('atomic-test','rollback-test','must rollback')")
                            await store.require_active_claim_in_transaction(cur, **key, require_live=False)
                            await store.mark_succeeded_in_transaction(cur, **key, result={"ok": True})
                            raise RuntimeError("injected rollback")
                row = await _read(conn, key)
                assert row["status"] == "applying" and row["result"] is None
                assert row["claim_id"] == key["claim_id"]
                assert not await (await conn.execute("select 1 from cloud_project_master "
                    "where org_id='atomic-test' and project_id='rollback-test'")).fetchone()
        finally:
            await store._pool.close()
    _run_async(run())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_locked_claim_blocks_heartbeat_until_atomic_success(postgres_dsn):
    async def run():
        store = PostgresImportLifecycleStore(postgres_dsn)
        heartbeat = None
        try:
            key = await _seed(store)
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
                pid = conn.info.backend_pid
                async with conn.transaction():
                    async with conn.cursor() as cur:
                        await store.require_active_claim_in_transaction(cur, **key)
                        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                          "values ('atomic-test','commit-test','atomic success')")
                        heartbeat = asyncio.create_task(store.renew_claim(**key))
                        # Observe a real server-side waiter, not just an unfinished task.
                        async with await AsyncConnection.connect(postgres_dsn, autocommit=True) as observer:
                            for _ in range(100):
                                blocked = await (await observer.execute(
                                    "select exists(select 1 from pg_stat_activity "
                                    "where %s = any(pg_blocking_pids(pid)))", (pid,))).fetchone()
                                if blocked[0]:
                                    break
                                await asyncio.sleep(.05)
                            else:
                                pytest.fail("heartbeat never waited on the lifecycle row lock")
                        assert not heartbeat.done()
                        await cur.execute("update file_import_runs set apply_lease_until=clock_timestamp() "
                                          "- interval '1 second' where run_id=%s", (key["run_id"],))
                        await store.require_active_claim_in_transaction(cur, **key, require_live=False)
                        await store.mark_succeeded_in_transaction(cur, **key, result={"ok": True})
                        assert not heartbeat.done()
                with pytest.raises(RuntimeError, match="no longer authoritative"):
                    await asyncio.wait_for(heartbeat, 5)
                row = await _read(conn, key)
                assert row["status"] == "succeeded" and row["result"] == {"ok": True}
                assert row["apply_lease_until"] is None
                assert await (await conn.execute("select 1 from cloud_project_master "
                    "where org_id='atomic-test' and project_id='commit-test'")).fetchone()
        finally:
            if heartbeat is not None and not heartbeat.done():
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            await store._pool.close()
    _run_async(run())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_expired_claim_cannot_fence_renew_or_fail(postgres_dsn):
    async def run():
        store = PostgresImportLifecycleStore(postgres_dsn)
        try:
            key = await _seed(store)
            async with await AsyncConnection.connect(postgres_dsn, autocommit=True, row_factory=dict_row) as conn:
                with pytest.raises(RuntimeError, match="no longer authoritative"):
                    async with conn.transaction():
                        async with conn.cursor() as cur:
                            await store.require_active_claim_in_transaction(
                                cur, **{**key, "claim_id": str(uuid.uuid4())})
                await conn.execute("update file_import_runs set apply_lease_until=clock_timestamp() "
                                   "- interval '1 second' where run_id=%s", (key["run_id"],))
                before = await _read(conn, key)
                with pytest.raises(RuntimeError, match="no longer authoritative"):
                    async with conn.transaction():
                        async with conn.cursor() as cur:
                            await store.require_active_claim_in_transaction(cur, **key)
                with pytest.raises(RuntimeError, match="no longer authoritative"):
                    await store.renew_claim(**key)
                with pytest.raises(RuntimeError, match="state changed"):
                    await store.mark_failed(**key, error="stale worker")
                assert await _read(conn, key) == before
        finally:
            await store._pool.close()
    _run_async(run())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_expired_native_preview_rotates_only_token_then_reclaims(postgres_dsn):
    import hashlib
    import json
    from dataclasses import asdict

    from business_api.models import UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.secure_file_imports import (
        ImportRequest,
        SecureImportService,
        _parsed_fingerprint,
    )
    from business_api.source_contract_confirmation import recover_expired_contract_preview
    from tests.test_source_contract_import import manifest, parse

    async def run():
        store = PostgresImportLifecycleStore(postgres_dsn)
        repository = PostgresBusinessRepository(postgres_dsn, connection_pool=store._pool)
        service = SecureImportService(repository=repository, org_id="local", lifecycle_store=store)
        # Explicit test identity/reauthorization only, never evidence of a real login.
        user = UserContext(user_id="recovery-test-owner", org_id="local", role="admin")
        request = ImportRequest(import_type="contract_ledger", filename="source.json", org_id="local",
                                actor_session_id="fixture-session", idempotency_key=uuid.uuid4().hex,
                                base_revision=0)
        async def test_reauthorize():
            return user
        try:
            data = manifest()
            payload = json.dumps(data).encode()
            parsed = parse(data)
            preview = await store.persist_preview(
                org_id=user.org_id, user_id=user.user_id, actor_session_id=request.actor_session_id,
                import_type=request.import_type, project_ids=(), idempotency_key=request.idempotency_key,
                base_revision=0, file_hash=hashlib.sha256(payload).hexdigest(), file_bytes=len(payload),
                parser_version="test", preview_token="old-test-token", preview_report={},
                preview_metadata={"request": asdict(request), "parsed_fingerprint": _parsed_fingerprint(parsed)},
                upload_payload=payload, parsed_state=asdict(parsed))
            owner = dict(run_id=preview["run_id"], org_id=user.org_id, user_id=user.user_id)
            await store.claim_confirmation(**owner, token="old-test-token", base_revision=0)
            async with await AsyncConnection.connect(postgres_dsn, autocommit=True) as conn:
                await conn.execute("update file_import_runs set apply_lease_until=clock_timestamp() "
                                   "- interval '1 second' where run_id=%s", (owner["run_id"],))
                before = await store.load(**owner)
                recovered = await recover_expired_contract_preview(
                    service, user=user, request=request, existing=before, reauthorize=test_reauthorize)
                after = await store.load(**owner)
                assert recovered["status"] == "recovery_confirmation_required"
                assert recovered["run_id"] == owner["run_id"]
                for name in ("run_id", "status", "apply_claim_id", "apply_attempt_count", "confirmed_at",
                             "file_hash", "file_bytes", "parsed_state", "preview_metadata", "upload_payload"):
                    assert after[name] == before[name], name
                assert after["preview_token_hash"] != before["preview_token_hash"]
                with pytest.raises((ValueError, RuntimeError)):
                    await store.claim_confirmation(**owner, token="old-test-token", base_revision=0)
                claimed = await store.claim_confirmation(
                    **owner, token=recovered["preview_token"], base_revision=0)
                assert claimed["status"] == "applying"
                assert claimed["apply_attempt_count"] == before["apply_attempt_count"] + 1
                assert claimed["apply_claim_id"] != before["apply_claim_id"]
                assert not await (await conn.execute("select 1 from business_mutations "
                    "where idempotency_key=%s", (request.idempotency_key,))).fetchone()
        finally:
            await store._pool.close()
    _run_async(run())


# These cases use the existing disposable 092 fixture above. Only the identity
# provider is a test double: HTTP routes, active session, permission lookup,
# native queue creation, input hashes, claims and projection handlers use PG.
_SPLIT_INPUT_TABLES = (
    "source_transactions", "source_import_batches", "split_rows", "cell_state",
    "cloud_contract_row_overrides", "cloud_project_master", "cloud_vendor_master",
    "cloud_cost_code_dict", "cloud_contract_ledger", "cloud_contract_ledger_lines",
    "cloud_custom_cell_values", "file_import_runs",
    "business_retained_flow_recognition",
)
_SPLIT_OUTPUT_TABLES = (
    "business_compute_jobs", "business_mutations", "business_flow_projection_outputs",
    "business_flow_projection_leaf_rows", "business_projection_revisions",
    "business_dependency_revisions", "business_change_events",
    "business_vendor_resolution_rows", "business_vendor_resolution_outputs",
)


async def _split_compensation_state(repository):
    from psycopg import sql

    state = {}
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            for table in (*_SPLIT_INPUT_TABLES, *_SPLIT_OUTPUT_TABLES):
                await cur.execute(sql.SQL(
                    "select to_jsonb(t) as value from {} t order by to_jsonb(t)::text"
                ).format(sql.Identifier(table)))
                state[table] = [row["value"] for row in await cur.fetchall()]
            await cur.execute("select scope_key,input_revision from business_dependency_revisions "
                              "where org_id='local' and input_revision>0 order by scope_key")
            state["input_revisions"] = await cur.fetchall()
    return state


def _split_compensation_preserved(before, after, *, original_jobs=True):
    for table in (*_SPLIT_INPUT_TABLES, "input_revisions"):
        assert after[table] == before[table], table
    for table in ("business_mutations", "business_flow_projection_outputs"):
        assert all(row in after[table] for row in before[table]), table
    if original_jobs:
        assert all(row in after["business_compute_jobs"]
                   for row in before["business_compute_jobs"])


def _split_compensation_request(old, *, record="split-comp:one", key="compensate-one"):
    return {"job_type": "rebuild_split_rows", "idempotency_key": key,
        "split_compensation": {"compensates_job_id": old["job_id"],
            "expected_output_revision": old["output_revision"],
            "source_records": [{"source_key": "speed_lark", "record_key": record}]}}


async def _split_http_run(client, job_id, *, succeeds=True):
    response = await client.post("/jobs/run-once", params={"max_jobs": 1, "job_ids": job_id})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["attempted"] == 1 and len(result["items"]) == 1, result
    assert result["items"][0]["job_id"] == job_id, result
    assert result["completed"] == int(succeeds) and result["failed"] == int(not succeeds), result
    assert result["items"][0]["status"] == ("succeeded" if succeeds else "failed"), result
    return result["items"][0]


async def _split_http_vendor_blocked(client, job_id):
    response = await client.post("/jobs/run-once", params={"max_jobs": 1, "job_ids": job_id})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["attempted"] == result["completed"] == result["failed"] == 0, result
    assert result["items"] == [], result


async def _split_compensation_seed(repository):
    from business_api.impact import ImpactGraph
    from business_api.source_contract_rebuild import queue_source_contract_projection_jobs
    from business_api.source_identity import record_id_for_key

    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_master set project_number='P1',"
                              "project_name='Project One',revision=revision+1 where project_id='project-1'")
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name,is_deleted) "
                              "values('local','project-tombstone','Retired project',1)")
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                              "values('local','01-00-0010','Framing',3)")
            await cur.execute("insert into source_import_batches(source_batch_id,source_key) "
                              "values('split-comp-batch','speed_lark')")
            await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision,input_revision) "
                              "values('local','global',0,1)")
            for record, amount in (("split-comp:one", "100"), ("split-comp:two", "200"),
                                   ("split-comp:empty", "0")):
                await cur.execute("insert into source_transactions(source_key,record_key,source_batch_id,"
                    "amount,flow_split_amount,sw_project_addr,sw_cost_code,desc_project,payee,raw_json) "
                    "values('speed_lark',%s,'split-comp-batch',%s,%s,'Project One',"
                    "'01-00-0010','Project One','Acme','{}')", (record, amount, amount))
            await cur.execute('insert into cell_state(record_id,"column",value,is_user_modified,updated_at) '
                              "values(%s,'amount','75',1,0)", (record_id_for_key("split-comp:one"),))
            await cur.execute("insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,"
                "project_name,cost_code,split_amount,is_user_modified,recognized_project_id,"
                "recognized_project_state,recognized_project_name,recognized_cost_code,recognized_cost_code_state) "
                "values('local','split-comp-manual',%s,'split-comp:two',0,0,'Project One',"
                "'01-00-0010',200,1,'project-1','user','Project One','01-00-0010','user')",
                (record_id_for_key("split-comp:two"),))
            # Fixture audit, not a claim that an upstream browser import ran.
            await cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
                "entity_key,operation,entity_type,base_revision,revision,actor_session_id,idempotency_key) "
                "values('split-comp-audit','split-comp-original','split-comp-diag','user-1',"
                "'contract_ledger','import','contract_ledger',0,1,'session-1','split-comp-original')")
            jobs = await queue_source_contract_projection_jobs(cur,
                ImpactGraph().resolve("import", "contract_ledger"), audit_id="split-comp-audit",
                operation_id="split-comp-original", diagnostics_id="split-comp-diag",
                source_detail="disposable split compensation fixture", rows_imported=3, rows_skipped=0)
            # A native batch can retain a now-deleted, legitimately empty sibling.
            # It must not be selected or resurrected by a compensation subset.
            await cur.execute("update source_transactions set is_deleted=1,revision=revision+1 "
                              "where record_key='split-comp:empty'")
    assert len(jobs) == 5
    return {job.job_type: job.job_id for job in jobs}


def _split_compensation_client(repository, dsn):
    import httpx

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.sessions import PostgresSessionChecker

    class FixtureAuth:
        async def user_from_bearer(self, token):
            assert token == "split-fixture-identity"
            return UserContext(user_id="user-1", org_id="local", role="admin")

    provider = PostgresReadModelProvider(dsn)
    app = create_app(Settings(business_db_dsn=dsn), repository=repository,
        auth_backend=FixtureAuth(), read_model_provider=provider,
        session_checker=PostgresSessionChecker(dsn, connection_pool=repository._pool))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
        headers={"Authorization": "Bearer split-fixture-identity",
            "X-CostFlow-Client-Version": "2.3.0", "X-CostFlow-Actor-Session-Id": "session-1"})
    # ASGITransport does not start background/lifespan workers. Every job below
    # is run through the real HTTP endpoint with one explicit persisted job ID.
    return client, provider


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_split_compensation_http_postgres_exact_subset_and_original_vendor(postgres_dsn):
    from business_api.postgres_repository import PostgresBusinessRepository

    async def run():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = None
        try:
            jobs = await _split_compensation_seed(repository)
            client, provider = _split_compensation_client(repository, postgres_dsn)
            async with client:
                await _split_http_run(client, jobs["rebuild_split_rows"])
                before = await _split_compensation_state(repository)
                old = next(row for row in before["business_compute_jobs"]
                           if row["job_id"] == jobs["rebuild_split_rows"])
                assert old["status"] == "succeeded" and old["output_revision"] > 0
                assert before["input_revisions"] == [{"scope_key": "global", "input_revision": 1}]
                assert len(old["request_scope"]["source_records"]) == 3
                for row in before["business_compute_jobs"]:
                    if row["job_id"] != old["job_id"]:
                        assert row["status"] == "queued" and row["attempts"] == 0
                        assert row["started_at"] is None and row["output_revision"] is None
                leaves = before["business_flow_projection_leaf_rows"]
                assert {row["record_key"] for row in leaves} == {"split-comp:one", "split-comp:two"}
                assert any(row["row_id"] == "split-comp-manual" and row["is_user_modified"] for row in leaves)

                body = _split_compensation_request(old)
                pending = None
                try:
                    async with await AsyncConnection.connect(postgres_dsn) as holder:
                        await holder.execute("select pg_advisory_xact_lock("
                                             "hashtextextended('costflow:compute-job-claim',0))")
                        pending = asyncio.create_task(client.post("/jobs", json=body))
                        async with await AsyncConnection.connect(postgres_dsn, autocommit=True) as observer:
                            for _ in range(100):
                                blocked = await (await observer.execute(
                                    "select exists(select 1 from pg_stat_activity "
                                    "where %s=any(pg_blocking_pids(pid)) "
                                    "and wait_event_type='Lock' and wait_event='advisory')",
                                    (holder.info.backend_pid,))).fetchone()
                                if blocked[0]:
                                    break
                                await asyncio.sleep(.05)
                            else:
                                pytest.fail("compensation POST never waited on the compute claim mutex")
                        assert not pending.done()
                        await _split_http_vendor_blocked(client, jobs["rebuild_vendor_resolution"])
                        assert await _split_compensation_state(repository) == before
                    # Only after the holder commits may POST persist admission.
                    response = await asyncio.wait_for(pending, 5)
                finally:
                    if pending is not None and not pending.done():
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
                assert response.status_code == 200, response.text
                first_id = response.json()["job_id"]
                admitted = await _split_compensation_state(repository)
                _split_compensation_preserved(before, admitted)
                assert len(admitted["business_compute_jobs"]) == len(before["business_compute_jobs"]) + 1
                assert len(admitted["business_mutations"]) == len(before["business_mutations"]) + 1
                assert admitted["business_flow_projection_outputs"] == before["business_flow_projection_outputs"]
                first_job = next(row for row in admitted["business_compute_jobs"] if row["job_id"] == first_id)
                assert first_job["operation_id"] != old["operation_id"]
                assert first_job["audit_id"] != old["audit_id"] and first_job["status"] == "queued"
                assert first_job["request_scope"]["source_records"] == body["split_compensation"]["source_records"]
                proof = first_job["request_scope"]["split_compensation"]
                assert proof["compensates_job_id"] == old["job_id"] and len(proof["input_hash"]) == 64

                await _split_http_vendor_blocked(client, jobs["rebuild_vendor_resolution"])
                repeated = await client.post("/jobs", json=body)
                assert repeated.status_code == 200 and repeated.json()["job_id"] == first_id
                overlap = await client.post("/jobs", json={**body, "idempotency_key": "overlap-queued"})
                assert overlap.status_code == 409 and overlap.json()["code"] == "split_compensation_conflict"
                changed_key = _split_compensation_request(old, record="split-comp:two")
                assert (await client.post("/jobs", json=changed_key)).status_code == 409
                assert await _split_compensation_state(repository) == admitted

                first = await _split_http_run(client, first_id)
                after_first = await _split_compensation_state(repository)
                _split_compensation_preserved(before, after_first)
                assert first["output_revision"] > old["output_revision"]
                for row in after_first["business_flow_projection_leaf_rows"]:
                    if row["record_key"] == "split-comp:one":
                        assert row["output_revision"] == first["output_revision"]
                    else:
                        assert row in leaves  # The unselected active sibling is byte-for-byte unchanged.
                repeated = await client.post("/jobs", json=body)
                assert repeated.status_code == 200 and repeated.json()["job_id"] == first_id
                overlap = await client.post("/jobs", json={**body, "idempotency_key": "overlap-finished"})
                assert overlap.status_code == 409 and overlap.json()["code"] == "split_compensation_conflict"
                assert await _split_compensation_state(repository) == after_first

                second_body = _split_compensation_request(old, record="split-comp:two", key="compensate-two")
                response = await client.post("/jobs", json=second_body)
                assert response.status_code == 200, response.text
                second_id = response.json()["job_id"]
                assert second_id not in {old["job_id"], first_id}
                second_admitted = await _split_compensation_state(repository)
                await _split_http_vendor_blocked(client, jobs["rebuild_vendor_resolution"])
                assert await _split_compensation_state(repository) == second_admitted
                second = await _split_http_run(client, second_id)
                compensated = await _split_compensation_state(repository)
                _split_compensation_preserved(before, compensated)
                assert second["output_revision"] > first["output_revision"]
                expected = {"split-comp:one": first["output_revision"], "split-comp:two": second["output_revision"]}
                assert {row["record_key"] for row in compensated["business_flow_projection_leaf_rows"]} == set(expected)
                assert all(row["output_revision"] == expected[row["record_key"]]
                           for row in compensated["business_flow_projection_leaf_rows"])
                assert len(compensated["business_flow_projection_outputs"]) == len(before["business_flow_projection_outputs"]) + 2

                # Execute only the ORIGINAL vendor job. Supplier/contract/project
                # jobs remain queued, proving newer cross-operation FLOW evidence
                # can be consumed without modifying or recreating that vendor job.
                vendor = await _split_http_run(client, jobs["rebuild_vendor_resolution"])
                final = await _split_compensation_state(repository)
                _split_compensation_preserved(before, final, original_jobs=False)
                assert old in final["business_compute_jobs"]
                assert final["business_flow_projection_leaf_rows"] == compensated["business_flow_projection_leaf_rows"]
                resolved = final["business_vendor_resolution_rows"]
                assert {row["record_key"] for row in resolved} == set(expected)
                assert all(row["flow_output_revision"] == expected[row["record_key"]] for row in resolved)
                vendor_output = next(row for row in final["business_vendor_resolution_outputs"]
                                     if row["output_revision"] == vendor["output_revision"])
                assert vendor_output["job_id"] == jobs["rebuild_vendor_resolution"]
                assert vendor_output["flow_output_revision"] == second["output_revision"]
                for row in before["business_compute_jobs"]:
                    if row["job_type"].startswith("recalculate_"):
                        assert row in final["business_compute_jobs"]
        finally:
            if provider is not None:
                provider.close()
            await repository._pool.close()
    _run_async(run())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("input_kind", ["source", "retained_pin_insert", "retained_pin_change"])
def test_split_compensation_http_postgres_input_drift_rolls_back(postgres_dsn, monkeypatch, input_kind):
    from business_api.compute_projection_jobs import PERSISTED_OUTPUT_HANDLERS
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.recovery_inputs import capture_recovery_inputs

    async def run():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = None
        try:
            jobs = await _split_compensation_seed(repository)
            client, provider = _split_compensation_client(repository, postgres_dsn)
            async with client:
                await _split_http_run(client, jobs["rebuild_split_rows"])
                if input_kind == "retained_pin_change":
                    async with repository._pool.connection() as conn:
                        await conn.execute("insert into business_retained_flow_recognition "
                            "(org_id,source_key,record_key,row_id,project_id,cost_code,input_hash) "
                            "values('local','speed_lark','split-comp:one','legacy-pin','project-1',"
                            "'01-00-0010',%s)", ("a" * 64,))
                initial = await _split_compensation_state(repository)
                # Native seed work may initialize counters; bind their actual values.
                initial_input_revisions = initial["input_revisions"]
                input_versions = tuple((row["scope_key"], row["input_revision"])
                                       for row in initial_input_revisions)
                old = next(row for row in initial["business_compute_jobs"]
                           if row["job_id"] == jobs["rebuild_split_rows"])
                body = _split_compensation_request(old)
                response = await client.post("/jobs", json=body)
                assert response.status_code == 200, response.text
                first_id = response.json()["job_id"]
                # Legacy changes, including the first pin in an empty set,
                # must invalidate the proof without any input-counter bump.
                if input_kind == "source":
                    async with repository._pool.connection() as conn:
                        await conn.execute("update source_transactions set amount='101' "
                                           "where record_key='split-comp:one'")
                elif input_kind == "retained_pin_insert":
                    async with repository._pool.connection() as conn:
                        await conn.execute("insert into business_retained_flow_recognition "
                            "(org_id,source_key,record_key,row_id,project_id,cost_code,input_hash) "
                            "values('local','speed_lark','split-comp:one','legacy-pin','project-1',"
                            "'01-00-0010',%s)", ("a" * 64,))
                else:
                    # The shipping role cannot update immutable pins. Use only
                    # this fixture's owner and freshly isolated search_path to
                    # simulate a legacy pin rewrite; no grants or role changes.
                    from psycopg.conninfo import conninfo_to_dict, make_conninfo

                    admin_dsn = make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
                        options=conninfo_to_dict(postgres_dsn)["options"])
                    async with await AsyncConnection.connect(admin_dsn) as conn:
                        await conn.execute("update business_retained_flow_recognition set cost_code='99-11-010201' "
                            "where org_id='local' and source_key='speed_lark' and record_key='split-comp:one'")
                before_run = await _split_compensation_state(repository)
                assert before_run["input_revisions"] == initial_input_revisions
                failed = await _split_http_run(client, first_id, succeeds=False)
                assert "inputs changed" in failed["detail"]
                after_run = await _split_compensation_state(repository)
                for table in (*_SPLIT_INPUT_TABLES, "input_revisions", "business_mutations",
                              "business_flow_projection_outputs", "business_flow_projection_leaf_rows",
                              "business_projection_revisions", "business_dependency_revisions", "business_change_events"):
                    assert after_run[table] == before_run[table], table
                assert all(row in after_run["business_compute_jobs"] for row in initial["business_compute_jobs"])
                failed_job = next(row for row in after_run["business_compute_jobs"] if row["job_id"] == first_id)
                assert failed_job["attempts"] == 1 and failed_job["output_revision"] is None
                await _split_http_vendor_blocked(client, jobs["rebuild_vendor_resolution"])
                assert await _split_compensation_state(repository) == after_run

                # A disjoint second subset reaches the REAL handler. Inject a
                # manual-row or retained-pin edit after it has written a new
                # output; the second validation hook must roll everything back.
                body = _split_compensation_request(old, record="split-comp:two", key="drift-after-output")
                response = await client.post("/jobs", json=body)
                assert response.status_code == 200, response.text
                second_id = response.json()["job_id"]
                before_handler = await _split_compensation_state(repository)
                assert before_handler["input_revisions"] == initial_input_revisions
                original_handler = PERSISTED_OUTPUT_HANDLERS["rebuild_split_rows"]
                published = []

                async def drift_after_real_handler(cur, job):
                    assert job["job_id"] == second_id
                    result = await original_handler(cur, job)
                    await cur.execute("select 1 from business_flow_projection_outputs where output_revision=%s",
                                      (result.output_revision,))
                    assert await cur.fetchone() is not None
                    published.append(result.output_revision)
                    assert await capture_recovery_inputs(cur) == input_versions
                    if input_kind == "source":
                        await cur.execute("update split_rows set split_amount=201,revision=revision+1 "
                                          "where row_id='split-comp-manual'")
                    else:
                        await cur.execute("insert into business_retained_flow_recognition "
                            "(org_id,source_key,record_key,row_id,project_id,cost_code,input_hash) "
                            "values('local','speed_lark','split-comp:two','split-comp-manual','project-1',"
                            "'01-00-0010',%s)", ("a" * 64,))
                    assert cur.rowcount == 1
                    assert await capture_recovery_inputs(cur) == input_versions
                    return result

                with monkeypatch.context() as fault:
                    fault.setitem(PERSISTED_OUTPUT_HANDLERS, "rebuild_split_rows", drift_after_real_handler)
                    failed = await _split_http_run(client, second_id, succeeds=False)
                assert len(published) == 1 and published[0] > old["output_revision"]
                assert "inputs changed" in failed["detail"]
                final = await _split_compensation_state(repository)
                for table in (*_SPLIT_INPUT_TABLES, "input_revisions", "business_mutations",
                              "business_flow_projection_outputs", "business_flow_projection_leaf_rows",
                              "business_projection_revisions", "business_dependency_revisions", "business_change_events"):
                    assert final[table] == before_handler[table], table
                assert all(row in final["business_compute_jobs"] for row in after_run["business_compute_jobs"])
                assert not any(row["output_revision"] == published[0] for row in final["business_flow_projection_outputs"])
                failed_job = next(row for row in final["business_compute_jobs"] if row["job_id"] == second_id)
                assert failed_job["attempts"] == 1 and failed_job["output_revision"] is None
                await _split_http_vendor_blocked(client, jobs["rebuild_vendor_resolution"])
                assert await _split_compensation_state(repository) == final
        finally:
            if provider is not None:
                provider.close()
            await repository._pool.close()
    _run_async(run())



@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_split_compensation_successor_http_postgres_subset_and_root_barrier(postgres_dsn):
    from business_api.postgres_repository import PostgresBusinessRepository

    async def run():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = None
        try:
            jobs = await _split_compensation_seed(repository)
            client, provider = _split_compensation_client(repository, postgres_dsn)
            async with client:
                await _split_http_run(client, jobs["rebuild_split_rows"])
                before = await _split_compensation_state(repository)
                root = next(row for row in before["business_compute_jobs"]
                            if row["job_id"] == jobs["rebuild_split_rows"])
                first_body = _split_compensation_request(root)
                first_body["split_compensation"]["source_records"].append(
                    {"source_key": "speed_lark", "record_key": "split-comp:two"})
                response = await client.post("/jobs", json=first_body)
                assert response.status_code == 200, response.text
                prior_id = response.json()["job_id"]
                prior_result = await _split_http_run(client, prior_id)
                after_prior = await _split_compensation_state(repository)
                _split_compensation_preserved(before, after_prior)
                prior = next(row for row in after_prior["business_compute_jobs"] if row["job_id"] == prior_id)

                # The predecessor owns two records, but its successor writes only one.
                body = _split_compensation_request(root, key="successor")
                body["split_compensation"].update(predecessor_job_id=prior_id,
                    expected_predecessor_output_revision=prior_result["output_revision"])
                response = await client.post("/jobs", json=body)
                assert response.status_code == 200, response.text
                successor_id = response.json()["job_id"]
                admitted = await _split_compensation_state(repository)
                _split_compensation_preserved(after_prior, admitted)
                successor = next(row for row in admitted["business_compute_jobs"] if row["job_id"] == successor_id)
                proof = successor["request_scope"]["split_compensation"]
                assert proof["compensates_job_id"] == root["job_id"]
                assert proof["expected_output_revision"] == root["output_revision"]
                assert proof["predecessor_job_id"] == prior_id
                assert proof["expected_predecessor_output_revision"] == prior_result["output_revision"]
                assert successor["request_scope"]["source_records"] == body["split_compensation"]["source_records"]
                await _split_http_vendor_blocked(client, jobs["rebuild_vendor_resolution"])
                repeat = await client.post("/jobs", json=body)
                assert repeat.status_code == 200 and repeat.json()["job_id"] == successor_id
                duplicate = await client.post("/jobs", json={**body, "idempotency_key": "other-successor"})
                assert duplicate.status_code == 409, duplicate.text
                assert await _split_compensation_state(repository) == admitted

                successor_result = await _split_http_run(client, successor_id)
                finished = await _split_compensation_state(repository)
                _split_compensation_preserved(before, finished)
                assert prior in finished["business_compute_jobs"]
                assert successor_result["output_revision"] > prior_result["output_revision"]
                prior_leaves = {leaf["row_id"]: leaf for leaf in after_prior["business_flow_projection_leaf_rows"]}
                for leaf in finished["business_flow_projection_leaf_rows"]:
                    if leaf["record_key"] == "split-comp:one":
                        assert leaf["output_revision"] == successor_result["output_revision"]
                        for field in ("split_amount", "recognized_project_id", "recognized_project_name",
                                      "recognized_project_state", "recognized_cost_code", "recognized_cost_code_state"):
                            assert leaf[field] == prior_leaves[leaf["row_id"]][field], field
                    else:
                        assert leaf in after_prior["business_flow_projection_leaf_rows"]
                repeat = await client.post("/jobs", json=body)
                assert repeat.status_code == 200 and repeat.json()["job_id"] == successor_id
                assert (await client.post("/jobs", json={**body, "idempotency_key": "finished-duplicate"})).status_code == 409
                assert await _split_compensation_state(repository) == finished

                await _split_http_run(client, jobs["rebuild_vendor_resolution"])
                final = await _split_compensation_state(repository)
                _split_compensation_preserved(before, final, original_jobs=False)
                assert root in final["business_compute_jobs"] and prior in final["business_compute_jobs"]
                assert final["business_flow_projection_leaf_rows"] == finished["business_flow_projection_leaf_rows"]
                expected = {"split-comp:one": successor_result["output_revision"],
                            "split-comp:two": prior_result["output_revision"]}
                assert {row["record_key"] for row in final["business_vendor_resolution_rows"]} == set(expected)
                assert all(row["flow_output_revision"] == expected[row["record_key"]]
                           for row in final["business_vendor_resolution_rows"])
                assert (await client.post("/jobs", json={**body, "idempotency_key": "after-vendor"})).status_code == 409
                assert await _split_compensation_state(repository) == final
        finally:
            if provider is not None:
                provider.close()
            await repository._pool.close()
    _run_async(run())
