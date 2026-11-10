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
from tests.test_source_contract_import import parse
from tests.test_source_contract_recovery_entry import Auth, app_with_repository, request

postgres_dsn = _postgres_dsn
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
            metadata = {**parsed.source_metadata, "mode": "replace_all_recoverable",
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
