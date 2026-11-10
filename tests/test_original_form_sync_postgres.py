"""Actual scheduler, refresh leases and source writer; official reads are test doubles."""
import asyncio
import json
import os
import time as clock
from datetime import time
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from business_api.api_source_nightly_schedule import ApiSourceNightlySchedule
from business_api.api_source_nightly_worker import ApiSourceNightlyWorker
from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest
from business_api.original_form_capture_cache import business_snapshot
from business_api.original_form_refresh import _read_sources
from business_api.original_form_sync import OriginalFormImportAdapter
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.source_refresh import PostgresSourceRefresh
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_original_form_evidence_binding import group
from tests.test_original_form_sync import USER
from tests.test_original_form_sync import gates as _gates
from tests.test_source_generation_lease_postgres import _install_refresh_schema

postgres_dsn = _postgres_dsn
gates = _gates


async def setup(dsn, source_id):
    repo = PostgresBusinessRepository(dsn)
    repo.source_refresh = PostgresSourceRefresh(repo._pool)
    identity = {"user": USER}
    async def actor(_user_id):
        return identity["user"]
    schedule = ApiSourceNightlySchedule(repo._pool, repository=repo, current_actor_resolver=actor)
    await schedule.configure(source_id, user=USER, enabled=True, time_zone="UTC", local_time=time(2),
        expected_config_revision=0, bind_import_actor=True, actor_session_id="real-fixture-config-session")
    adapter = OriginalFormImportAdapter(repo, schedule, source_id, ImpactGraph())
    repo.original_form_adapters = {adapter.source_key: adapter}
    worker = ApiSourceNightlyWorker(repo, user=None, source_id=source_id, schedule=schedule,
        collector=adapter.collect, publisher=adapter.publish, actor_resolver=adapter.resolve_actor)
    return repo, schedule, adapter, worker, identity


def official_reader(monkeypatch, source_id, count, *, after_capture=None):
    from business_api import original_form_refresh as refresh
    calls = []
    class Collector:
        def __init__(self, *, sink, capture_unit):
            self.sink, self.sid = sink, capture_unit.split(":")[1]
        async def __call__(self, _claim):
            calls.append(self.sid)
            value = group(self.sid)
            owns_rows = self.sid in {"payment", "speed_1"}
            value["records"] = [{"record_id": "official" + str(index), "fields": {
                "Request No.": "R" + str(index), "Amount": 100, "Confirm Total Amount": 100,
                "Currency": ["USD"], "Project": "975 Berry Ave", "Payee's full name": "Supplier"}}
                for index in range(count)] if owns_rows else []
            size = len(value["records"])
            value["capture"].update(unique_count=size, provider_total=size, pages=[{"page": 1, "records": size}])
            self.sink.groups[self.sid] = value
            if after_capture is not None and self.sid in {"payment", "speed_3"}:
                await after_capture()
    monkeypatch.setattr(refresh, "LarkNightlyCollector", Collector)
    if source_id == "payment":
        async def approval(packets):
            from tests.test_payment_approval_supplier import evidence, index
            for packet in packets.values():
                request = packet["record"]["fields"]["Request No."]
                proof, idx = evidence(), index()
                proof["request_no"] = request
                idx["request_no"] = request
                packet.update(supplier_evidence=proof, index=idx, supplier_proof_status="official_approval_verified")
        monkeypatch.setattr("business_api.original_form_approval.verify_payment_packets", approval)
    return calls


async def seed(repo, source_key, count, *, raw_padding=0):
    async with repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            for offset in range(0, count, 512):
                await cur.executemany("insert into source_transactions(record_key,source_key,source_record_id,request_no,"
                    "amount,payee,raw_json) values(%s,%s,%s,%s,'100','Keep recipient',%s)",
                    [(f"row-{i:04}", source_key, "stable" + str(i), "R" + str(i),
                      Jsonb({"kept": "yes", "currency": "USD", "unrelated": "x" * raw_padding}))
                     for i in range(offset, min(count, offset + 512))])


@pytest.mark.parametrize("postgres_dsn", ["093"], indirect=True)
@pytest.mark.parametrize("source_id,count,expected_chunks", [("speed_lark", 501, 3), ("payment", 26, 2)])
def test_scheduled_original_forms_resume_receipt_and_queue_after_source_import(
        postgres_dsn, gates, monkeypatch, source_id, count, expected_chunks):
    from business_api import original_form_sync as sync

    _install_refresh_schema(postgres_dsn)
    calls = official_reader(monkeypatch, source_id, count)
    original_refresh = sync.refresh_original_forms
    lost = []
    async def lost_reply(*args, **kwargs):
        result = await original_refresh(*args, **kwargs)
        if not lost:
            lost.append(result["run_id"])
            raise ConnectionError("isolated lost reply after actual commit")
        return result
    monkeypatch.setattr(sync, "refresh_original_forms", lost_reply)

    async def scenario():
        repo, schedule, adapter, worker, _identity = await setup(postgres_dsn, source_id)
        try:
            await seed(repo, adapter.source_key, count)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    before = business_snapshot(await _read_sources(cur, adapter.source_key, "local"), adapter.source_key)
            run_id = str(uuid4())
            await schedule.request_update(source_id, run_id, user=USER, requested_by=USER,
                                          actor_session_id="real-request-session")
            result = await worker.run_once()
            assert result["status"] == "published", result
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select progress,publication_receipt from business_api_source_schedule_slots where run_id=%s", (run_id,))
                    slot = await cur.fetchone()
                    progress = slot["progress"]
                    assert len(progress["chunks"]) == expected_chunks
                    assert [len(chunk["record_keys"]) for chunk in progress["chunks"]] == (
                        [250, 250, 1] if source_id == "speed_lark" else [25, 1])
                    assert progress["opening"] is None and progress["pending_binding_keys"] == []
                    rows = await _read_sources(cur, adapter.source_key, "local")
                    assert len(rows) == count and business_snapshot(rows, adapter.source_key) == before
                    assert all(row["raw_json"]["_original_form"]["unique_request_match"] for row in rows)
                    assert all(row["payee"] == "Keep recipient" and row["amount"] == "100" for row in rows)
                    await cur.execute("select state from business_source_refresh_runs order by generation")
                    refreshes = [row["state"] for row in await cur.fetchall()]
                    assert len(refreshes) == expected_chunks and all(r["status"] == "succeeded" and r["session_id"] == "" for r in refreshes)
                    assert all(r["scheduled_authorization"]["protocol"] == "source-config-original-forms-v1" for r in refreshes)
                    assert sum(r["run_id"] == lost[0] for r in refreshes) == 1
                    assert all(chunk["result"]["queued_jobs"] for chunk in progress["chunks"])
            assert len(calls) <= (6 if source_id == "speed_lark" else 2)
            revision = await repo.source_revision(source_kind="source_rows", source_key=adapter.source_key)
            body = SourceImportRequest(source_kind="source_rows", source_key=adapter.source_key,
                base_revision=revision, actor_session_id="real-source-import-session", lark_import_intent="manual_file",
                idempotency_key="source-followup", client_import_id="source-followup", rows=[{
                    "record_key": "new-request", "source_key": adapter.source_key, "source_record_id": "new-stable",
                    "request_no": "NEW", "amount": "50", "payee": "Keep", "raw_json": {"currency": "USD"}}])
            imported = await repo.import_source(body, user=USER, impact=ImpactGraph().resolve("import", "source_rows"),
                                               operation_id="new-import", diagnostics_id="new-import")
            replayed = await repo.import_source(body, user=USER, impact=ImpactGraph().resolve("import", "source_rows"),
                                               operation_id="new-import", diagnostics_id="new-import")
            assert imported.source_batch_id == replayed.source_batch_id and imported.business_changed
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select state,progress from business_api_source_schedule_slots where trigger_key=%s",
                                      ("source-import:" + imported.source_batch_id,))
                    pending = await cur.fetchall()
                    assert len(pending) == 1 and pending[0]["state"] == "ready"
                    assert pending[0]["progress"]["source_import"]["source_batch_id"] == imported.source_batch_id
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093"], indirect=True)
@pytest.mark.parametrize("revoked_at", ["configuration_after_capture", "identity_before_finish"])
def test_scheduled_original_form_revocation_rolls_back_source_write(postgres_dsn, gates, monkeypatch, revoked_at):
    _install_refresh_schema(postgres_dsn)

    async def scenario():
        repo, schedule, adapter, _worker, identity = await setup(postgres_dsn, "speed_lark")
        try:
            await seed(repo, adapter.source_key, 1)
            async def revoke_configuration():
                if revoked_at == "configuration_after_capture":
                    await schedule.configure("speed_lark", user=USER, enabled=False, time_zone="UTC", local_time=time(2),
                        expected_config_revision=1, bind_import_actor=True, actor_session_id="real-config-session")
            official_reader(monkeypatch, "speed_lark", 1, after_capture=revoke_configuration)
            real_finish = repo.source_refresh.finish
            async def revoked_finish(*args, **kwargs):
                if revoked_at == "identity_before_finish":
                    identity["user"] = USER.model_copy(update={"role": "guest"})
                return await real_finish(*args, **kwargs)
            monkeypatch.setattr(repo.source_refresh, "finish", revoked_finish)
            await adapter.resolve_actor()
            await schedule.request_update("speed_lark", str(uuid4()), user=USER, requested_by=USER,
                                          actor_session_id="real-request-session")
            claim = await schedule.claim("speed_lark", user=USER)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    before = await _read_sources(cur, adapter.source_key, "local")
            with pytest.raises(ValueError):
                await adapter.collect(claim)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await _read_sources(cur, adapter.source_key, "local") == before
                    for table in ("source_import_batches", "business_compute_jobs"):
                        await cur.execute(f"select count(*) as count from {table}")
                        assert (await cur.fetchone())["count"] == 0
                    await cur.execute("select state from business_source_refresh_runs")
                    assert all(row["state"]["status"] != "succeeded" for row in await cur.fetchall())
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093"], indirect=True)
def test_scheduled_original_form_compute_terminal_preserves_manual_clear(postgres_dsn, gates, monkeypatch):
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.models import ComputeJobStartRequest
    from costflow.schema import record_id_for_key

    _install_refresh_schema(postgres_dsn)
    official_reader(monkeypatch, "speed_lark", 1)
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")

    async def scenario():
        repo, schedule, adapter, worker, _identity = await setup(postgres_dsn, "speed_lark")
        try:
            await seed(repo, adapter.source_key, 1)
            record_id = record_id_for_key("row-0000")
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json) "
                                   "values('local','S0047','S0047','975 Berry Ave','{}')")
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                                   "values('local','V1','V1','Supplier')")
                await conn.execute('insert into cell_state(org_id,record_id,"column",value,is_user_modified,source,updated_at) '
                                   "values('local',%s,'recognized_vendor_id','',1,'manual',1)", (record_id,))
                await conn.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,raw_json) "
                                   "values('local',%s,'[]',%s)", (str(record_id) + "-L1", '{"allocation_line_id":""}'))
            async def manual_values():
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute('select * from cell_state where record_id=%s order by "column"', (record_id,))
                        cells = await cur.fetchall()
                        await cur.execute("select * from cloud_contract_row_overrides order by row_id")
                        return cells, await cur.fetchall()
            before = await manual_values()
            # A cold database has no zero-project copy-forward baseline. Create
            # it through the normal consumer, never fabricate projection rows.
            baseline_operation = "original-form-baseline:" + str(uuid4())
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
                queued = await repo.queue_compute_job(ComputeJobStartRequest(job_type=kind,
                    idempotency_key=baseline_operation + ":" + kind,
                    source_key=adapter.source_key if kind in {"fingerprint_source_rows", "rebuild_split_rows"} else ""),
                    user=USER, operation_id=baseline_operation, diagnostics_id=baseline_operation)
                async with repo._pool.connection() as conn:
                    done = await run_compute_projection_jobs(conn, target_job_ids=(queued.job_id,), max_jobs=1)
                assert done.completed == 1, done.model_dump_json()
            assert await manual_values() == before
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for table in ("business_supplier_rollup_outputs", "business_project_rollup_outputs"):
                        await cur.execute("select count(*) as count from " + table)
                        assert (await cur.fetchone())["count"] > 0
            run_id = str(uuid4())
            await schedule.request_update("speed_lark", run_id, user=USER, requested_by=USER,
                                          actor_session_id="real-request-session")
            assert (await worker.run_once())["status"] == "published"
            completed = await adapter.reconcile_pending()
            assert completed["status"] == "succeeded", json.dumps(completed, ensure_ascii=False, default=str)
            assert completed["jobs"] and all(item["completed"] == 1 for item in completed["jobs"])
            assert await manual_values() == before
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select status from business_compute_jobs")
                    jobs = await cur.fetchall()
                    assert jobs and all(job["status"] == "succeeded" for job in jobs)
                    await cur.execute("select amount,payee,raw_json from source_transactions where record_key='row-0000'")
                    row = await cur.fetchone()
                    assert row["amount"] == "100" and row["payee"] == "Keep recipient"
                    assert row["raw_json"]["kept"] == "yes" and row["raw_json"]["_original_form"]["unique_request_match"]
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093"], indirect=True)
@pytest.mark.parametrize("change", ["selected", "unselected", "duplicate_request"])
def test_scheduled_original_form_rejects_foreign_write_without_collection_revision(postgres_dsn, gates, monkeypatch, change):
    _install_refresh_schema(postgres_dsn)
    async def scenario():
        repo, schedule, adapter, _worker, _identity = await setup(postgres_dsn, "speed_lark")
        try:
            await seed(repo, adapter.source_key, 251)
            async def foreign_write():
                async with repo._pool.connection() as conn:
                    if change == "duplicate_request":
                        await conn.execute("update source_transactions set request_no='R0' where record_key='row-0250'")
                    else:
                        await conn.execute("update source_transactions set amount='999' where record_key=%s",
                                           ("row-0000" if change == "selected" else "row-0250",))
            official_reader(monkeypatch, "speed_lark", 251, after_capture=foreign_write)
            await adapter.resolve_actor()
            await schedule.request_update("speed_lark", str(uuid4()), user=USER, requested_by=USER,
                                          actor_session_id="real-request-session")
            claim = await schedule.claim("speed_lark", user=USER)
            # This is the scheduled fixed-scope guard inside receipt admission,
            # before the shared human receipt check, not a generic failed run.
            with pytest.raises(ValueError, match="^scheduled_original_form_source_changed$"):
                await adapter.collect(claim)
            assert await repo.source_revision(source_kind="source_rows", source_key=adapter.source_key) == 0
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select count(*) as count from source_transactions where raw_json ? '_original_form'")
                    assert (await cur.fetchone())["count"] == 0
                    for table in ("business_compute_jobs", "source_import_batches", "business_source_content_fingerprints"):
                        await cur.execute("select count(*) as count from " + table)
                        assert (await cur.fetchone())["count"] == 0
                    await cur.execute("select count(*) as count from business_mutations where operation='import' and entity_type='source_rows'")
                    assert (await cur.fetchone())["count"] == 0
                    await cur.execute("select state from business_source_refresh_runs")
                    states = [row["state"] for row in await cur.fetchall()]
                    assert len(states) == 1 and states[0]["status"] == "failed"
                    await cur.execute("select amount,request_no from source_transactions where record_key=%s",
                        ("row-0000" if change == "selected" else "row-0250",))
                    foreign = await cur.fetchone()
                    assert (foreign["request_no"] == "R0" if change == "duplicate_request" else foreign["amount"] == "999")
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093"], indirect=True)
def test_scheduled_original_form_restart_and_audit_only_owned_chain(postgres_dsn, gates, monkeypatch):
    from business_api import original_form_sync as sync
    _install_refresh_schema(postgres_dsn)
    official_reader(monkeypatch, "speed_lark", 251)
    original = sync.refresh_original_forms
    lost = []
    async def stop_after_commit(*args, **kwargs):
        result = await original(*args, **kwargs)
        if not lost:
            lost.append(result["run_id"])
            raise asyncio.CancelledError()
        return result
    monkeypatch.setattr(sync, "refresh_original_forms", stop_after_commit)
    async def scenario():
        repo, schedule, adapter, worker, _identity = await setup(postgres_dsn, "speed_lark")
        try:
            await seed(repo, adapter.source_key, 251)
            await adapter.resolve_actor()
            run = str(uuid4())
            await schedule.request_update("speed_lark", run, user=USER, requested_by=USER, actor_session_id="real-request-session")
            claim = await schedule.claim("speed_lark", user=USER)
            with pytest.raises(asyncio.CancelledError):
                await adapter.collect(claim)
            captured = await adapter.collect(claim)
            from business_api.api_source_nightly_worker import _receipt
            assert (await adapter.publish(claim=claim, captured=captured, receipt=_receipt(claim, captured),
                user=USER, mark_published=schedule.mark_published))["status"] == "published"
            revision = await repo.source_revision(source_kind="source_rows", source_key=adapter.source_key)
            await schedule.request_update("speed_lark", str(uuid4()), user=USER, requested_by=USER,
                                          actor_session_id="real-request-session")
            assert (await worker.run_once())["status"] == "published"
            assert await repo.source_revision(source_kind="source_rows", source_key=adapter.source_key) == revision
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select state from business_source_refresh_runs order by generation")
                    states = [row["state"] for row in await cur.fetchall()]
                    assert len(states) == 4 and all(state["status"] == "succeeded" for state in states)
                    assert sum(state["run_id"] == lost[0] for state in states) == 1
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["093"], indirect=True)
@pytest.mark.parametrize("source_id,count", [("speed_lark", 501), ("payment", 26),
    pytest.param("speed_lark", 25000, marks=pytest.mark.skipif(os.environ.get("COSTFLOW_TEST_ORIGINAL_FORM_SCALE") != "1",
        reason="Large isolated scale case needs the coordinator's serial window")),
    pytest.param("payment", 5000, marks=pytest.mark.skipif(os.environ.get("COSTFLOW_TEST_ORIGINAL_FORM_SCALE") != "1",
        reason="Large isolated scale case needs the coordinator's serial window"))])
def test_scheduled_original_form_read_scaling(postgres_dsn, gates, monkeypatch, record_property, source_id, count):
    from tests.original_form_metrics import SourceReadMetrics
    _install_refresh_schema(postgres_dsn)
    official_reader(monkeypatch, source_id, count)
    async def scenario():
        repo, schedule, adapter, worker, _identity = await setup(postgres_dsn, source_id)
        monitor = None
        try:
            await seed(repo, adapter.source_key, count, raw_padding=4096)
            await schedule.request_update(source_id, str(uuid4()), user=USER, requested_by=USER,
                                          actor_session_id="real-request-session")
            metrics = SourceReadMetrics()
            metrics.install(repo._pool, monkeypatch)
            monitor = asyncio.create_task(metrics.watch())
            started = clock.perf_counter()
            result = await worker.run_once()
            metrics.values.update(source_id=source_id, source_rows=count, source_padding_bytes=4096,
                                  elapsed_seconds=clock.perf_counter() - started, status=result["status"])
            record_property("original_form_metrics", json.dumps(metrics.values, sort_keys=True))
            assert result["status"] == "published", result
            assert metrics.values["max_raw_batch"] <= 512, metrics.values
            # Selected input, admission, readback, native fingerprint update,
            # plus a single bounded cold-fingerprint preparation outside fence.
            assert metrics.values["raw_rows"] <= 5 * count, metrics.values
            assert metrics.values["raw_rows_fenced"] <= 3 * count, metrics.values
            chunks = (count + (25 if source_id == "payment" else 250) - 1) // (25 if source_id == "payment" else 250)
            assert metrics.values["compact_proof_scans"] == 3 * chunks + 2, metrics.values
            assert metrics.values["compact_proof_scans_fenced"] == 2 * chunks + 2, metrics.values
        finally:
            if monitor is not None:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
            await repo._pool.close()
    _run_async(scenario())
