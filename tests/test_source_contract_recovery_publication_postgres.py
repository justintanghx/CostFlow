"""Authenticated contract recovery must finish normal financial publication."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from business_api import source_contract_recovery as recovery
from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.file_imports import apply_business_file_import
from business_api.impact import ImpactGraph
from business_api.models import ComputeJobStartRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.sessions import PostgresSessionChecker
from business_api.source_contract_rebuild import ledger_snapshot_hash, read_rebuild_snapshot
from costflow.schema import record_id_for_key
from costflow.services.project_fact_views import build_project_view_native
from costflow.services.project_facts import project_facts_content_hash
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _show_fixture_projects_in_cost_summary
from tests.test_source_contract_import import manifest, parse
from tests.test_source_contract_recovery_entry import Auth, app_with_repository, request
from tests.test_source_contract_recovery_entry_postgres import HEADERS
from tests.test_source_flow_evidence import payment_source

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
@pytest.mark.parametrize("later_manual_edit", [False, True])
def test_authenticated_restore_reprojects_financials_without_overwriting_later_edit(
    postgres_dsn, monkeypatch, later_manual_edit
):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")

    async def verified_capture(parsed):
        # Synthetic official capture fixture. Production freshness is a separate gate.
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verified_capture)

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="user-1", role="super_admin")
        sessions = PostgresSessionChecker(postgres_dsn, connection_pool=repo._pool)
        source = payment_source()
        data = manifest()
        data["capture"]["records"][0]["fields"]["vendor"] = "Contract Supplier"
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) "
                                   "values('local','S0047','S0047','975 Berry Ave')")
                await _show_fixture_projects_in_cost_summary(conn)
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                   "values('local','V1','Contract Supplier')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                   "values('local','06-11-0030','Framing',3)")
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,request_no,"
                                   "amount,payee,flow_type,status,raw_json) values(%s,%s,%s,%s,%s,%s,'Payment','Completed',%s::jsonb)",
                                   tuple(source[k] for k in ("record_key", "source_key", "source_record_id",
                                         "request_no", "amount", "payee")) + (json.dumps(source["raw_json"]),))
                await conn.execute('insert into cell_state(record_id,"column",value,is_user_modified,updated_at) '
                                   "values(%s,'include_in_dynamic','yes',1,0),(%s,'amount','70',1,0)",
                                   (record_id_for_key(source["record_key"]),) * 2)

            async def finish(job_ids):
                for job_id in job_ids:
                    async with repo._pool.connection() as conn:
                        done = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job_id)
                    assert done.completed == 1 and done.failed == 0, done.model_dump_json()

            fingerprint = await repo.queue_compute_job(ComputeJobStartRequest(
                job_type="fingerprint_source_rows", source_key="payment_lark", idempotency_key="recovery:fingerprint"),
                user=user, operation_id="recovery:fingerprint", diagnostics_id="recovery:fingerprint")
            await finish([fingerprint.job_id])

            async def import_and_publish(parsed, operation):
                async with repo._pool.connection() as conn:
                    row = await (await conn.execute("select revision from business_revisions where entity_key=%s",
                                                   (recovery.ENTITY_KEY,))).fetchone()
                response = await apply_business_file_import(repo, parsed, user=user,
                    impact=ImpactGraph().resolve("import", "contract_ledger"), operation_id=operation,
                    diagnostics_id=operation, actor_session_id="session-1",
                    base_revision=row["revision"] if row else 0)
                await finish([job["job_id"] for job in response["queued_jobs"]])

            async def financial():
                def read():
                    provider = PostgresReadModelProvider(postgres_dsn)
                    try:
                        packet, digest, _, _ = provider.project_runtime_snapshot(
                            project_id="S0047", view_key="project_facts", metadata_only=False)
                        assert project_facts_content_hash(packet) == digest
                        view = build_project_view_native(packet, "cost_summary", expected_hash=digest,
                            expected_org_id="local", expected_project_id="S0047")
                        return view["financial_contract"]["metrics"]
                    finally:
                        provider.close()
                first, second = await asyncio.to_thread(read), await asyncio.to_thread(read)
                assert first == second
                return first

            await import_and_publish(parse(data), "recovery:baseline")
            baseline = await financial()
            assert baseline["incurred_cost"] == 100 and baseline["paid_amount"] == 70
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select row_id from business_flow_projection_leaf_rows where is_leaf")
                    leaves = await cur.fetchall()
                    assert len(leaves) == 1
                    await cur.execute("select id from cloud_contract_ledger where coalesce(is_deleted,0)=0")
                    contract = (await cur.fetchone())["id"]
                    await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                      "values('local',%s,%s,'{}')", (leaves[0]["row_id"], json.dumps([contract])))
                    original = await read_rebuild_snapshot(cur, org_id="local")
                    await cur.execute("select to_jsonb(c) as value from cell_state c order by record_id,\"column\"")
                    manual_before = await cur.fetchall()

            changed = deepcopy(data)
            changed["capture"]["records"][0]["fields"]["final"] = 200
            parsed = parse(changed)
            await import_and_publish(replace(parsed, source_metadata={**parsed.source_metadata,
                "mode": "replace_all_recoverable", "operation_scope": "organization",
                "expected_ledger_hash": ledger_snapshot_hash(original)}),
                "recovery:replacement")
            replacement = await financial()
            assert replacement["incurred_cost"] == 200 and replacement["paid_amount"] == 70
            async with repo._pool.connection() as conn:
                rebuild = (await (await conn.execute("select rebuild_id from business_source_contract_rebuilds")).fetchone())["rebuild_id"]
                revision = (await (await conn.execute("select revision from business_revisions where entity_key=%s",
                                                     (recovery.ENTITY_KEY,))).fetchone())["revision"]
            if later_manual_edit:
                # A separate pooled connection commits a real later business decision.
                async with repo._pool.connection() as conn:
                    await conn.execute("update cloud_contract_row_overrides set contract_ids_json='[]',revision=revision+1 "
                                       "where row_id=%s", (leaves[0]["row_id"],))
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    before_restore = await read_rebuild_snapshot(cur, org_id="local")
            app = app_with_repository(repo, auth=Auth(user), sessions=sessions)
            path = f"/imports/contracts/rebuilds/{rebuild}"
            headers = {**HEADERS, "Idempotency-Key": "recovery:restore-publication"}
            response = await request(app, path=path + "/restore", headers=headers, body={"base_revision": revision})
            if later_manual_edit:
                assert response.status_code == 409 and "inputs_changed_no_overwrite" in response.text, response.text
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        assert await read_rebuild_snapshot(cur, org_id="local") == before_restore
                assert await financial() == replacement
                return
            assert response.status_code == 200, response.text
            receipt = response.json()
            async with repo._pool.connection() as conn:
                jobs = await (await conn.execute("select job_id from business_compute_jobs where audit_id=%s "
                                                "order by created_at,job_id", (receipt["audit_id"],))).fetchall()
            assert len(jobs) == receipt["queued_job_count"] == 5
            # Select in dependency order rather than UUID order from the receipt.
            async with repo._pool.connection() as conn:
                ordered = await (await conn.execute("select job_id from business_compute_jobs where audit_id=%s "
                    "order by case job_type when 'rebuild_split_rows' then 1 when 'rebuild_vendor_resolution' then 2 "
                    "when 'recalculate_contract_rollups' then 3 when 'recalculate_supplier_rollups' then 4 "
                    "when 'recalculate_project_rollups' then 5 else 6 end", (receipt["audit_id"],))).fetchall()
            await finish([job["job_id"] for job in ordered])
            assert await financial() == baseline
            status = await request(app, "GET", path=path, headers=headers)
            assert status.status_code == 200 and status.json()["projection_status_counts"] == {"succeeded": 5}
            replay = await request(app, path=path + "/restore", headers=headers, body={"base_revision": revision})
            assert replay.status_code == 200 and replay.json()["replayed"] is True
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    restored = await read_rebuild_snapshot(cur, org_id="local")
                    # Recovery deliberately advances edit tokens and timestamps.
                    volatile = {"revision", "content_hash", "updated_at"}
                    for table, rows in original.items():
                        assert len(restored[table]) == len(rows)
                        for old, current in zip(rows, restored[table], strict=True):
                            assert {k: v for k, v in current.items() if k not in volatile} == {
                                k: v for k, v in old.items() if k not in volatile}
                            assert current["revision"] > old["revision"]
                    await cur.execute("select amount,raw_json from source_transactions where record_key=%s", (source["record_key"],))
                    saved_source = await cur.fetchone()
                    assert saved_source["amount"] == source["amount"] and saved_source["raw_json"] == source["raw_json"]
                    await cur.execute("select to_jsonb(c) as value from cell_state c order by record_id,\"column\"")
                    assert await cur.fetchall() == manual_before
                    await cur.execute("select status from business_compute_jobs")
                    assert all(row["status"] == "succeeded" for row in await cur.fetchall())
        finally:
            await repo._pool.close()

    _run_async(scenario())
