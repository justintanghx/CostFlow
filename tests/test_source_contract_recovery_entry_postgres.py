"""Recovery through the real app, persisted session, transaction and journal."""

import json
from dataclasses import replace

import pytest

from business_api import source_contract_recovery as recovery
from business_api.dependency_scopes import lock_global_scope
from business_api.file_imports import _apply_rows
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.sessions import PostgresSessionChecker
from business_api.source_contract_rebuild import ledger_snapshot_hash, read_rebuild_snapshot
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_native_import_atomic_postgres import postgres_dsn as _import_dsn
from tests.test_source_contract_import import parse
from tests.test_source_contract_recovery_entry import Auth, app_with_repository, request

postgres_dsn = _postgres_dsn
import_dsn = _import_dsn
HEADERS = {"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "session-1",
           "Idempotency-Key": "restore-real-entry", "X-CostFlow-Client-Version": "2.4.26"}


async def prepare(repo, user):
    async with repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) "
                              "values('local','S0047','S0047','975 Berry Ave')")
            await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                              "values('local','V1','V1','Supplier')")
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                              "values('local','06-11-0030','Framing',3,0)")
            await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,contract_amount) "
                              "values('local','old','S0047','Private old work',999)")
            await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,scope_cost_code,split_amount) "
                              "values('local','old-line','old','S0047','06-11-0030',999)")
            await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json,revision) "
                              "values('local','manual','[\"old\"]','{}',7)")
            await cur.execute("insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value,revision) "
                              "values('local','unrelated','row','note','Keep unrelated',7),"
                              "('local','contract_ledger','old','recognized_vendor_id','V1',7)")
            await cur.execute("insert into business_revisions(entity_key,revision) values"
                              "('contract_row_override:manual',7),('contract_vendor_resolution_override:old',7),"
                              "('custom_cell_value:contract_ledger:old:recognized_vendor_id',7)")
            await cur.execute("insert into source_transactions(record_key,source_key,amount,raw_json) "
                              "values('recovery-source','speed_lark','40','{}')")
            await lock_global_scope(cur)
            before = await read_rebuild_snapshot(cur, org_id="local")
            parsed = parse()
            metadata = {**parsed.source_metadata, "mode": "replace_all_recoverable", "operation_scope": "organization",
                        "expected_ledger_hash": ledger_snapshot_hash(before)}
            await _apply_rows(cur, replace(parsed, source_metadata=metadata), user=user, changed_master_rows=[])
            await cur.execute("select rebuild_id from business_source_contract_rebuilds")
            rebuild_id = (await cur.fetchone())["rebuild_id"]
            await cur.execute("insert into business_revisions(entity_key,revision) values(%s,7)",
                              (recovery.ENTITY_KEY,))
            return rebuild_id


async def database_state(repo):
    async with repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            snapshot = await read_rebuild_snapshot(cur, org_id="local")
            await cur.execute("select status from business_source_contract_rebuilds")
            status = (await cur.fetchone())["status"]
            await cur.execute("select revision from business_revisions where entity_key=%s", (recovery.ENTITY_KEY,))
            revision = (await cur.fetchone())["revision"]
            await cur.execute("select revision,input_revision from business_dependency_revisions where scope_key='global'")
            dependency = await cur.fetchone()
            counts = {}
            for table in ("business_mutations", "business_compute_jobs", "business_change_events"):
                await cur.execute(f"select count(*) as count from {table}")
                counts[table] = (await cur.fetchone())["count"]
            return snapshot, status, revision, dependency, counts


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_replacement_advances_editable_tokens_before_recovery(postgres_dsn):
    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="user-1", role="admin")
        sessions = PostgresSessionChecker(postgres_dsn, connection_pool=repo._pool)
        try:
            await prepare(repo, user)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select entity_key,revision from business_revisions "
                                      "where entity_key=any(%s::text[])", ([
                                          "contract_row_override:manual",
                                          "contract_vendor_resolution_override:old",
                                          "custom_cell_value:contract_ledger:old:recognized_vendor_id",
                                      ],))
                    tokens = {row["entity_key"]: row["revision"] for row in await cur.fetchall()}
                    assert len(tokens) == 3 and all(revision > 7 for revision in tokens.values())
            app = app_with_repository(repo, auth=Auth(user), sessions=sessions)
            before = await database_state(repo)
            response = await request(app, path="/mutations",
                headers={**HEADERS, "Idempotency-Key": "stale-after-replacement"}, body={
                    "operation": "upsert", "entity_type": "contract_vendor_resolution_override",
                    "entity_id": "old", "base_revision": 7,
                    "expected_revision": 7, "revision_scope": "row", "client_mutation_id": "stale-after-replacement",
                    "payload": {"contract_id": "old", "project_ids": ["S0047"],
                                "field_key": "recognized_vendor_name", "new_value": "Supplier"},
                })
            assert response.status_code == 409 and "revision_conflict" in response.text, response.text
            assert await database_state(repo) == before
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("mode", ["success", "new_manual_input", "event_failure", "revoked_before_commit"])
def test_real_authenticated_recovery_atomic_readback_and_retry(postgres_dsn, monkeypatch, mode):
    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="user-1", role="admin")
        sessions = PostgresSessionChecker(postgres_dsn, connection_pool=repo._pool)
        try:
            rebuild_id = await prepare(repo, user)
            app = app_with_repository(repo, auth=Auth(user), sessions=sessions)
            path = f"/imports/contracts/rebuilds/{rebuild_id}"
            if mode == "new_manual_input":
                async with repo._pool.connection() as conn:
                    await conn.execute("update cloud_contract_row_overrides set revision=revision+1,"
                                       "contract_ids_json='[]' where row_id='manual'")
            elif mode == "event_failure":
                async def event_failure(*args, **kwargs):
                    raise RuntimeError("private transaction detail")
                monkeypatch.setattr(recovery, "_append_change_event", event_failure)
            elif mode == "revoked_before_commit":
                original_queue = recovery.queue_source_contract_projection_jobs

                async def revoke_after_queue(*args, **kwargs):
                    result = await original_queue(*args, **kwargs)
                    # Independent committed administrator revocation must be
                    # observed by the final real PostgresSessionChecker read.
                    await sessions.end_session(user=user, session_id="session-1")
                    return result

                monkeypatch.setattr(recovery, "queue_source_contract_projection_jobs", revoke_after_queue)
            before = await database_state(repo)
            response = await request(app, path=path + "/restore", headers=HEADERS, body={"base_revision": 7})
            if mode != "success":
                assert response.status_code == {"new_manual_input": 409, "event_failure": 503,
                                                "revoked_before_commit": 401}[mode], response.text
                assert await database_state(repo) == before
                assert "private transaction detail" not in response.text
                return
            assert response.status_code == 200, response.text
            first = response.json()
            assert first["status"] == "restored" and first["revision"] == 8
            assert first["requires_reprojection"] and first["queued_job_count"] == 5
            assert first["event_sequence"] > 0 and first["replayed"] is False
            committed = await database_state(repo)
            assert committed[1:3] == ("restored", 8)
            active = [r for r in committed[0]["cloud_contract_ledger"] if not r["is_deleted"]]
            assert len(active) == 1 and active[0]["id"] == "old" and active[0]["contract_amount"] == 999
            old_revision = next(r["revision"] for r in before[0]["cloud_contract_ledger"] if r["id"] == "old")
            assert active[0]["revision"] > old_revision
            assert committed[4] == {"business_mutations": 1, "business_compute_jobs": 5,
                                    "business_change_events": 1}
            duplicate = await request(app, path=path + "/restore", headers=HEADERS, body={"base_revision": 7})
            assert duplicate.status_code == 200 and duplicate.json() == {**first, "replayed": True}
            assert await database_state(repo) == committed
            status = await request(app, "GET", path=path, headers=HEADERS)
            assert status.status_code == 200 and status.json()["recovery"]["audit_id"] == first["audit_id"]
            assert status.json()["projection_status_counts"] == {"queued": 5}
            assert status.headers["cache-control"] == "no-store"
            serialized = json.dumps(status.json())
            assert not any(value in serialized for value in ("Private old work", "before_snapshot", "after_snapshot", "contract_ids_json"))
            conflict = await request(app, path=path + "/restore", headers=HEADERS, body={"base_revision": 8})
            assert conflict.status_code == 409 and "idempotency_conflict" in conflict.text
            newer = {**HEADERS, "Idempotency-Key": "do-not-repeat-restore"}
            already = await request(app, path=path + "/restore", headers=newer, body={"base_revision": 8})
            assert already.status_code == 409 and "not_applied" in already.text
            assert await database_state(repo) == committed
            stale_edit = await request(app, path="/mutations",
                headers={**HEADERS, "Idempotency-Key": "stale-retained-editor"}, body={
                    "operation": "upsert", "entity_type": "contract_vendor_resolution_override",
                    "entity_id": "old", "base_revision": 7,
                    "expected_revision": 7, "revision_scope": "row", "client_mutation_id": "stale-retained-editor",
                    "payload": {"contract_id": "old", "project_ids": ["S0047"],
                                "field_key": "recognized_vendor_name", "new_value": "Supplier"},
                })
            assert stale_edit.status_code == 409 and "revision_conflict" in stale_edit.text, stale_edit.text
            assert await database_state(repo) == committed
            async with repo._pool.connection() as conn:
                await conn.execute("update cloud_contract_row_overrides set revision=revision+1,"
                                   "contract_ids_json='[]' where row_id='manual'")
            changed = await database_state(repo)
            replay = await request(app, path=path + "/restore", headers=HEADERS, body={"base_revision": 7})
            assert replay.status_code == 200 and replay.json()["audit_id"] == first["audit_id"]
            assert await database_state(repo) == changed
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select actor_session_id,user_id,payload from business_mutations")
                    audit = await cur.fetchone()
                    assert audit["actor_session_id"] == "session-1" and audit["user_id"] == "user-1"
                    assert audit["payload"] == {"protocol": recovery.PROTOCOL, "rebuild_id": rebuild_id}
                    await cur.execute("select authoritative_result from business_change_events")
                    event = (await cur.fetchone())["authoritative_result"]
                    assert event["invalidation"] == {"global": True, "project_ids": []}
                    await cur.execute("select value from cloud_custom_cell_values where view_key='unrelated'")
                    assert (await cur.fetchone())["value"] == "Keep unrelated"
                    await cur.execute("select entity_key,revision from business_revisions "
                                      "where entity_key=any(%s::text[])", ([
                        "contract_row_override:manual", "contract_vendor_resolution_override:old",
                        "custom_cell_value:contract_ledger:old:recognized_vendor_id"],))
                    tokens = await cur.fetchall()
                    assert len(tokens) == 3 and all(row["revision"] > 7 for row in tokens)
        finally:
            await repo._pool.close()

    _run_async(work())


@pytest.mark.parametrize("import_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("revoked_before_commit", [False, True, "postclaim_scope", "postclaim_owner", "business_error", "failure_window"])
def test_normal_replacement_receipt_job_entry(import_dsn, monkeypatch, revoked_before_commit):
    """Real preview/confirm and executor; fixture identity/capture are not live qualification."""
    from decimal import Decimal

    import httpx

    from business_api import compute_projection_jobs as jobs
    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.flow_leaf_projection import _insert_leaf_rows
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.models import ComputeJobStartRequest
    from costflow.schema import record_id_for_key
    from tests.test_contract_projection_protection import leaf
    from tests.test_projection_project_concurrency_postgres import _queue_job
    from tests.test_source_contract_import import manifest
    from tests.test_source_flow_evidence import payment_source

    async def verified(parsed):
        return parsed.rows

    postgres_dsn = import_dsn
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verified)

    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="user-1", role="admin")
        sessions = PostgresSessionChecker(postgres_dsn, connection_pool=repo._pool)
        auth = Auth(user)
        source = payment_source()
        manual_key = "speed:manual"
        manual_id = record_id_for_key(manual_key)
        protected_tables = ("source_transactions", "split_rows", "cell_state", "cloud_budget_rows",
                            "cloud_budget_import_batches", "cloud_project_budget_versions", "cloud_project_budget_tabs")

        async def protected(conn):
            values = {}
            for table in protected_tables:
                values[table] = await (await conn.execute(f"select to_jsonb(t) as value from {table} t order by to_jsonb(t)::text")).fetchall()
            values["custom"] = await (await conn.execute("select to_jsonb(t) as value from cloud_custom_cell_values t where view_key<>'contract_ledger' order by to_jsonb(t)::text")).fetchall()
            return values

        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local','S0047','S0047','975 Berry Ave')")
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','S0047','yes')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) values('local','06-11-0030','Framing',3,0)")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','V1','Contract Supplier'),('local','V2','Supplier')")
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,amount,payee,raw_json) values(%s,%s,%s,%s,%s,%s,%s::jsonb)",
                    tuple(source[k] for k in ("record_key", "source_key", "source_record_id", "request_no", "amount", "payee")) + (json.dumps(source["raw_json"]),))
                await conn.execute("insert into source_transactions(record_key,source_key,request_no,amount,payee,flow_type,status,raw_json) values(%s,'speed_lark','manual','1755.29','Supplier','Speed Lark','Approved','{}')", (manual_key,))
                await conn.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                    project_name,recognized_project_id,recognized_project_name,recognized_project_state,
                    recognized_cost_code,recognized_cost_code_state,split_amount,is_user_modified,leaf_overrides_json)
                    values('local','manual-raw',%s,%s,3,1,'345 Morse','','345 Morse','user',
                        '06-11-0030','user',1755.29,1,'{"split_amount":"1755.29","attributed_contract":""}')""", (manual_id, manual_key))
                for rid in (manual_id, record_id_for_key(source["record_key"])):
                    await conn.execute('''insert into cell_state(record_id,"column",value,is_user_modified,updated_at) values(%s,'include_in_dynamic','yes',1,0)''', (rid,))
                async with conn.cursor() as cur:
                    await _insert_leaf_rows(cur, [leaf(record_key=manual_key, record_id=manual_id, row_id="manual-raw",
                        project_name="345 Morse", recognized_project_name="345 Morse", recognized_project_id="",
                        recognized_project_state="user", recognized_cost_code="06-11-0030",
                        recognized_cost_code_state="user", split_amount=1755.29)])
                await conn.execute("insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value) values('local','flow','manual-raw','note','preserve')")
                await _queue_job(conn, "retained-queued-job", ["S0047"], status="queued", request_scope={"retained": True})
                await conn.execute("update business_compute_jobs set not_before=now()+interval '1 day' where job_id='retained-queued-job'")
                old_job = await (await conn.execute("select * from business_compute_jobs where job_id='retained-queued-job'")).fetchone()
                await conn.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,contract_amount) "
                                   "values('local','replacement-old','project-1','Old',999)")
                await conn.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,split_amount) "
                                   "values('local','replacement-old-line','replacement-old','project-1',999)")
                async with conn.cursor() as cur:
                    before = await read_rebuild_snapshot(cur, org_id="local")
            fingerprint = await repo.queue_compute_job(ComputeJobStartRequest(job_type="fingerprint_source_rows", idempotency_key="replacement-fingerprint"),
                user=user, operation_id="replacement-fingerprint", diagnostics_id="replacement-fingerprint")
            async with repo._pool.connection() as conn:
                done = await jobs.run_compute_projection_jobs(conn, max_jobs=1, target_job_id=fingerprint.job_id)
                assert done.completed == 1 and done.failed == 0, done.model_dump()
            async with repo._pool.connection() as conn:
                protected_before = await protected(conn)
            payload = manifest()
            payload["capture"]["records"][0]["fields"]["vendor"] = "Contract Supplier"
            payload.update(mode="replace_all_recoverable", operation_scope="organization",
                           expected_ledger_hash=ledger_snapshot_hash(before))
            store = PostgresImportLifecycleStore(postgres_dsn, connection_pool=repo._pool)
            app = create_app(Settings(supabase_anon_key="test"), repository=repo,
                             auth_backend=auth, session_checker=sessions, import_lifecycle_store=store)
            headers = {**HEADERS, "Idempotency-Key": "ordinary-replacement",
                       "X-CostFlow-Org-Id": "local", "X-CostFlow-Import-Type": "contract_ledger",
                       "X-CostFlow-Filename": "source.json", "X-CostFlow-Base-Revision": "0"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
                preview = await client.post("/imports/files", headers=headers, content=json.dumps(payload).encode())
                assert preview.status_code == 200, preview.text
                preview = preview.json()
                report = preview["report"]
                assert report["import_mode"] == "replace_all_recoverable"
                binding = report["source_contract_replacement"]
                assert binding["operation_scope"] == "organization"
                assert binding["expected_ledger_hash"] == payload["expected_ledger_hash"]
                confirm_path = "/imports/files/" + preview["run_id"] + "/confirm"
                confirm_body = {"base_revision": 0, "preview_token": preview["preview_token"]}
                missing_scope = await client.post(confirm_path, headers=headers, json=confirm_body)
                assert missing_scope.status_code == 409
                assert missing_scope.json()["message"] == "source_contract_organization_replacement_ack_required"
                confirmed = await client.post(confirm_path, headers=headers,
                    json={**confirm_body, "source_contract_replacement": binding})
                assert confirmed.status_code == 200, confirmed.text
                saved = await store.load(preview["run_id"], org_id="local", user_id=user.user_id)
                result = saved["result"]
                async with repo._pool.connection() as conn:
                    journal = await (await conn.execute("select rebuild_id,status from business_source_contract_rebuilds")).fetchone()
                    assert journal["status"] == "applied"
                    assert (await (await conn.execute("select is_deleted from cloud_contract_ledger where id='replacement-old'")).fetchone())["is_deleted"]
                    assert (await (await conn.execute("select is_deleted from cloud_contract_ledger_lines where id='replacement-old-line'")).fetchone())["is_deleted"]
                target = next(j for j in result["queued_jobs"] if j["job_type"] == "recalculate_contract_rollups")
                path = "/imports/contracts/rebuilds/" + journal["rebuild_id"] + "/jobs/run-once"
                foreign = await client.post(path, headers=headers, json={"run_id": preview["run_id"], "job_id": "foreign"})
                assert foreign.status_code == 409
                ordered = sorted(result["queued_jobs"], key=lambda row: (
                    jobs.compute_job_dependency_rank(row["job_type"]), row.get("not_before", ""),
                    row.get("created_at", ""), row["job_id"]))
                for prerequisite in ordered:
                    if jobs.compute_job_dependency_rank(prerequisite["job_type"]) >= jobs.compute_job_dependency_rank(target["job_type"]):
                        continue
                    done = await client.post(path, headers=headers, json={"run_id": preview["run_id"], "job_id": prerequisite["job_id"]})
                    assert done.status_code == 200 and done.json()["status"] == "succeeded", done.text
                # Alter identity after the initial read but before the claim-authorizer.
                # These are explicit fixture mutations, never a product repair path.
                real_load = PostgresImportLifecycleStore.load
                for tamper in ("scheduled", "owner"):
                    reads = 0
                    async with repo._pool.connection() as conn:
                        original_job = await (await conn.execute("select * from business_compute_jobs where job_id=%s", (target["job_id"],))).fetchone()

                    async def changed_load(store_self, *args, tamper=tamper, **kwargs):
                        nonlocal reads
                        reads += 1
                        if reads == 2:
                            async with repo._pool.connection() as external:
                                if tamper == "scheduled":
                                    await external.execute("update business_compute_jobs set request_scope=request_scope || jsonb_build_object('source_schedule_import',jsonb_build_object()) where job_id=%s", (target["job_id"],))
                                else:
                                    await external.execute("update business_compute_jobs set operation_id='foreign-operation' where job_id=%s", (target["job_id"],))
                        return await real_load(store_self, *args, **kwargs)

                    with monkeypatch.context() as patch:
                        patch.setattr(PostgresImportLifecycleStore, "load", changed_load)
                        denied = await client.post(path, headers=headers, json={"run_id": preview["run_id"], "job_id": target["job_id"]})
                    assert denied.status_code == 409, denied.text
                    async with repo._pool.connection() as conn:
                        changed = await (await conn.execute("select * from business_compute_jobs where job_id=%s", (target["job_id"],))).fetchone()
                        for field in ("attempts", "status", "lease_token", "started_at"):
                            assert changed[field] == original_job[field]
                        from psycopg.types.json import Jsonb
                        await conn.execute("update business_compute_jobs set request_scope=%s,operation_id=%s where job_id=%s",
                            (Jsonb(original_job["request_scope"]), original_job["operation_id"], target["job_id"]))
                failure_window_checked = []
                if revoked_before_commit == "failure_window":
                    original_fail = jobs.fail_flow_job

                    async def concurrent_failure(cur, job, error, **kwargs):
                        # This hook runs after failure authorization, immediately
                        # before its write: another connection must not change identity.
                        import psycopg
                        for column in ("operation_id", "request_scope"):
                            async with repo._pool.connection() as other:
                                await other.execute("set local lock_timeout='100ms'")
                                with pytest.raises(psycopg.errors.LockNotAvailable):
                                    if column == "operation_id":
                                        await other.execute("update business_compute_jobs set operation_id='failure-window-foreign' where job_id=%s", (job["job_id"],))
                                    else:
                                        await other.execute("update business_compute_jobs set request_scope=request_scope || jsonb_build_object('source_schedule_import',jsonb_build_object()) where job_id=%s", (job["job_id"],))
                                await other.rollback()
                            failure_window_checked.append(column)
                        return await original_fail(cur, job, error, **kwargs)

                    monkeypatch.setattr(jobs, "fail_flow_job", concurrent_failure)
                claimed_state = {}
                if revoked_before_commit in {"postclaim_scope", "postclaim_owner"}:
                    original_checkpoint = jobs.checkpoint_job

                    async def changed_checkpoint(job, **kwargs):
                        if job["job_id"] == target["job_id"] and kwargs.get("stage") == "executing":
                            async with repo._pool.connection() as external:
                                claimed_state.update(await (await external.execute("select * from business_compute_jobs where job_id=%s", (target["job_id"],))).fetchone())
                                if revoked_before_commit == "postclaim_scope":
                                    await external.execute("update business_compute_jobs set request_scope=request_scope || jsonb_build_object('source_schedule_import',jsonb_build_object()) where job_id=%s", (target["job_id"],))
                                else:
                                    await external.execute("update business_compute_jobs set operation_id='postclaim-foreign' where job_id=%s", (target["job_id"],))
                            raise RuntimeError("fixture postclaim identity drift")
                        return await original_checkpoint(job, **kwargs)

                    monkeypatch.setattr(jobs, "checkpoint_job", changed_checkpoint)
                elif revoked_before_commit:
                    original = jobs.PERSISTED_OUTPUT_HANDLERS[target["job_type"]]

                    async def revoke(cur, job):
                        output = await original(cur, job)
                        if revoked_before_commit in {"business_error", "failure_window"}:
                            raise RuntimeError("fixture ordinary business error")
                        auth.user = user.model_copy(update={"role": "guest"})
                        return output

                    monkeypatch.setitem(jobs.PERSISTED_OUTPUT_HANDLERS, target["job_type"], revoke)
                async with repo._pool.connection() as conn:
                    before_outputs = await (await conn.execute("select * from business_contract_rollup_outputs order by output_revision")).fetchall()
                response = await client.post(path, headers=headers, json={"run_id": preview["run_id"], "job_id": target["job_id"]})
                if revoked_before_commit:
                    async with repo._pool.connection() as conn:
                        assert await (await conn.execute("select * from business_contract_rollup_outputs order by output_revision")).fetchall() == before_outputs
                    assert response.status_code != 200 or response.json()["status"] != "succeeded"
                    async with repo._pool.connection() as conn:
                        failed_job = await (await conn.execute("select * from business_compute_jobs where job_id=%s", (target["job_id"],))).fetchone()
                        assert failed_job["attempts"] == 1
                        if claimed_state:
                            for field in ("status", "lease_token", "attempts", "progress_stage", "last_error"):
                                assert failed_job[field] == claimed_state[field]
                        elif revoked_before_commit in {"business_error", "failure_window"}:
                            assert failed_job["status"] == "failed"
                            if revoked_before_commit == "failure_window":
                                assert failure_window_checked == ["operation_id", "request_scope"]
                                assert failed_job["operation_id"] == result["operation_id"]
                                assert "source_schedule_import" not in failed_job["request_scope"]
                else:
                    assert response.status_code == 200, response.text
                    assert response.json()["status"] == "succeeded", response.text
                    repeated = await client.post(path, headers=headers, json={"run_id": preview["run_id"], "job_id": target["job_id"]})
                    assert repeated.json()["already_completed"] is True
                    for terminal in ordered:
                        if jobs.compute_job_dependency_rank(terminal["job_type"]) <= jobs.compute_job_dependency_rank(target["job_type"]):
                            continue
                        done = await client.post(path, headers=headers, json={"run_id": preview["run_id"], "job_id": terminal["job_id"]})
                        assert done.status_code == 200 and done.json()["status"] == "succeeded", done.text
                    async with repo._pool.connection() as conn:
                        assert (await (await conn.execute("select count(*) as n from business_project_rollup_outputs")).fetchone())["n"] > 0
                        published = await (await conn.execute("select project_id from business_project_financial_snapshot_read where output_revision=(select max(output_revision) from business_project_rollup_outputs)")).fetchall()
                        assert {"S0047", "raw:345 Morse"} <= {row["project_id"] for row in published}
                        terminal_states = await (await conn.execute("select status from business_compute_jobs where audit_id=%s", (result["audit_id"],))).fetchall()
                        assert len(terminal_states) == len(result["queued_jobs"])
                        assert all(row["status"] == "succeeded" for row in terminal_states)
                        active_contract = await (await conn.execute("select id,contract_amount,raw_json "
                            "from cloud_contract_ledger where project_id='S0047' and coalesce(is_deleted,0)=0")).fetchall()
                        assert len(active_contract) == 1 and Decimal(str(active_contract[0]["contract_amount"])) == 100
                        packet = json.loads(active_contract[0]["raw_json"])["_source_contract"]
                        assert packet["raw_record"] == payload["capture"]["records"][0]
                        automatic = await (await conn.execute("select leaf.recognized_cost_code,leaf.split_amount,"
                            "a.contract_ids_json from business_flow_projection_leaf_rows leaf "
                            "join business_contract_attribution_rows a on a.org_id=leaf.org_id and a.row_id=leaf.row_id "
                            "where leaf.record_key=%s", (source["record_key"],))).fetchall()
                        assert len(automatic) == 1
                        assert automatic[0]["recognized_cost_code"] == "06-11-0030"
                        assert Decimal(str(automatic[0]["split_amount"])) == 100
                        assert json.loads(automatic[0]["contract_ids_json"]) == [active_contract[0]["id"]]
                        financial = await (await conn.execute("select project_id,values from business_project_financial_snapshot_read "
                            "where output_revision=(select max(output_revision) from business_project_rollup_outputs) "
                            "and project_id=any(%s::text[])", (["S0047", "raw:345 Morse"],))).fetchall()
                        assert {row["project_id"]: Decimal(str(row["values"]["summary_incurred_cost"]))
                                for row in financial} == {"S0047": Decimal(100), "raw:345 Morse": Decimal("1755.29")}
                async with repo._pool.connection() as conn:
                    assert await protected(conn) == protected_before
                    assert await (await conn.execute("select * from business_compute_jobs where job_id='retained-queued-job'")).fetchone() == old_job
                    manual = await (await conn.execute("select * from split_rows where row_id='manual-raw'")).fetchone()
                    assert manual["project_name"] == "345 Morse" and manual["recognized_project_id"] == ""
                    assert manual["recognized_cost_code"] == "06-11-0030" and str(manual["split_amount"]) == "1755.29"
                    assert json.loads(manual["leaf_overrides_json"])["attributed_contract"] == ""
                    displayed = await (await conn.execute("select leaf.project_name,leaf.recognized_project_id,"
                        "leaf.recognized_project_state,leaf.recognized_cost_code,leaf.recognized_cost_code_state,"
                        "leaf.split_amount,a.contract_ids_json from business_flow_projection_leaf_rows leaf "
                        "left join business_contract_attribution_rows a on a.org_id=leaf.org_id and a.row_id=leaf.row_id "
                        "where leaf.row_id='manual-raw'")).fetchone()
                    assert displayed["project_name"] == "345 Morse" and displayed["recognized_project_id"] == ""
                    assert displayed["recognized_project_state"] == displayed["recognized_cost_code_state"] == "user"
                    assert displayed["recognized_cost_code"] == "06-11-0030"
                    assert Decimal(str(displayed["split_amount"])) == Decimal("1755.29")
                    assert json.loads(displayed["contract_ids_json"] or "[]") == []
        finally:
            await repo._pool.close()

    _run_async(work())
