"""Bounded five-user acceptance through real API, PostgreSQL and job handlers.

Authentication uses the retained deterministic bearer/session fixture; domain
permissions, mutations, job claim/lease/control and publication are real.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import asdict

import httpx
import psutil
import pytest

from business_api.app import create_app
from business_api.auth import AuthError
from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.job_control import PostgresJobRuntimeControl
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.financial_ledger import RULE_VERSION, PaymentLine
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import _run_async, postgres_dsn  # noqa: F401
from tests.test_projection_project_concurrency_postgres import _queue_job


async def _baseline_jobs(repository, run_one):
    for stage in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                  "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"):
        job_id = f"load-baseline-{stage}"
        async with repository._pool.connection() as conn:
            await _queue_job(conn, job_id, [])
            await conn.execute("update business_mutations set operation_id='load-baseline' where audit_id=%s", (job_id,))
            await conn.execute("update business_compute_jobs set job_type=%s,operation_id='load-baseline' where job_id=%s", (stage, job_id))
        result = await run_one(job_id)
        assert len(result.items) == 1 and result.items[0].status == "succeeded", result


def test_five_projects_three_concurrent_edit_batches_reach_published_facts(postgres_dsn):  # noqa: F811
    _run_async(_acceptance(postgres_dsn))


def test_foreign_code_edit_lock_does_not_block_ledger_commit(postgres_dsn, monkeypatch):  # noqa: F811
    """A paused classification edit must not own the unrelated Ramp candidate domain."""
    async def scenario():
        import business_api.dependency_scopes as dependencies

        repository = PostgresBusinessRepository(postgres_dsn)
        control = PostgresJobRuntimeControl(repository._pool, lease_seconds=120)
        held, release = asyncio.Event(), asyncio.Event()
        code_task = None

        class Auth:
            async def user_from_bearer(self, token):
                return UserContext(user_id=token, role="super_admin")

        app = create_app(_settings(), auth_backend=Auth(), session_checker=FakeSessionChecker(), repository=repository)
        headers = {"Authorization": "Bearer ledger-owner", "X-CostFlow-Actor-Session-Id": "ledger-session",
                   "X-CostFlow-Client-Version": "2.3.2"}

        async def run_one(job_id):
            async with repository._pool.connection() as conn:
                return await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job_id,
                    worker_id="code-ledger-lock", control=control, lease_seconds=120)

        try:
            await _seed_load(repository)
            await _baseline_jobs(repository, run_one)
            async with repository._pool.connection() as conn:
                row = await (await conn.execute("select row_id from business_flow_projection_leaf_rows "
                    "where source_key='ramp' and record_key='load-1-0' and is_leaf")).fetchone()
            acquire = dependencies.acquire_scope

            async def pause_code(cur, scope, **kwargs):
                guard = await acquire(cur, scope, **kwargs)
                if scope.project_ids == ("project-1",) and not scope.global_write and not scope.candidate_write:
                    held.set()
                    await release.wait()
                return guard

            monkeypatch.setattr(dependencies, "acquire_scope", pause_code)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://code-ledger") as client:
                preview = await client.post("/financial-ledgers/preview", headers=headers, json={
                    "project_id": "project-3", "rule_version": RULE_VERSION, "currency": "USD",
                    "currency_confirmed": True, "mode": "complete",
                    "lines": [asdict(PaymentLine(uuid.uuid4().hex, "Payments", 2, "-100",
                                                payee="Supplier 3 0", ledger_type="Ramp"))]})
                assert preview.status_code == 200, preview.text
                key = uuid.uuid4().hex
                code_task = asyncio.create_task(client.post("/mutations", headers={**headers,
                    "Authorization": "Bearer code-owner", "Idempotency-Key": key}, json={
                        "operation": "update", "entity_type": "split_row", "entity_id": row["row_id"],
                        "expected_revision": 1, "base_revision": 1, "field_key": "recognized_cost_code",
                        "client_mutation_id": key, "payload": {"project_id": "project-1", "row_id": row["row_id"],
                            "field_key": "recognized_cost_code", "new_value": "01-01-0020"}}))
                try:
                    await asyncio.wait_for(held.wait(), timeout=5)
                    key = uuid.uuid4().hex
                    saved = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": key},
                        json={"operation": "upsert", "entity_type": "financial_ledger", "entity_id": "project-3",
                              "base_revision": preview.json()["revision"], "client_mutation_id": key,
                              "payload": {**preview.json()["request"], "preview_hash": preview.json()["preview_hash"]}})
                    assert saved.status_code == 200, saved.text
                    assert not code_task.done(), "The ledger must finish while the foreign transaction still owns its locks"
                finally:
                    release.set()
                    edited = await code_task
                    assert edited.status_code == 200, edited.text
        finally:
            release.set()
            if code_task is not None and not code_task.done():
                await code_task
            await repository._pool.close()

    _run_async(scenario())


async def _seed_load(repository):
    async with repository._pool.connection() as conn:
        await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                           "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                           "('local','01-01-0010','Labor',3),('local','01-01-0020','Materials',3)")
        for project in range(1, 6):
            pid, name = f"project-{project}", f"Load Project {project}"
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                               "values('local',%s,%s) on conflict(org_id,project_id) do update "
                               "set project_name=excluded.project_name", (pid, name))
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "values('local',%s,'yes')", (pid,))
            await conn.execute("insert into cloud_permission_rules(id,org_id,subject_id,scope_type,scope_value,action,effect) "
                               "values(%s,'local',%s,'project',%s,'edit_scope','allow')",
                               (f"scope-{project}", f"load-user-{project}", pid))
            for number in range(20):
                source = "ramp" if number < 5 else "speed_lark"
                key = f"load-{project}-{number}"
                # Ramp includes a unique recipient/amount pair; payment records
                # share a flow number in pairs with different recipients.
                payee = f"Supplier {project} {number}"
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local',%s,%s)", (key, payee))
                await conn.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount,"
                                   "flow_type,status,desc_project,sw_project_addr,sw_cost_code,desc_cost_code,source_batch_id) "
                                   "values(%s,%s,%s,%s,%s,%s,'Approved',%s,%s,'01-01-0010','01-01-0010','load-batch')",
                                   (source, key, "" if source == "ramp" else f"FLOW-{project}-{number // 2}",
                                    payee, str(100 + number), "Ramp" if source == "ramp" else "Speed Lark", name, name))
            await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_no,contract_name,contract_amount) "
                               "values(%s,'local',%s,%s,'Load contract',500)", (f"contract-{project}", pid, f"C{project}"))
            for number in range(5):
                await conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,scope_cost_code,split_amount) "
                                   "values(%s,'local',%s,%s,'01-01-0010',100)",
                                   (f"line-{project}-{number}", f"contract-{project}", pid))
        for source, count in (("ramp", 25), ("speed_lark", 75)):
            await conn.execute("insert into business_source_snapshot_manifests(source_key,revision,content_hash,row_count,source_batch_id) "
                               "values(%s,1,'load-fixture',%s,'load-batch')", (source, count))


@pytest.mark.parametrize("stage", ["flow_only", "all_jobs"])
def test_foreign_code_edit_preserves_ledger_preview_through_worker_windows(postgres_dsn, stage):  # noqa: F811
    async def scenario():
        from tests.test_ledger_source_readiness_postgres import _TABLES
        from tests.test_projection_replay_postgres import _business_hashes

        repository = PostgresBusinessRepository(postgres_dsn)
        control = PostgresJobRuntimeControl(repository._pool, lease_seconds=120)

        class Auth:
            async def user_from_bearer(self, token):
                return UserContext(user_id=token, role="super_admin")

        app = create_app(_settings(), auth_backend=Auth(), session_checker=FakeSessionChecker(), repository=repository)
        headers = {"Authorization": "Bearer window-owner", "X-CostFlow-Actor-Session-Id": "window-session",
                   "X-CostFlow-Client-Version": "2.3.0"}

        async def run_one(job_id):
            async with repository._pool.connection() as conn:
                result = await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job_id,
                    worker_id="ledger-window", control=control, lease_seconds=120)
                assert len(result.items) == 1 and result.items[0].status == "succeeded", result
                return result

        try:
            await _seed_load(repository)
            await _baseline_jobs(repository, run_one)
            async with repository._pool.connection() as conn:
                row = await (await conn.execute("select row_id from business_flow_projection_leaf_rows "
                    "where source_key='ramp' and record_key='load-1-0' and is_leaf")).fetchone()
            request = {"project_id": "project-3", "rule_version": RULE_VERSION, "currency": "USD",
                       "currency_confirmed": True, "mode": "complete",
                       "lines": [asdict(PaymentLine(uuid.uuid4().hex, "Payments", 2, "-100",
                            payee="Supplier 3 0", ledger_type="Ramp"))]}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://window") as client:
                before = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert before.status_code == 200, before.text
                before = before.json()

                async def edit(field, value, revision):
                    key = uuid.uuid4().hex
                    response = await client.post("/mutations", headers={**headers, "Idempotency-Key": key}, json={
                        "operation": "update", "entity_type": "split_row", "entity_id": row["row_id"],
                        "expected_revision": revision, "base_revision": revision, "field_key": field,
                        "client_mutation_id": key, "payload": {"project_id": "project-1", "row_id": row["row_id"],
                            "field_key": field, "new_value": value}})
                    assert response.status_code == 200, response.text
                    return response.json()

                mutation = await edit("recognized_cost_code", "01-01-0020", 1)
                local = await client.post("/financial-ledgers/preview", headers=headers,
                    json={**request, "project_id": "project-1"})
                assert local.status_code == 409 and local.json()["code"] == "ledger_projection_pending", local.text
                jobs = mutation["queued_jobs"]
                for job in jobs:
                    if stage == "all_jobs" or job["job_type"] == "rebuild_split_rows":
                        await run_one(job["job_id"])
                async with repository._pool.connection() as conn:
                    binding = await (await conn.execute("select leaf.output_revision,vendor.flow_output_revision "
                        "from business_flow_projection_leaf_rows leaf join business_vendor_resolution_rows vendor "
                        "using(org_id,source_key,record_key) where leaf.record_key='load-1-0' and leaf.is_leaf")).fetchone()
                    assert (binding["output_revision"] > binding["flow_output_revision"]) == (stage == "flow_only")
                after = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                assert after.status_code == 200, after.text
                assert after.json()["preview_hash"] == before["preview_hash"], {
                    key: (before.get(key), after.json().get(key))
                    for key in before if before.get(key) != after.json().get(key)
                }
                assert after.json()["aliases"] == before["aliases"]
                key = uuid.uuid4().hex
                saved = await client.post("/financial-ledgers/commit", headers={**headers, "Idempotency-Key": key}, json={
                    "operation": "upsert", "entity_type": "financial_ledger", "entity_id": "project-3",
                    "base_revision": before["revision"], "client_mutation_id": key,
                    "payload": {**before["request"], "preview_hash": before["preview_hash"]}})
                assert saved.status_code == 200, saved.text
                async with repository._pool.connection() as conn:
                    stored = await (await conn.execute("select revision,jsonb_array_length(ledger_lines) as n "
                        "from business_financial_ledgers where project_id='project-3'")).fetchone()
                    assert stored["revision"] == 1 and stored["n"] == 1
                if stage == "all_jobs":
                    changed = await edit("split_amount", "120", 2)
                    async with repository._pool.connection() as conn:
                        await conn.execute("update business_compute_jobs set status='dead' where job_id=any(%s)",
                            ([job["job_id"] for job in changed["queued_jobs"]],))
                    await edit("recognized_cost_code", "01-01-0010", 3)
                    unchanged = await _business_hashes(repository, _TABLES)
                    blocked = await client.post("/financial-ledgers/preview", headers=headers, json=request)
                    assert blocked.status_code == 409 and blocked.json()["code"] == "ledger_projection_pending", blocked.text
                    assert await _business_hashes(repository, _TABLES) == unchanged
        finally:
            await repository._pool.close()

    _run_async(scenario())


async def _acceptance(dsn):
    repository = PostgresBusinessRepository(dsn)
    provider = PostgresReadModelProvider(dsn)
    control = PostgresJobRuntimeControl(repository._pool, lease_seconds=120)
    users = {f"load-user-{index}": UserContext(user_id=f"load-user-{index}", role="editor",
                                             project_ids=[f"project-{index}"]) for index in range(1, 6)}

    class Auth:
        async def user_from_bearer(self, token):
            if token not in users:
                raise AuthError("invalid load-test identity")
            return users[token]

    app = create_app(_settings(), auth_backend=Auth(), session_checker=FakeSessionChecker(),
                     repository=repository, read_model_provider=provider)
    evidence = {"projects": 5, "users": 5, "source_records": 100, "ramp_records": 25,
                "authentication": "retained bearer/session fixture", "handlers": "shipping registry"}
    started = time.perf_counter()
    process = psutil.Process()
    memory = [process.memory_info().rss]
    stop = asyncio.Event()

    async def sample_memory():
        while not stop.is_set():
            memory.append(process.memory_info().rss)
            await asyncio.sleep(0.02)

    sampler = asyncio.create_task(sample_memory())

    async def run_one(job_id=""):
        async with repository._pool.connection() as conn:
            return await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job_id,
                                                     worker_id=uuid.uuid4().hex, control=control,
                                                     lease_seconds=120, retry_delay_seconds=1)

    def headers(index, key=""):
        return {"Authorization": f"Bearer load-user-{index}", "X-CostFlow-Actor-Session-Id": f"session-{index}",
                "X-CostFlow-Client-Version": "2.2.6", "Idempotency-Key": key}

    def command(entity, row_id, pid, field, value, revision=1):
        return {"operation": "update" if entity == "split_row" else "upsert", "entity_type": entity,
                "entity_id": row_id, "expected_revision": revision, "base_revision": revision,
                "field_key": field, "client_mutation_id": uuid.uuid4().hex,
                "payload": {"project_id": pid, "row_id": row_id, "field_key": field, "new_value": value}}

    try:
        await _seed_load(repository)
        # Build baseline through the real persisted-output worker one stage at
        # a time. No prebuilt projections or synthetic successful job statuses.
        await _baseline_jobs(repository, run_one)
        evidence["baseline_seconds"] = round(time.perf_counter() - started, 3)
        async with repository._pool.connection() as conn:
            leaves = await (await conn.execute("select row_id,record_key,recognized_project_id,recognized_cost_code,split_amount "
                "from business_flow_projection_leaf_rows where is_leaf order by record_key,row_id")).fetchall()
            assert len(leaves) == 100
            assert {row["recognized_project_id"] for row in leaves} == {f"project-{index}" for index in range(1, 6)}
            assert {row["recognized_cost_code"] for row in leaves} == {"01-01-0010"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://load") as client:
            first_rows = [row for row in leaves if row["recognized_project_id"] == "project-1"][:10]
            paste = [command("split_row", row["row_id"], "project-1", "recognized_cost_code", "01-01-0020") for row in first_rows]
            contracts = [command("contract_ledger_line", f"line-2-{number}", "project-2", "split_amount", 120) for number in range(5)]
            lines = [asdict(PaymentLine(uuid.uuid4().hex, "Payments", number + 2, str(-(100 + number)),
                                       flow_no="" if number < 5 else f"FLOW-3-{number // 2}",
                                       payee=f"Supplier 3 {number}", ledger_type="Ramp" if number < 5 else "Payment"))
                     for number in range(20)]
            ledger_request = {"project_id": "project-3", "rule_version": RULE_VERSION, "currency": "USD",
                              "currency_confirmed": True, "mode": "complete", "lines": lines}
            preview = await client.post("/financial-ledgers/preview", headers=headers(3), json=ledger_request)
            assert preview.status_code == 200, preview.text
            preview = preview.json()
            assert not preview["blocked"], preview
            ledger_key = uuid.uuid4().hex
            ledger_command = {"operation": "upsert", "entity_type": "financial_ledger", "entity_id": "project-3",
                              "base_revision": preview["revision"], "client_mutation_id": ledger_key,
                              "payload": {**preview["request"], "preview_hash": preview["preview_hash"]}}
            durations = {}

            async def submit_batch(index, commands):
                key = uuid.uuid4().hex
                before = time.perf_counter()
                result = await client.post("/mutations/batch", headers=headers(index, key),
                                           json={"idempotency_key": key, "commands": commands})
                durations[f"batch_{index}"] = round(time.perf_counter() - before, 3)
                assert result.status_code == 200, result.text
                return result.json()

            async def submit_ledger():
                before = time.perf_counter()
                result = await client.post("/financial-ledgers/commit", headers=headers(3, ledger_key), json=ledger_command)
                durations["ledger_3"] = round(time.perf_counter() - before, 3)
                assert result.status_code == 200, result.text
                return result.json()

            submitted = await asyncio.gather(submit_batch(1, paste), submit_batch(2, contracts), submit_ledger())
            evidence["submit_seconds"] = durations
            assert [len(item["mutations"]) for item in submitted[:2]] == [10, 5]
            # A failed stale paste does not commit its valid first cell.
            invalid = [command("split_row", first_rows[0]["row_id"], "project-1", "recognized_cost_code", "01-01-0010", 2),
                       command("split_row", first_rows[1]["row_id"], "project-1", "recognized_cost_code", "01-01-0010", 1)]
            key = uuid.uuid4().hex
            rejected = await client.post("/mutations/batch", headers=headers(1, key), json={"idempotency_key": key, "commands": invalid})
            assert rejected.status_code == 409, rejected.text
            key = uuid.uuid4().hex
            denied = await client.post("/mutations/batch", headers=headers(5, key), json={"idempotency_key": key, "commands": invalid[:1]})
            assert denied.status_code == 403, denied.text
            health_times, read_times, completed = [], [], []
            work_finished = asyncio.Event()

            async def observe():
                while not work_finished.is_set():
                    before = time.perf_counter()
                    health = await client.get("/health", headers=headers(4))
                    health_times.append(time.perf_counter() - before)
                    assert health.status_code == 200
                    before = time.perf_counter()
                    read = await client.get("/read-models/cost-summary?project_ids=project-4", headers=headers(4))
                    read_times.append(time.perf_counter() - before)
                    assert read.status_code == 200, read.text
                    await asyncio.sleep(0.025)

            async def drain():
                while True:
                    result = await run_one()
                    completed.extend(result.items)
                    assert all(item.status == "succeeded" for item in result.items), result
                    async with repository._pool.connection() as conn:
                        pending = await (await conn.execute("select count(*) as n from business_compute_jobs where status in ('queued','leased','running','failed')")).fetchone()
                    if not pending["n"]:
                        return
                    await asyncio.sleep(0.01)

            before = time.perf_counter()
            observer = asyncio.create_task(observe())
            try:
                async with asyncio.timeout(90):
                    await asyncio.gather(drain(), drain())
            finally:
                work_finished.set()
                await observer
            evidence.update(publish_seconds=round(time.perf_counter() - before, 3), jobs_completed=len(completed),
                            health_samples=len(health_times), health_max_seconds=round(max(health_times), 3),
                            read_samples=len(read_times), read_max_seconds=round(max(read_times), 3))
            async with repository._pool.connection() as conn:
                updated = await (await conn.execute("select recognized_cost_code from split_rows where row_id=any(%s)",
                                                   ([row["row_id"] for row in first_rows],))).fetchall()
                assert len(updated) == 10 and {row["recognized_cost_code"] for row in updated} == {"01-01-0020"}
                contract = await (await conn.execute("select sum(split_amount) as amount from cloud_contract_ledger_lines where project_id='project-2'")).fetchone()
                assert contract["amount"] == 600
                ledger = await (await conn.execute("select jsonb_array_length(ledger_lines) as n from business_financial_ledgers where project_id='project-3'")).fetchone()
                assert ledger["n"] == 20
                counts = await (await conn.execute("select recognized_project_id as project,sum(split_amount) as amount "
                                                  "from business_flow_projection_leaf_rows where is_leaf group by recognized_project_id")).fetchall()
                assert {row["project"]: float(row["amount"]) for row in counts} == {f"project-{i}": 2190.0 for i in range(1, 6)}
                heads = await (await conn.execute("select * from business_project_analysis_heads order by project_id")).fetchall()
                assert len(heads) == 5
                metadata = await (await conn.execute("select project_ids,request_scope from business_compute_jobs "
                                                    "where status='succeeded' and job_id not like 'load-baseline-%'")).fetchall()
                assert metadata and all(isinstance(row["request_scope"].get("dependency_global"), bool) for row in metadata)
                assert not any(row["request_scope"]["dependency_global"] for row in metadata)
            for index in range(1, 6):
                read = await client.get(f"/read-models/cost-summary?project_ids=project-{index}", headers=headers(index))
                assert read.status_code == 200, read.text
            # Cancel an actual worker after it reaches the final publication
            # row lock. Its prepared data must roll back with no half output.
            cancel_key = uuid.uuid4().hex
            cancel_command = {"operation": "upsert", "entity_type": "cost_code_override",
                "entity_id": "project-4:01-01-0000:unincurred", "base_revision": 0,
                "client_mutation_id": cancel_key,
                "payload": {"project_id": "project-4", "cost_code": "01-01-0000", "cost_code_level": 2,
                            "field_key": "unincurred", "new_value": "17"}}
            mutation = await client.post("/mutations", headers=headers(4, cancel_key), json=cancel_command)
            assert mutation.status_code == 200, mutation.text
            cancel_job = mutation.json()["queued_jobs"][0]["job_id"]
            async with repository._pool.connection() as blocker:
                await blocker.execute("select revision from business_projection_revisions where projection_key='project_rollup' for update")
                blocker_pid = (await (await blocker.execute("select pg_backend_pid() as pid")).fetchone())["pid"]
                task = asyncio.create_task(run_one(cancel_job))
                try:
                    async with asyncio.timeout(10):
                        while True:
                            async with repository._pool.connection() as observer_conn:
                                waiting = await (await observer_conn.execute(
                                    "select exists(select 1 from pg_stat_activity where %s=any(pg_blocking_pids(pid))) as waiting",
                                    (blocker_pid,),
                                )).fetchone()
                            if waiting["waiting"]:
                                break
                            await asyncio.sleep(0.01)
                        cancelled = await client.post(f"/jobs/{cancel_job}/cancel", headers=headers(4))
                        assert cancelled.status_code == 200, cancelled.text
                        result = await task
                        assert len(result.items) == 1 and result.items[0].status == "cancelled", result
                finally:
                    await blocker.rollback()
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            async with repository._pool.connection() as conn:
                after = await (await conn.execute("select * from business_project_analysis_heads order by project_id")).fetchall()
                assert after == heads
                output = await (await conn.execute("select count(*) as n from business_project_rollup_outputs where job_id=%s", (cancel_job,))).fetchone()
                assert output["n"] == 0
            evidence["cancelled_at_publication_no_partial_output"] = True
    finally:
        stop.set()
        await sampler
        evidence["peak_python_rss_bytes"] = max(memory)
        evidence["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        print("LOAD_ACCEPTANCE " + json.dumps(evidence, sort_keys=True))
        provider.close()
        await repository._pool.close()


def test_scoped_flow_cursor_survives_other_project_and_advances_when_scope_becomes_empty(postgres_dsn):  # noqa: F811
    from business_api.models import MutationBatchRequest, MutationDryRunRequest
    from business_api.read_models import InvalidReadModelCursor

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = PostgresReadModelProvider(postgres_dsn)
        control = PostgresJobRuntimeControl(repository._pool, lease_seconds=120)
        user = UserContext(user_id="scope-generation-admin", role="admin")

        async def run_one(job_id):
            async with repository._pool.connection() as conn:
                return await run_compute_projection_jobs(conn, max_jobs=1, target_job_id=job_id,
                    worker_id="flow-scope-test", control=control, lease_seconds=120)

        async def edit_rows(rows, field, value):
            commands = [MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                expected_revision=1, base_revision=1, field_key=field, client_mutation_id=uuid.uuid4().hex,
                payload={"project_id": row["recognized_project_id"], "row_id": row["row_id"], "field_key": field, "new_value": value})
                for row in rows]
            result = await repository.commit_mutation_batch(
                MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands), user=user,
                operation_id=uuid.uuid4().hex, diagnostics_id="scoped-flow-generation")
            job_ids = list(dict.fromkeys(job["job_id"] for mutation in result["mutations"] for job in mutation["queued_jobs"]))
            # Batch responses retain cancelled coalesced receipts; the durable
            # worker validates the retained dependency order and resolves them.
            async with repository._pool.connection() as conn:
                run = await run_compute_projection_jobs(conn, max_jobs=len(job_ids), target_job_ids=job_ids,
                    worker_id="flow-scope-test", control=control, lease_seconds=120)
            assert run.items and all(item.status == "succeeded" for item in run.items), run

        async def page(cursor=""):
            return await asyncio.to_thread(provider.complete_flow_projection, project_ids=("project-1",), limit=1, cursor=cursor)

        try:
            await _seed_load(repository)
            await _baseline_jobs(repository, run_one)
            first = await page()
            assert first["total_count"] == 20 and first["has_more"]
            old_cursor = first["next_cursor"]
            async with repository._pool.connection() as conn:
                a_rows = await (await conn.execute("select row_id,recognized_project_id from business_flow_projection_leaf_rows "
                    "where is_leaf and recognized_project_id='project-1' order by row_id")).fetchall()
                b_rows = await (await conn.execute("select row_id,recognized_project_id from business_flow_projection_leaf_rows "
                    "where is_leaf and recognized_project_id='project-2' order by row_id limit 1")).fetchall()
            await edit_rows(b_rows, "recognized_cost_code", "01-01-0020")
            second = await page(old_cursor)
            assert second["output_revision"] == first["output_revision"]
            assert second["logical_hash"] == first["logical_hash"]
            assert second["authoritative_footer"] == first["authoritative_footer"]
            assert second["details"][0]["row_id"] != first["details"][0]["row_id"]
            status = await asyncio.to_thread(provider.scope_status_flow_identity,
                scope_key="__org__", authorized_project_ids=("project-1",), explicit_project_scope=True,
                expected_output_revision=str(first["output_revision"]))
            assert status["flow_count"] == 20
            # Moving every flow out is a real authorized edit, not deletion of
            # evidence. The now-empty active project's head must still advance.
            await edit_rows(a_rows, "recognized_project_name", "Load Project 2")
            with pytest.raises(InvalidReadModelCursor):
                await page(old_cursor)
            empty = await page()
            assert empty["total_count"] == 0 and not empty["details"]
            assert empty["output_revision"] > first["output_revision"]
            status = await asyncio.to_thread(provider.scope_status_flow_identity,
                scope_key="project-1", authorized_project_ids=("project-1",),
                expected_output_revision=str(empty["output_revision"]))
            assert status["flow_count"] == 0
        finally:
            provider.close()
            await repository._pool.close()

    _run_async(scenario())
