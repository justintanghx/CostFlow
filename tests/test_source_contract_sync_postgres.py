"""Isolated PostgreSQL scheduling/import acceptance, with no provider/network calls."""

import asyncio
import hashlib
import json
import os
from datetime import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from business_api.api_source_nightly_schedule import ApiSourceNightlySchedule
from business_api.api_source_nightly_worker import ApiSourceNightlyWorker, _receipt
from business_api.impact import ImpactGraph
from business_api.import_lifecycle import PostgresImportLifecycleStore
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.secure_file_imports import SecureImportService
from business_api.source_contract_authorization import SOURCE_ID, source_binding
from business_api.source_contract_sync import SourceContractImportAdapter
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_master_edit_history_postgres import _commit
from tests.test_source_contract_import import manifest
from tests.test_source_contract_sync import GATES

postgres_dsn = _postgres_dsn
USER = UserContext(user_id="isolated-schedule-configurer", role="super_admin")


@pytest.fixture
def gates(monkeypatch):
    for name in GATES:
        monkeypatch.setenv(name, "1")


@pytest.fixture
def import_dsn(postgres_dsn):
    """Install the original durable-import DDL omitted by the projection fixture."""
    from psycopg import Connection, conninfo, sql

    from tests.test_business_api_postgres_roundtrip import _SHADOW_SCHEMA_RE

    with Connection.connect(postgres_dsn) as connection:
        schema = connection.execute("select current_schema()").fetchone()[0]
    assert _SHADOW_SCHEMA_RE.fullmatch(schema), "only the isolated fixture schema may be initialized"
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
                                     options=f"-c search_path={schema}")
    with Connection.connect(admin_dsn) as admin:
        for name in ("020_secure_file_import_runs.sql", "023_import_lifecycle.sql", "024_import_lifecycle_payload.sql"):
            admin.execute(Path("business_api/sql", name).read_text(encoding="utf-8")
                          .replace("public.", f'"{schema}".'))
        admin.execute(sql.SQL("grant select,insert,update on {}.file_import_runs to costflow_business")
                      .format(sql.Identifier(schema)))
    return postgres_dsn


async def setup(dsn):
    repo = PostgresBusinessRepository(dsn)
    identity = {"user": USER}

    async def current_actor(user_id):
        return identity["user"] if user_id == USER.user_id else None

    schedule = ApiSourceNightlySchedule(repo._pool, repository=repo, sfh_actor_resolver=current_actor)
    await schedule.configure(SOURCE_ID, user=USER, enabled=True, time_zone="UTC", local_time=time(2),
        expected_config_revision=0, bind_import_actor=True, actor_session_id="isolated-config-session")
    store = PostgresImportLifecycleStore(dsn, connection_pool=repo._pool)

    async def revision(request):
        return await repo.source_revision(source_kind="file_import", source_key=request.import_type)

    authorizer = schedule.require_backend_import_authorization
    service = SecureImportService(repository=repo, org_id="local", lifecycle_store=store,
        current_revision=revision, scheduled_authorizer=authorizer)
    app = SimpleNamespace(state=SimpleNamespace(repository=repo, secure_import_service=service,
        session_checker=None, impact_graph=ImpactGraph(),
        scheduled_original_import_authorizer=authorizer))
    adapter = SourceContractImportAdapter(app)
    worker = ApiSourceNightlyWorker(repo, user=None, source_id=SOURCE_ID, collector=adapter.collect,
        publisher=adapter.publish, schedule=schedule, actor_resolver=adapter.resolve_actor)
    return repo, schedule, store, service, adapter, worker, identity


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
def test_scheduled_sfh_upsert_retains_manual_authority_and_verified_conflict(postgres_dsn, import_dsn, gates, monkeypatch):
    data = manifest()
    first = data["capture"]["records"][0]
    unawarded = {"record_id": "recTwo", "fields": {**first["fields"], "scope": ["Other scope"], "awarded": False}}
    data["capture"]["records"].append(unawarded)
    data["capture"]["capture"].update(unique_count=2, provider_total=2, pages=[{"page": 1, "records": 2}])

    async def capture(source_id):
        assert source_id == SOURCE_ID
        payload = json.dumps(data, sort_keys=True).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}

    async def verify(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verify)

    async def scenario():
        repo, schedule, _store, _service, adapter, worker, _identity = await setup(postgres_dsn)
        provider = PostgresReadModelProvider(postgres_dsn)

        async def publish():
            await schedule.request_update(SOURCE_ID, str(uuid4()), user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            assert (await worker.run_once())["status"] == "published"
            return adapter.last_import_result

        async def ledger(conn):
            rows = await (await conn.execute("select * from cloud_contract_ledger order by id")).fetchall()
            return {json.loads(row["raw_json"])["_source_contract"]["source_identity"][-1]: row for row in rows}

        async def details(conn, cid):
            return await (await conn.execute(
                "select * from cloud_contract_ledger_lines where contract_id=%s order by id", (cid,),
            )).fetchall()

        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                                   "values('local','S0047','S0047','975 Berry Ave','{}')")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                                   "values('local','V1','V1','Supplier')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                                   "values('local','06-11-0030','Framing',3,0)")
            assert (await publish())["business_changed"] is True
            async with repo._pool.connection() as conn:
                initial = await ledger(conn)
                cid = initial["recOne"]["id"]
            await _commit(repo, USER, "contract_ledger", cid, revision=initial["recOne"]["revision"],
                          payload={"project_id": "S0047", "field_key": "award_status", "new_value": "未中标"})
            async with repo._pool.connection() as conn:
                await conn.execute("update cloud_contract_ledger set remark='Manual confirmation',revision=revision+1 where id=%s", (cid,))
                await conn.execute("update cloud_contract_ledger_lines set split_amount=90,revision=revision+1 where contract_id=%s", (cid,))
                await conn.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                   "values('local','paid-manual',%s,%s)",
                                   (json.dumps([cid]), json.dumps({"user_reviewed": True})))
                before = await ledger(conn)
                before_lines = await details(conn, cid)
                manual = await (await conn.execute("select * from cloud_contract_row_overrides where row_id='paid-manual'")).fetchone()
            first["fields"]["final"] = 150
            unawarded["fields"]["awarded"] = True
            snapshots = []
            for _ in range(2):
                result = await publish()
                assert result["business_changed"] is False and result["queued_jobs"] == []
                async with repo._pool.connection() as conn:
                    recorded = await ledger(conn)
                    snapshots.append(recorded)
                    after = recorded["recOne"]
                    assert (after["award_status"], after["remark"], after["contract_amount"]) == ("未中标", "Manual confirmation", 100)
                    assert await details(conn, cid) == before_lines
                    assert await (await conn.execute("select * from cloud_contract_row_overrides where row_id='paid-manual'")).fetchone() == manual
                    raw = json.loads(after["raw_json"])
                    assert raw["_source_contract"] == json.loads(before["recOne"]["raw_json"])["_source_contract"]
                    conflict = raw["_source_contract_upsert_review"]
                    assert set(conflict["reasons"]) == {"award_status", "remark", "manual_contract_lines", "manual_payment_assignment"}
                    assert conflict["incoming_source"]["source_contract"]["total_minor"] == 15000
                    blocked = json.loads(recorded["recTwo"]["raw_json"])
                    assert blocked["_source_contract"]["source_contract"]["awarded"] is False
                    assert blocked["_source_contract_upsert_review"]["reasons"] == ["source_award_requires_review"]
                    assert await details(conn, recorded["recTwo"]["id"]) == []
            assert snapshots[0] == snapshots[1]
            displayed = await asyncio.to_thread(provider.contract_ledger, project_ids=("S0047",))
            head = next(row for row in displayed["contracts"] if row["id"] == cid)
            assert head["effective_award_status"] == "lost"
            assert head["source_sync_review"] == {"reasons": conflict["reasons"]}
        finally:
            provider.close()
            await repo._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
def test_source_schedule_persistent_claim_competition_expiry_and_cancellation(postgres_dsn, import_dsn, gates):
    async def scenario():
        repo, schedule, _store, _service, _adapter, _worker, _identity = await setup(postgres_dsn)
        try:
            request_id = str(uuid4())
            first = await schedule.request_update(SOURCE_ID, request_id, user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            again = await schedule.request_update(SOURCE_ID, request_id, user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            assert first == again
            claims = await asyncio.gather(*(schedule.claim(SOURCE_ID, user=USER) for _ in range(2)))
            live = [claim for claim in claims if claim is not None]
            assert len(live) == 1 and live[0].run_id == request_id
            claim = live[0]
            await schedule.heartbeat(claim, user=USER)
            async with repo._pool.connection() as conn:
                await conn.execute("update business_api_source_schedule_slots set lease_until=clock_timestamp()-interval '1 second' "
                                   "where run_id=%s", (request_id,))
            with pytest.raises(ValueError, match="claim_expired"):
                await schedule.require_backend_import_authorization(SOURCE_ID, user=USER, claim=claim)
            resumed = await schedule.claim(SOURCE_ID, user=USER)
            assert resumed.run_id == request_id and resumed.generation == claim.generation + 1
            with pytest.raises(ValueError, match="stale_claim"):
                await schedule.heartbeat(claim, user=USER)
            status = await schedule.status(SOURCE_ID, user=USER)
            await schedule.configure(SOURCE_ID, user=USER, enabled=False, time_zone="UTC", local_time=time(2),
                expected_config_revision=status["config"]["config_revision"], bind_import_actor=True,
                actor_session_id="isolated-config-session")
            assert (await schedule.lookup_run(SOURCE_ID, request_id, user=USER))["state"] == "cancelled"
            assert await schedule.claim(SOURCE_ID, user=USER) is None
            with pytest.raises(ValueError, match="authorization_denied"):
                await schedule.require_backend_import_authorization(SOURCE_ID, user=USER, claim=resumed)
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("receipt_shape", ["current", "legacy-supplier-first", "interleaved-257", "contract-correction"])
def test_scheduled_sfh_upserts_commit_run_receipt_and_requeue_flow_jobs(
        postgres_dsn, import_dsn, gates, monkeypatch, receipt_shape):
    data = manifest()
    captured_count = []
    failures = []

    async def capture(source_id):
        assert source_id == SOURCE_ID
        captured_count.append(1)
        payload = json.dumps(data, sort_keys=True).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}

    async def verify(parsed):
        assert parsed.source_metadata["mode"] == "upsert"
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verify)
    monkeypatch.setattr("business_api.api_source_nightly_worker.persist_nightly_failure",
                        lambda exc, *args, **kwargs: failures.append((type(exc).__name__, str(exc))))
    if receipt_shape == "legacy-supplier-first":
        from business_api import source_contract_rebuild

        original_queue = source_contract_rebuild.queue_source_contract_projection_jobs
        legacy_order = ("rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_supplier_rollups",
                        "recalculate_contract_rollups", "recalculate_project_rollups")

        async def queue_legacy_receipt(*args, **kwargs):
            jobs = await original_queue(*args, **kwargs)
            # Persist an old-order receipt through the genuine import transaction;
            # recovery must never rewrite that receipt to make it consumable.
            return sorted(jobs, key=lambda job: legacy_order.index(job.job_type))

        monkeypatch.setattr(source_contract_rebuild, "queue_source_contract_projection_jobs", queue_legacy_receipt)
    elif receipt_shape == "interleaved-257":
        from business_api import file_imports

        original_queue = file_imports._queue_jobs
        queue_serial = 0

        def reverse_queue_uuid():
            nonlocal queue_serial
            queue_serial += 1
            return SimpleNamespace(hex=f"{(1 << 128) - queue_serial:032x}")

        async def queue_reverse_uuid(*args, **kwargs):
            # Replace only this module's dependency during its queue call, not
            # uuid.uuid4 globally or any run/audit/session identity generator.
            with monkeypatch.context() as queue_patch:
                queue_patch.setattr(file_imports, "uuid", SimpleNamespace(uuid4=reverse_queue_uuid))
                return await original_queue(*args, **kwargs)

        monkeypatch.setattr(file_imports, "_queue_jobs", queue_reverse_uuid)

    async def scenario():
        repo, schedule, store, _service, adapter, worker, _identity = await setup(postgres_dsn)
        try:
            manual_raw = json.dumps({"allocation_line_id": ""}, separators=(",", ":"))
            manual_query = ("select contract_ids_json,raw_json,revision,is_deleted "
                            "from cloud_contract_row_overrides where row_id='manual-clear'")
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                                   "values('local','S0047','S0047','975 Berry Ave','{}')")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                                   "values('local','V1','V1','Supplier')")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                                   "values('local','06-11-0030','Framing',3,0)")
                # Complete retained original input. No allocation/projection output is preseeded.
                await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,"
                                   "amount,flow_type,status,payee,sw_project_addr,sw_cost_code,raw_json) "
                                   "values('schedule-flow','ramp','schedule-payment','100','Ramp','Approved',"
                                   "'Supplier','975 Berry Ave','06-11-0030','{}')")
                await conn.execute("insert into source_transactions(record_key,source_key,amount,flow_type,status,"
                                   "payee,sw_project_addr,sw_cost_code,raw_json) values "
                                   "('other-project-flow','ramp','7','Ramp','Approved','Supplier','290 Other St','06-11-0030','{}'),"
                                   "('other-supplier-flow','ramp','8','Ramp','Approved','Different Supplier','975 Berry Ave','06-11-0030','{}')")
                if receipt_shape == "interleaved-257":
                    await conn.execute("insert into source_transactions(record_key,source_key,source_record_id,"
                        "amount,flow_type,status,payee,sw_project_addr,sw_cost_code,raw_json) "
                        "select 'schedule-extra-'||n,'ramp','schedule-extra-payment-'||n,'1','Ramp','Approved',"
                        "'Supplier','975 Berry Ave','06-11-0030','{}' from generate_series(1,256) n")
                await conn.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                   "values('local','manual-clear',%s,%s)", ("[]", manual_raw))
                async with conn.cursor() as cur:
                    await cur.execute(manual_query)
                    manual_before = dict(await cur.fetchone())
                assert manual_before == {"contract_ids_json": "[]", "raw_json": manual_raw,
                                         "revision": 1, "is_deleted": 0}
                await conn.execute("insert into cloud_contract_ledger(org_id,id,project_id,vendor_id,contract_name,contract_amount,raw_json) "
                                   "values('local','unrelated-kept','other-project','V1','Keep me',777,'{}')")
            # Original FLOW has already passed its normal source fingerprint job
            # before the independent contract schedule is allowed to recompute it.
            from business_api.compute_projection_jobs import run_compute_projection_jobs
            from business_api.models import ComputeJobStartRequest

            baseline = await repo.queue_compute_job(ComputeJobStartRequest(
                job_type="fingerprint_source_rows", source_key="ramp",
                idempotency_key="schedule-original-source-fingerprint"), user=USER,
                operation_id="original-source-baseline", diagnostics_id="original-source-baseline")
            async with repo._pool.connection() as conn:
                done = await run_compute_projection_jobs(conn, target_job_ids=(baseline.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump()
            imported = []
            for amount in (100, 100, 150):
                data["capture"]["records"][0]["fields"]["final"] = amount
                request_id = str(uuid4())
                await schedule.request_update(SOURCE_ID, request_id, user=USER,
                    requested_by=USER, actor_session_id="isolated-request-session")
                result = await worker.run_once()
                assert result["status"] == "published", failures
                slot = await schedule.lookup_run(SOURCE_ID, request_id, user=USER)
                assert slot["state"] == "published"
                saved = await store.load(slot["publication_receipt"]["batch_id"], org_id="local", user_id=USER.user_id)
                assert saved["status"] == "succeeded" and saved["actor_session_id"] == ""
                assert saved["result"] == adapter.last_import_result
                imported.append(saved["result"])
                # The next read never needs a new capture to establish prior success.
                assert (await schedule.lookup_run(SOURCE_ID, request_id, user=USER))["publication_receipt"] == slot["publication_receipt"]
            assert len(captured_count) == 3
            assert imported[0]["business_changed"] is True and imported[2]["business_changed"] is True
            assert imported[1]["business_changed"] is False and imported[1]["queued_jobs"] == []
            for result in (imported[0], imported[2]):
                assert {"rebuild_split_rows", "rebuild_vendor_resolution"}.issubset(
                    {job["job_type"] for job in result["queued_jobs"]})
                affected = {r["record_key"] for job in result["queued_jobs"]
                            for r in job["request_scope"].get("source_records", [])}
                assert "schedule-flow" in affected
                assert not {"other-project-flow", "other-supplier-flow"} & affected
                assert all(job["request_scope"]["scope_kind"] == "records" for job in result["queued_jobs"])
                types = [job["job_type"] for job in result["queued_jobs"]]
                if receipt_shape == "legacy-supplier-first":
                    assert types.index("recalculate_supplier_rollups") < types.index("recalculate_contract_rollups")
                elif receipt_shape == "interleaved-257":
                    assert types[:4] == ["rebuild_split_rows", "rebuild_vendor_resolution"] * 2
                    batch_jobs = result["queued_jobs"][:4]
                    assert batch_jobs[0]["job_id"] > batch_jobs[2]["job_id"]
                    assert batch_jobs[1]["job_id"] > batch_jobs[3]["job_id"]
                    async with repo._pool.connection() as conn:
                        times = await (await conn.execute(
                            "select not_before,created_at from business_compute_jobs where job_id=any(%s::text[])",
                            ([job["job_id"] for job in batch_jobs],))).fetchall()
                    assert len(times) == 4 and len({(job["not_before"], job["created_at"]) for job in times}) == 1
                    source_sets = [job["request_scope"]["source_records"] for job in result["queued_jobs"]
                                   if job["job_type"] == "rebuild_split_rows"]
                    assert [len(records) for records in source_sets] == [256, 1]
                    assert len({(record["source_key"], record["record_key"])
                                for records in source_sets for record in records}) == 257
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select id,contract_amount from cloud_contract_ledger order by id")
                    rows = await cur.fetchall()
                    assert len(rows) == 2
                    assert next(r for r in rows if r["id"] == "unrelated-kept")["contract_amount"] == 777
                    assert next(r for r in rows if r["id"] != "unrelated-kept")["contract_amount"] == 150
                    await cur.execute(manual_query)
                    assert dict(await cur.fetchone()) == manual_before
                    await cur.execute("select count(*) as count from business_source_contract_rebuilds")
                    assert (await cur.fetchone())["count"] == 0
            pending = await schedule.recoverable_publications(SOURCE_ID, user=USER)
            assert len(pending) >= 2  # Both changed runs remain visible until their own jobs finish.
            job_ids = [job["job_id"] for result in imported for job in result["queued_jobs"]]
            # Scheduled receipts stay unavailable to all ordinary consumers,
            # including direct-ID callers, even when their order is inconvenient.
            for target in job_ids:
                async with repo._pool.connection() as conn:
                    denied = await run_compute_projection_jobs(conn, target_job_ids=(target,), max_jobs=1)
                    assert denied.attempted == 0 and not denied.items
            # A first pass can legitimately defer the older project's publish
            # while the newer import's inputs are still queued. The original
            # periodic consumer revisits the same durable receipts, not new runs.
            if receipt_shape == "contract-correction":
                from business_api import authority_jobs

                recalculate = authority_jobs._rebuild_contract_attributions

                async def legacy_unassigned_leaf(cur, **kwargs):
                    # Older FLOW can have the correct scope but no saved contract
                    # allocation. Exercise its correction by the real SFH writer.
                    await cur.execute("""update business_flow_projection_leaf_rows set contract_allocation='{}'
                        where source_key='ramp' and record_key='schedule-flow' and is_leaf""")
                    return await recalculate(cur, **kwargs)

                monkeypatch.setattr(authority_jobs, "_rebuild_contract_attributions", legacy_unassigned_leaf)
            completed = await adapter.reconcile_pending()
            for _ in range(len(pending)):
                if completed["status"] == "succeeded":
                    break
                assert completed["status"] == "pending", completed
                completed = await adapter.reconcile_pending()
            if completed["status"] != "succeeded":
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select job_id,operation_id,job_type,status,attempts,not_before,created_at,last_error "
                                          "from business_compute_jobs order by not_before,created_at,job_id")
                        pytest.fail(str(await cur.fetchall()))
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select job_id,status,attempts,output_revision,request_scope "
                                      "from business_compute_jobs where job_id=any(%s::text[])", (job_ids,))
                    jobs = await cur.fetchall()
                    assert {job["job_id"] for job in jobs} == set(job_ids)
                    assert all(job["status"] == "succeeded" and job["attempts"] == 1
                               and job["output_revision"] > 0 for job in jobs)
                    receipt_jobs = {job["job_id"]: job for result in imported for job in result["queued_jobs"]}
                    receipt_owners = {job["job_id"]: {key: result[key] for key in
                                      ("audit_id", "operation_id", "diagnostics_id")}
                                      for result in imported for job in result["queued_jobs"]}
                    from business_api.models import SplitCompensationRequest
                    from business_api.repository import MutationRejected
                    from business_api.split_compensation import prepare_split_compensation

                    split_job = next(job for job in jobs
                                     if receipt_jobs[job["job_id"]]["job_type"] == "rebuild_split_rows")
                    request = SplitCompensationRequest(compensates_job_id=split_job["job_id"],
                        expected_output_revision=split_job["output_revision"],
                        source_records=split_job["request_scope"]["source_records"][:1])
                    with pytest.raises(MutationRejected, match="original authorized run"):
                        await prepare_split_compensation(cur, request, user=USER)
                    output_tables = {"rebuild_split_rows": "business_flow_projection_outputs",
                                     "rebuild_vendor_resolution": "business_vendor_resolution_outputs",
                                     "recalculate_contract_rollups": "business_contract_rollup_outputs",
                                     "recalculate_supplier_rollups": "business_supplier_rollup_outputs",
                                     "recalculate_project_rollups": "business_project_rollup_outputs"}
                    for job in jobs:
                        receipt_job = receipt_jobs[job["job_id"]]
                        for key in ("source_records", "source_schedule_import"):
                            assert job["request_scope"].get(key) == receipt_job["request_scope"].get(key)
                        binding = "output.output_revision=bound.output_revision"
                        if receipt_job["job_type"] == "rebuild_split_rows":
                            # FLOW manifests bind through the completed job's reserved
                            # revision, not a job_id column (019/027 migrations).
                            binding += " and output.source_key=bound.source_key and output.source_batch_id=bound.source_batch_id"
                            for count in ("detail_rows", "rollup_rows", "leaf_rows"):
                                binding += f" and output.{count}=(bound.output_detail->>'{count}')::integer"
                        else:
                            binding += " and output.job_id=bound.job_id and output.job_type=bound.job_type"
                        await cur.execute("select bound.job_id,bound.job_type,bound.audit_id,bound.operation_id,"
                                          "bound.diagnostics_id,output.output_revision "
                                          f"from {output_tables[receipt_job['job_type']]} output "
                                          f"join business_compute_jobs bound on {binding} where bound.job_id=%s",
                                          (job["job_id"],))
                        assert await cur.fetchall() == [{"job_id": job["job_id"], "job_type": receipt_job["job_type"],
                                                        "output_revision": job["output_revision"],
                                                        **receipt_owners[job["job_id"]]}]
                    await cur.execute(manual_query)
                    assert dict(await cur.fetchone()) == manual_before
                    from business_api.project_rollup_jobs import (
                        compute_project_financial_facts,
                        load_project_financial_inputs,
                    )

                    await cur.execute("select id from cloud_contract_ledger where id<>'unrelated-kept'")
                    contract_id = (await cur.fetchone())["id"]
                    await cur.execute("select split_amount,contract_allocation from business_flow_projection_leaf_rows "
                                      "where record_key='schedule-flow' and is_leaf=true")
                    leaves = await cur.fetchall()
                    assert leaves and sum(row["split_amount"] for row in leaves) == 100
                    await cur.execute("select a.contract_ids_json,a.allocations_json "
                                      "from business_contract_attribution_rows a "
                                      "join business_flow_projection_leaf_rows f using(org_id,row_id) "
                                      "where f.record_key='schedule-flow' and f.is_leaf=true")
                    allocations = await cur.fetchall()
                    assert allocations and all(json.loads(row["contract_ids_json"]) == [contract_id] for row in allocations)
                    assert sum(item["amount_minor"] for row in allocations
                               for item in json.loads(row["allocations_json"])) == 10000
                    inputs = await load_project_financial_inputs(cur, ("S0047",))
                    facts = compute_project_financial_facts(inputs)[0]["S0047"]
                    expected_paid = 356 if receipt_shape == "interleaved-257" else 100
                    assert facts.paid == expected_paid
                    assert facts.incurred == max(150, expected_paid)
                    assert facts.dynamic == max(150, expected_paid)
                    if receipt_shape == "contract-correction":
                        from business_api.flow_attribution_provenance import (
                            proven_vendor_input_corrections,
                        )

                        record = {"source_key": "ramp", "record_key": "schedule-flow", "required_revision": 1}
                        expected = {("ramp", "schedule-flow")}
                        assert await proven_vendor_input_corrections(cur, [record], "local") == expected
                        writer = await (await cur.execute("""select j.job_id,j.output_detail from business_compute_jobs j
                            join business_contract_attribution_rows a on a.output_revision=j.output_revision
                            join business_flow_projection_leaf_rows l using(org_id,row_id)
                            where j.job_type='recalculate_contract_rollups' and l.record_key='schedule-flow' and l.is_leaf
                              and j.output_detail#>>'{source_contract_attribution,flow_successor_revision}'=l.output_revision::text""")).fetchone()
                        assert writer
                        async with conn.transaction(force_rollback=True):
                            await cur.execute("""update business_compute_jobs set output_detail=output_detail-'source_contract_attribution'
                                where job_id=%s""", (writer["job_id"],))
                            assert await proven_vendor_input_corrections(cur, [record], "local") == expected
                            await cur.execute("""update business_compute_jobs set output_detail=output_detail ||
                                '{"source_contract_attribution":{"flow_successor_revision":0}}'::jsonb where job_id=%s""",
                                (writer["job_id"],))
                            assert not await proven_vendor_input_corrections(cur, [record], "local")
            for result in imported:
                async with repo._pool.connection() as conn:
                    saved = await (await conn.execute("select result from file_import_runs where result->>'audit_id'=%s",
                                                      (result["audit_id"],))).fetchone()
                    assert saved["result"] == result
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("blocker", ["cancelled_preview", "disabled_configuration", "revoked_actor", "tampered_preview"])
def test_scheduled_contract_preview_does_not_authorize_later_write(postgres_dsn, import_dsn, gates, monkeypatch, blocker):
    async def capture(_source_id):
        payload = json.dumps(manifest()).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}

    async def never_verify(_parsed):
        raise AssertionError("Invalid authorization reached the official API verification")

    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", never_verify)

    async def scenario():
        repo, schedule, _store, service, adapter, _worker, identity = await setup(postgres_dsn)
        try:
            await adapter.resolve_actor()
            await schedule.request_update(SOURCE_ID, str(uuid4()), user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            claim = await schedule.claim(SOURCE_ID, user=USER)
            captured = await adapter.collect(claim)
            if blocker == "cancelled_preview":
                await service.cancel(captured["batch_id"], user=USER, org_id="local")
            elif blocker == "disabled_configuration":
                await schedule.configure(SOURCE_ID, user=USER, enabled=False, time_zone="UTC", local_time=time(2),
                    expected_config_revision=claim.config_revision, bind_import_actor=True,
                    actor_session_id="isolated-config-session")
            elif blocker == "revoked_actor":
                identity["user"] = USER.model_copy(update={"role": "guest"})
            else:
                async with repo._pool.connection() as conn:
                    await conn.execute("update file_import_runs set parsed_state=jsonb_set(parsed_state, "
                        "'{source_metadata,mode}','\"replace_all_recoverable\"') where run_id=%s", (captured["batch_id"],))
            with pytest.raises((ValueError, PermissionError, RuntimeError)):
                await adapter.publish(claim=claim, captured=captured, receipt=_receipt(claim, captured),
                    user=USER, mark_published=schedule.mark_published)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for table in ("cloud_contract_ledger", "cloud_contract_ledger_lines", "business_compute_jobs"):
                        await cur.execute(f"select count(*) as count from {table}")
                        assert (await cur.fetchone())["count"] == 0
                    await cur.execute("select state,publication_receipt from business_api_source_schedule_slots where run_id=%s", (claim.run_id,))
                    slot = await cur.fetchone()
                    assert slot["state"] != "published" and slot["publication_receipt"] is None
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("revoked_at", ["claimed", "fenced", "output_written"])
def test_scheduled_compute_revocation_rolls_back_original_outputs(
        postgres_dsn, import_dsn, gates, monkeypatch, revoked_at):
    """Use the real receipt consumer, current actor resolver, claim and FLOW writer."""
    from business_api import compute_projection_jobs as engine

    async def capture(_source_id):
        payload = json.dumps(manifest()).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}

    async def verify(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verify)

    async def scenario():
        repo, schedule, store, _service, adapter, worker, identity = await setup(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                                   "values('local','S0047','S0047','975 Berry Ave','{}')")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                                   "values('local','V1','V1','Supplier')")
                await conn.execute("insert into source_transactions(record_key,source_key,amount,raw_json,"
                                   "payee,desc_project,sw_project_addr,status,flow_type,desc_cost_code) "
                                   "values('revocation-flow','payment_lark','100','{}','Supplier','975 Berry Ave',"
                                   "'975 Berry Ave','Approved','Payment','06-11-0030')")
            request_id = str(uuid4())
            await schedule.request_update(SOURCE_ID, request_id, user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            assert (await worker.run_once())["status"] == "published"
            slot = await schedule.lookup_run(SOURCE_ID, request_id, user=USER)
            original = await store.load(slot["publication_receipt"]["batch_id"], org_id="local", user_id=USER.user_id)
            target = next(job["job_id"] for job in original["result"]["queued_jobs"]
                          if job["job_type"] == "rebuild_split_rows")

            async def snapshot():
                values = {}
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        for table in ("business_flow_projection_outputs", "business_flow_projection_rows",
                                      "business_flow_projection_leaf_rows", "business_change_events",
                                      "source_transactions", "cloud_contract_ledger", "cloud_contract_ledger_lines"):
                            await cur.execute(f"select to_jsonb(t) as value from {table} t order by to_jsonb(t)::text")
                            values[table] = [row["value"] for row in await cur.fetchall()]
                return values

            before = await snapshot()
            # The ordinary production executor and direct-id API calls cannot
            # race the dedicated consumer, even before revocation.
            for kwargs in ({}, {"target_job_id": target}, {"target_job_ids": (target,)}):
                async with repo._pool.connection() as conn:
                    ordinary = await engine.run_compute_projection_jobs(conn, max_jobs=1, **kwargs)
                    assert ordinary.attempted == 0, ordinary.model_dump()
            from business_api.flow_projection_jobs import run_flow_projection_jobs
            async with repo._pool.connection() as conn:
                legacy = await run_flow_projection_jobs(conn, max_jobs=1)
                assert legacy.attempted == 0, legacy.model_dump()
            assert await snapshot() == before
            revoked = []

            def revoke(job):
                assert job["job_id"] == target and not revoked
                identity["user"] = USER.model_copy(update={"role": "guest"})
                revoked.append(revoked_at)

            original_claim = engine.claim_compute_job
            original_lock = engine.lock_running_flow_job
            original_handler = engine.PERSISTED_OUTPUT_HANDLERS["rebuild_split_rows"]

            async def claim(cur, **kwargs):
                job = await original_claim(cur, **kwargs)
                if job is not None and revoked_at == "claimed":
                    revoke(job)
                return job

            async def lock(cur, job):
                await original_lock(cur, job)
                if revoked_at == "fenced":
                    revoke(job)

            async def handler(cur, job):
                result = await original_handler(cur, job)
                if revoked_at == "output_written":
                    assert result.output_revision > 0
                    await cur.execute("select count(*) as count from business_flow_projection_outputs")
                    assert (await cur.fetchone())["count"] > len(before["business_flow_projection_outputs"])
                    revoke(job)
                return result

            monkeypatch.setattr(engine, "claim_compute_job", claim)
            monkeypatch.setattr(engine, "lock_running_flow_job", lock)
            monkeypatch.setitem(engine.PERSISTED_OUTPUT_HANDLERS, "rebuild_split_rows", handler)
            if revoked_at == "claimed":
                # The ordinary worker may own the claim mutex without having
                # leased this scheduled job. The authorized consumer must get a
                # turn when that scan finishes, with its revocation check intact.
                async with repo._pool.connection() as blocker:
                    await blocker.execute("select pg_advisory_xact_lock(hashtextextended('costflow:compute-job-claim',0))")
                    pending = asyncio.create_task(adapter.reconcile_pending())
                    try:
                        async with asyncio.timeout(12):
                            while True:
                                activity = await blocker.execute(
                                    "select exists (select 1 from pg_locks holder join pg_locks waiter "
                                    "using (locktype,database,classid,objid,objsubid) where "
                                    "holder.pid=pg_backend_pid() and holder.granted and not waiter.granted "
                                    "and holder.locktype='advisory') as waiting")
                                if (await activity.fetchone())["waiting"]:
                                    break
                                await asyncio.sleep(0.05)
                    finally:
                        await blocker.rollback()
                        with pytest.raises(ValueError, match="^api_schedule_forbidden$"):
                            await pending
            else:
                result = await adapter.reconcile_pending()
                assert result["status"] == "pending", result
            assert revoked == [revoked_at]
            for kwargs in ({}, {"target_job_id": target}, {"target_job_ids": (target,)}):
                async with repo._pool.connection() as conn:
                    ordinary = await engine.run_compute_projection_jobs(conn, max_jobs=1, **kwargs)
                    assert ordinary.attempted == 0, ordinary.model_dump()
            async with repo._pool.connection() as conn:
                legacy = await run_flow_projection_jobs(conn, max_jobs=1)
                assert legacy.attempted == 0, legacy.model_dump()
            assert await snapshot() == before
            saved = await store.load(original["run_id"], org_id="local", user_id=USER.user_id)
            assert saved["status"] == "succeeded" and saved["result"] == original["result"]
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select status,attempts,lease_token,lease_owner,lease_expires_at,"
                                      "last_error,output_revision,finished_at from business_compute_jobs where job_id=%s", (target,))
                    job = await cur.fetchone()
                    assert job["status"] == ("queued" if revoked_at == "claimed" else "dead")
                    assert job["attempts"] == (0 if revoked_at == "claimed" else 1)
                    assert all(job[k] is None for k in ("lease_token","lease_owner","lease_expires_at","output_revision"))
                    if revoked_at != "claimed":
                        assert job["last_error"] == "source_actor_revoked" and job["finished_at"] is not None
                        persisted = await schedule.lookup_run(SOURCE_ID, request_id, user=USER)
                        assert persisted["publication_receipt"] == slot["publication_receipt"]
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
@pytest.mark.parametrize("drift", ["unknown-type", "forged-type", "foreign-operation"])
def test_scheduled_receipt_dependency_order_rejects_persisted_job_drift(
        postgres_dsn, import_dsn, gates, monkeypatch, drift):
    """Ordering cannot turn unverified receipt metadata into execution authority."""
    async def capture(_source_id):
        payload = json.dumps(manifest()).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}

    async def verify(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verify)

    async def scenario():
        repo, schedule, store, _service, adapter, worker, _identity = await setup(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                                   "values('local','S0047','S0047','975 Berry Ave','{}')")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                                   "values('local','V1','V1','Supplier')")
                await conn.execute("insert into source_transactions(record_key,source_key,amount,raw_json,"
                                   "payee,desc_project,sw_project_addr,status,flow_type,desc_cost_code) "
                                   "values('receipt-order-flow','payment_lark','100','{}','Supplier','975 Berry Ave',"
                                   "'975 Berry Ave','Approved','Payment','06-11-0030')")
            request_id = str(uuid4())
            await schedule.request_update(SOURCE_ID, request_id, user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            assert (await worker.run_once())["status"] == "published"
            slot = await schedule.lookup_run(SOURCE_ID, request_id, user=USER)
            original = await store.load(slot["publication_receipt"]["batch_id"], org_id="local", user_id=USER.user_id)
            ids = [job["job_id"] for job in original["result"]["queued_jobs"]]
            # Drift the final job so no earlier valid job may partially execute
            # before the complete receipt's identity/type preflight rejects it.
            target = ids[-1]
            async with repo._pool.connection() as conn:
                if drift == "foreign-operation":
                    await conn.execute("update business_compute_jobs set operation_id='foreign-operation' where job_id=%s", (target,))
                else:
                    kind = "unknown" if drift == "unknown-type" else "rebuild_split_rows"
                    await conn.execute("update business_compute_jobs set job_type=%s where job_id=%s", (kind, target))
                before = await (await conn.execute("select to_jsonb(job) as value from business_compute_jobs job "
                                                  "where job_id=any(%s) order by job_id", (ids,))).fetchall()
                outputs = await (await conn.execute("select to_jsonb(output) as value from business_flow_projection_outputs output "
                                                   "order by output_revision")).fetchall()
            with pytest.raises(ValueError, match="api_original_file_job_owner_changed"):
                await adapter.reconcile_pending()
            async with repo._pool.connection() as conn:
                after = await (await conn.execute("select to_jsonb(job) as value from business_compute_jobs job "
                                                 "where job_id=any(%s) order by job_id", (ids,))).fetchall()
                assert after == before and all(job["value"]["attempts"] == 0 for job in after)
                assert await (await conn.execute("select to_jsonb(output) as value from business_flow_projection_outputs output "
                                                "order by output_revision")).fetchall() == outputs
            saved = await store.load(original["run_id"], org_id="local", user_id=USER.user_id)
            assert saved["result"] == original["result"]
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
def test_expired_applying_contract_blocks_without_recapture_or_new_identity(postgres_dsn, import_dsn, gates, monkeypatch):
    captures = []
    async def capture(_source_id):
        captures.append(1)
        payload = json.dumps(manifest()).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}
    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)

    async def scenario():
        repo, schedule, store, _service, adapter, _worker, _identity = await setup(postgres_dsn)
        try:
            await adapter.resolve_actor()
            await schedule.request_update(SOURCE_ID, str(uuid4()), user=USER,
                requested_by=USER, actor_session_id="isolated-request-session")
            claim = await schedule.claim(SOURCE_ID, user=USER)
            captured = await adapter.collect(claim)
            request = adapter._verify_run(claim, await adapter._run(claim))
            preview = await adapter.service.resume_preview(user=USER, request=request)
            claimed = await store.claim_confirmation(run_id=captured["batch_id"], org_id="local",
                user_id=USER.user_id, token=preview["preview_token"], base_revision=request.base_revision)
            async with repo._pool.connection() as conn:
                await conn.execute("update file_import_runs set apply_lease_until=clock_timestamp()-interval '1 second' "
                                   "where run_id=%s", (claimed["run_id"],))
            with pytest.raises(ValueError, match="api_original_file_run_unresolved"):
                await adapter.collect(claim)
            assert captures == [1]
            saved = await store.load(captured["batch_id"], org_id="local", user_id=USER.user_id)
            assert saved["status"] == "applying" and saved["apply_claim_id"] == claimed["apply_claim_id"]
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select count(*) as n from file_import_runs")
                    assert (await cur.fetchone())["n"] == 1
                    await cur.execute("select count(*) as n from cloud_contract_ledger")
                    assert (await cur.fetchone())["n"] == 0
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093_source_schedule"], indirect=True)
def test_unpaid_contract_moves_between_raw_projects_without_flow_jobs(postgres_dsn, import_dsn, gates, monkeypatch):
    """The same scheduled contract funds its new project and retires its old raw bucket."""
    data = manifest()

    async def capture(_source_id):
        payload = json.dumps(data).encode()
        return {"payload": payload, "filename": "sfh-contracts.json",
                "source_binding": source_binding(hashlib.sha256(payload).hexdigest())}

    async def verify(parsed):
        return parsed.rows

    monkeypatch.setattr("business_api.source_contract_sync.capture_source_contracts", capture)
    monkeypatch.setattr("business_api.source_contract_import.verify_current_capture", verify)

    async def scenario():
        repo, schedule, store, _, adapter, worker, _identity = await setup(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level,sort_index) "
                                   "values('local','06-11-0030','Framing',3,0)")
                from business_api.flow_projection_jobs import rebuild_flow_projection

                async with conn.cursor() as cur:
                    baseline = await rebuild_flow_projection(cur, {"job_id": uuid4().hex, "job_type": "rebuild_split_rows"})
                    assert baseline.output_revision > 0
            previous = set()
            for project in ("975 Berry Ave", "321 Second St"):
                data["capture"]["records"][0]["fields"]["project"] = project
                request_id = str(uuid4())
                await schedule.request_update(SOURCE_ID, request_id, user=USER,
                    requested_by=USER, actor_session_id="isolated-request-session")
                assert (await worker.run_once())["status"] == "published"
                slot = await schedule.lookup_run(SOURCE_ID, request_id, user=USER)
                original = await store.load(slot["publication_receipt"]["batch_id"], org_id="local", user_id=USER.user_id)
                jobs = original["result"]["queued_jobs"]
                assert [j["job_type"] for j in jobs] == ["recalculate_contract_rollups", "recalculate_project_rollups"]
                assert all(j["request_scope"]["source_records"] == [] for j in jobs)
                completion = await adapter.reconcile_pending()
                if completion["status"] != "succeeded":
                    async with repo._pool.connection() as conn:
                        errors = await (await conn.execute("select job_type,last_error from business_compute_jobs "
                                                          "where status<>'succeeded'")).fetchall()
                        pytest.fail(str(errors))
                async with repo._pool.connection() as conn:
                    rows = await (await conn.execute("select project_id,values from business_project_financial_current_read "
                                                    "where org_id='local'")).fetchall()
                    owners = {r["project_id"] for r in rows}
                    assert len(rows) == 1 and rows[0]["values"]["summary_dynamic_cost"] == 100
                    assert not previous & owners
                    assert set(jobs[-1]["request_scope"]["write_project_ids"]) == previous | owners
                    if previous:
                        from business_api.project_rollup_jobs import rebuild_project_rollup

                        historical = next(iter(previous))
                        for target in (historical, "raw:Never Published"):
                            job = {"job_id": uuid4().hex, "job_type": "recalculate_project_rollups",
                                   "project_ids": [target], "request_scope": {"scope_kind": "projects",
                                   "scope_version": 2, "write_project_ids": [target], "comparison_project_ids": [target]}}
                            async with repo._pool.connection() as retry_conn, retry_conn.transaction(force_rollback=True), retry_conn.cursor() as cur:
                                if target == historical:
                                    output = await rebuild_project_rollup(cur, job)
                                    assert output.row_count == 1
                                    await cur.execute("select project_id,values from business_project_financial_current_read")
                                    assert [(r["project_id"], r["values"]["summary_dynamic_cost"]) for r in
                                            await cur.fetchall()] == [(next(iter(owners)), 100)]
                                else:
                                    with pytest.raises(RuntimeError, match="omitted an active or unknown project"):
                                        await rebuild_project_rollup(cur, job)
                    previous = owners
        finally:
            await repo._pool.close()
    _run_async(scenario())
