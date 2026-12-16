"""Real worker/source replays retain business inputs and dependency generations."""

import hashlib
import importlib.util
import json
import os
import sys
import uuid
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest
from psycopg import sql

from business_api.impact import ImpactGraph
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from tests.owned_test_container import OwnedTestContainer, cleanup_containers
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_master_edit_history_postgres import _commit
from tests.test_postgres_ramp_reconciliation import _bind_request, _request, _row
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn
_current_compute_functions = None


def test_reused_matcher_has_distinct_policy_and_rejects_wrong_source_pair(monkeypatch):
    from business_api import compute_projection_jobs, postgres_repository
    from business_api import vendor_supplier_jobs as module

    assert module.VENDOR_RECOGNITION_SCHEMA_VERSION == "vendor_names.v16"
    assert module.require_recognition_runtime_policy() == "vendor_names.v16"
    for previous in ("vendor_names.v3", "vendor_names.v4", "vendor_names.v5", "vendor_names.v6", "vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15"):
        with monkeypatch.context() as patch:
            patch.setattr(module, "VENDOR_RECOGNITION_SCHEMA_VERSION", previous)
            with pytest.raises(RuntimeError, match="actual matcher sources"):
                module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        patch.setattr(module, "VENDOR_RECOGNITION_SCHEMA_VERSION", "vendor_names.v12")
        with pytest.raises(RuntimeError, match="supplier evidence source"):
            module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        patch.setattr(module, "VENDOR_RECOGNITION_SCHEMA_VERSION", "vendor_names.v13")
        with pytest.raises(RuntimeError, match="Ramp evidence source"):
            module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        expected, = module._POLICY_MATCHER_HASHES["vendor_names.v16"]
        assert len(expected) == 4
        for index in range(len(expected)):
            modified = (*expected[:index], "0" * 64, *expected[index + 1:])
            patch.setitem(module._POLICY_MATCHER_HASHES, "vendor_names.v16", {modified})
            with pytest.raises(RuntimeError, match="actual matcher sources"):
                module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        patch.setitem(module._SUPPLIER_EVIDENCE_HASHES, "vendor_names.v16", "0" * 64)
        with pytest.raises(RuntimeError, match="supplier evidence source"):
            module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        patch.setattr(module, "_V14_RAMP_EVIDENCE_SHA256", "0" * 64)
        with pytest.raises(RuntimeError, match="Ramp evidence source"):
            module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        patch.setattr(module, "_V8_LINKED_SUPPLIER_SHA256", "0" * 64)
        with pytest.raises(RuntimeError, match="linked supplier source"):
            module.require_recognition_runtime_policy()
    with monkeypatch.context() as patch:
        for version in ("vendor_names.v2", "vendor_names.v16"):
            _policy_runtime(patch, version)
            runner = postgres_repository.run_compute_projection_jobs
            assert runner is compute_projection_jobs.run_compute_projection_jobs
            assert runner.__globals__["claim_compute_job"] is compute_projection_jobs.claim_compute_job
            assert runner.__globals__["VENDOR_RECOGNITION_SCHEMA_VERSION"] == version
            from costflow.integrations.source_flow_evidence import source_supplier_name

            assert source_supplier_name({"source_key": "ramp", "payee": "The Recipient A"}) == "The Recipient A"


def _policy_runtime(monkeypatch, version, *, load_matcher=True):
    from business_api import compute_projection_jobs, postgres_repository, vendor_supplier_jobs

    # Current evidence adapters use current project helpers, not the retained
    # vendor matcher. Bind those imports before replacing the matcher module.
    importlib.import_module("costflow.integrations.source_flow_evidence")

    global _current_compute_functions
    names = ("ensure_required_projection_bootstrap_jobs", "claim_compute_job", "run_compute_projection_jobs")
    if _current_compute_functions is None:
        _current_compute_functions = {name: getattr(compute_projection_jobs, name) for name in names}
    monkeypatch.setattr(vendor_supplier_jobs, "VENDOR_RECOGNITION_SCHEMA_VERSION", version)
    monkeypatch.setattr(compute_projection_jobs, "VENDOR_RECOGNITION_SCHEMA_VERSION", version)
    if not load_matcher:
        return
    canonical = Path(__file__).resolve().parents[1]
    if version == "vendor_names.v2":
        previous = os.environ.get("COSTFLOW_TEST_PREVIOUS_VENDOR_MATCHER_ROOT") or str(
            canonical / "tests/fixtures/retained_policy_v2")
        master = os.environ.get("COSTFLOW_TEST_PREVIOUS_SUPPLIER_MASTER") or str(
            Path(previous) / "business_api/supplier_master.py")
        assert previous and master, "the hash-verified retained rollback artifact is required"
        root = Path(previous)
        paths = [root / "costflow/project_map.py", root / "costflow/services/supplier_identity.py", Path(master)]
        hashes = ["46b2c8abeb4b71da732b6935c2e3fd6664bfe2fdd719fed42e8043393ba1fbaf",
                  "31c877ffe04ecab18a6c3f5124396b24c474f7b27b8d2c4005e28b5cc5b28902",
                  "1542c9c8651d7b88684339e5c751b5ec62d01f950183bf8a6f15281fa520d275"]
    else:
        paths = [canonical / "costflow/project_map.py", canonical / "costflow/services/supplier_identity.py",
                 canonical / "business_api/supplier_master.py"]
        hashes = ["b92c7d89f86ec20d235a03074adcb79a4f011d5d13d07720d42f8092840ad916",
                  "d6e7c7de2ff2066e5b1d82be5e2be27ac4fdb1a37ee084f8fad6c660a9c56784", None]
    for name, path, expected in zip(("costflow.project_map", "costflow.services.supplier_identity", "business_api.supplier_master"),
                                    paths, hashes, strict=True):
        if not path.exists() and path.is_relative_to(canonical / "tests/fixtures/retained_policy_v2"):
            path = path.with_suffix(".py.snapshot")
        actual = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        assert expected is None or actual == expected
        spec = importlib.util.spec_from_file_location(name, path, loader=SourceFileLoader(name, str(path)))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        monkeypatch.setattr(sys.modules[name.rpartition(".")[0]], name.rpartition(".")[2], module, raising=False)
        print("ACTUAL_POLICY_MATCHER", version, name, str(path), actual)
    assert vendor_supplier_jobs.require_recognition_runtime_policy() == version
    if version == "vendor_names.v2":
        previous_compute = os.environ.get("COSTFLOW_TEST_PREVIOUS_COMPUTE_MODULE") or str(
            canonical / "tests/fixtures/retained_policy_v2/business_api/compute_projection_jobs.py")
        expected = os.environ.get("COSTFLOW_TEST_PREVIOUS_COMPUTE_SHA256") or (
            "3eb5152ab6b7123490ab647f6a186ab5beeaa1fd4e35c2c423cfb2523a5bd170")
        assert previous_compute and expected, "the retained rollback consumer artifact is required"
        path = Path(previous_compute)
        if not path.exists() and path.is_relative_to(canonical / "tests/fixtures/retained_policy_v2"):
            path = path.with_suffix(".py.snapshot")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
        spec = importlib.util.spec_from_file_location(
            "business_api._previous_policy_compute", path,
            loader=SourceFileLoader("business_api._previous_policy_compute", str(path)),
        )
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        for name in names:
            monkeypatch.setattr(compute_projection_jobs, name, getattr(module, name))
        print("ACTUAL_ROLLBACK_CONSUMER", str(path), expected)
    else:
        for name, function in _current_compute_functions.items():
            monkeypatch.setattr(compute_projection_jobs, name, function)
    # The repository imports its runner by value; switch that alias as well so
    # policy replays never combine the current runner with retained claim code.
    monkeypatch.setattr(
        postgres_repository, "run_compute_projection_jobs", compute_projection_jobs.run_compute_projection_jobs
    )


async def _policy_jobs(repository):
    from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs

    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            queued = await ensure_required_projection_bootstrap_jobs(cur)
            await cur.execute("select job_id,operation_id,request_scope,project_ids from business_compute_jobs "
                              "where job_type='rebuild_vendor_resolution' and status='queued' order by created_at")
            jobs = await cur.fetchall()
    return queued, jobs


async def _seed_old_policy(repository, monkeypatch, *, payee="The Recipient A", manual_vendor=False):
    from costflow.schema import record_id_for_key
    from tests.test_project_analysis_outputs_postgres import _seal_source_inputs

    _policy_runtime(monkeypatch, "vendor_names.v2")
    await _seed(repository, seed_profile=False)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                              "values('local','project-1','yes')")
            await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name,is_supplemental) "
                              "values('local','legacy-auto','The Recipient A',true)")
            await cur.execute("update source_transactions set payee=%s where record_key='published-1'", (payee,))
            await cur.execute("update business_vendor_resolution_rows set recognized_vendor_id='legacy-auto',"
                              "recognized_vendor_name='The Recipient A' where record_key='published-1'")
            if payee != "The Recipient A":
                await cur.execute("update business_vendor_resolution_rows set recognized_vendor_id='',"
                    "recognized_vendor_name='',recognized_vendor_state='unmatched' where record_key='published-1'")
            if manual_vendor:
                for column, value in (("recognized_vendor_id", "B"),
                                      ("recognized_vendor_name", "Manual Recipient B")):
                    await cur.execute('insert into cell_state(record_id,"column",value,is_user_modified,is_deleted,updated_at) '
                                      "values(%s,%s,%s,1,0,1)",
                                      (record_id_for_key("published-2"), column, value))
            await _seal_source_inputs(cur)
    queued, jobs = await _policy_jobs(repository)
    assert queued and len(jobs) == 1
    initial = await repository.run_queued_compute_jobs(max_jobs=10)
    assert initial.items and all(item.status == "succeeded" for item in initial.items), initial
    async with repository._pool.connection() as conn:
        rows = await (await conn.execute("select to_jsonb(r)-array['output_revision','created_at','updated_at'] as state "
            "from business_vendor_resolution_rows r order by source_key,record_key")).fetchall()
        if payee == "The Recipient A":
            assert rows[0]["state"]["recognized_vendor_id"] == "legacy-auto"
            from costflow.services.supplier_identity import supplier_resolver

            masters = await (await conn.execute("select * from cloud_vendor_master where is_deleted=0")).fetchall()
            assert supplier_resolver(masters).resolve(payee).vendor_id == "legacy-auto"
    return [r["state"] for r in rows]


async def _policy_group_amounts(repository):
    async with repository._pool.connection() as conn:
        rows = await (await conn.execute("select vendor_id,sum(split_amount) as amount from business_supplier_rollup_rows "
            "where project_id='project-1' group by vendor_id order by vendor_id")).fetchall()
    return {r["vendor_id"]: r["amount"] for r in rows}


async def _upgrade_policy(repository, monkeypatch):
    _policy_runtime(monkeypatch, "vendor_names.v16")
    queued, jobs = await _policy_jobs(repository)
    assert queued == ("rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups")
    assert len(jobs) == 1 and jobs[0]["request_scope"]["recognition_policy_upgrade"] is True
    assert jobs[0]["project_ids"] == []  # The policy producer retains the global dependency fence.
    deferred, retained = await _policy_jobs(repository)
    assert deferred == () and [j["job_id"] for j in retained] == [jobs[0]["job_id"]]
    result = await repository.run_queued_compute_jobs(max_jobs=10)
    assert result.items and all(item.status == "succeeded" for item in result.items), result
    return jobs[0]


async def _queue_policy_compensation(repository, target, *, scope=None):
    from types import SimpleNamespace

    from business_api.file_imports import _queue_jobs
    from business_api.models import ComputeJobStartRequest

    if scope is None:
        async with repository._pool.connection() as conn:
            row = await (await conn.execute("select payload from business_mutations where entity_key=%s",
                (f"vendor-policy:{target}:manifest",))).fetchone()
        body = ComputeJobStartRequest(job_type="rebuild_vendor_resolution", idempotency_key="compensate-" + target,
            payload={"recognition_compensates_job_id": target, "expected_revision": row["payload"]["after_revision"]})
        user = UserContext(user_id="policy-admin", role="super_admin")
        first = await repository.queue_compute_job(body, user=user, operation_id=uuid.uuid4().hex, diagnostics_id="policy-test")
        replay = await repository.queue_compute_job(body, user=user, operation_id=uuid.uuid4().hex, diagnostics_id="policy-repeat")
        assert replay.job_id == first.job_id
        return [SimpleNamespace(job_id=first.job_id)]

    operation = "policy-compensation-" + uuid.uuid4().hex
    audit = uuid.uuid4().hex
    impact = ImpactGraph().resolve("upsert", "vendor_master").model_copy(update={
        "compute_jobs": ["rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"]})
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
                entity_key,operation,entity_type,entity_id,base_revision,revision,payload,impact)
                values(%s,%s,'synthetic-policy-recovery','system:synthetic-policy-test',%s,
                'compensate','vendor_resolution',%s,0,0,'{}'::jsonb,'{}'::jsonb)""",
                (audit, operation, operation, target))
            jobs = await _queue_jobs(cur, impact, audit_id=audit, operation_id=operation,
                diagnostics_id="synthetic-policy-recovery", source_detail="synthetic policy compensation",
                rows_imported=0, rows_skipped=0, request_scope=scope if scope is not None else {
                    "bootstrap": True, "recognition_compensates_job_id": target})
    return jobs


@pytest.mark.parametrize("manual_vendor", [False, True])
def test_policy_upgrade_compensates_exactly_without_master_changes(postgres_dsn, monkeypatch, manual_vendor):
    async def scenario():
        from business_api import vendor_supplier_jobs as module

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            before = await _seed_old_policy(repository, monkeypatch, manual_vendor=manual_vendor)
            if manual_vendor:
                assert (before[1]["recognized_vendor_id"], before[1]["recognized_vendor_name"],
                        before[1]["recognized_vendor_state"]) == ("B", "Manual Recipient B", "user")
            old_groups = await _policy_group_amounts(repository)
            assert old_groups.get("legacy-auto") == 50 and old_groups.get("A", 0) == 0
            assert sum(old_groups.values()) == 70
            inputs = ("source_transactions", "cloud_vendor_master", "business_flow_projection_leaf_rows", "cell_state", "split_rows")
            protected = await _business_hashes(repository, inputs)
            target = await _upgrade_policy(repository, monkeypatch)
            assert await _business_hashes(repository, inputs) == protected
            new_groups = await _policy_group_amounts(repository)
            assert new_groups.get("A") == 50 and new_groups.get("legacy-auto", 0) == 0
            assert sum(new_groups.values()) == 70
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select record_key,recognized_vendor_id,recognized_vendor_name,"
                                                "recognized_vendor_state from business_vendor_resolution_rows "
                                                "order by record_key")).fetchall()
                assert rows[0]["recognized_vendor_id"] == "A"
                if manual_vendor:
                    assert (rows[1]["recognized_vendor_id"], rows[1]["recognized_vendor_name"],
                            rows[1]["recognized_vendor_state"]) == ("B", "Manual Recipient B", "user")
                counts = await (await conn.execute("select count(*) as n from business_mutations "
                    "where entity_key=%s", (f"vendor-policy:{target['job_id']}:manifest",))).fetchone()
                assert counts["n"] == 1
            # The existing authenticated repository producer owns scope and
            # dependent jobs. The new runtime cannot claim old-runtime work.
            jobs = await _queue_policy_compensation(repository, target["job_id"])
            waiting = await repository.run_queued_compute_jobs(max_jobs=10)
            assert waiting.attempted == 0 and waiting.items == []
            # Same persisted operation, but not claimed: reject and roll back
            # the complete transaction, including its dependency guard.
            with pytest.raises(RuntimeError, match="claimed persisted job"):
                async with repository._pool.connection() as conn:
                    job = await (await conn.execute("select * from business_compute_jobs where job_id=%s", (jobs[0].job_id,))).fetchone()
                    job = dict(job)
                    await module.rebuild_vendor_resolution(conn.cursor(), job)
            _policy_runtime(monkeypatch, "vendor_names.v2")
            deferred, pending = await _policy_jobs(repository)
            assert deferred == () and [r["job_id"] for r in pending] == [jobs[0].job_id]
            restored = await repository.run_queued_compute_jobs(max_jobs=10)
            assert restored.items and all(item.status == "succeeded" for item in restored.items), restored
            assert await _business_hashes(repository, inputs) == protected
            assert await _policy_group_amounts(repository) == old_groups
            print("POLICY_GROUP_AMOUNTS", json.dumps({"before": old_groups, "upgraded": new_groups,
                "restored": await _policy_group_amounts(repository)}, default=str))
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select to_jsonb(r)-array['output_revision','created_at','updated_at'] as state "
                    "from business_vendor_resolution_rows r order by source_key,record_key")).fetchall()
                assert [r["state"] for r in rows] == before
                print("POLICY_UID_TRANSITION", before[0]["recognized_vendor_id"], "A", rows[0]["state"]["recognized_vendor_id"])
                prior = await _business_hashes(repository, inputs + ("business_vendor_resolution_rows", "business_supplier_rollup_rows"))
                replay = await module.rebuild_vendor_resolution(conn.cursor(), {"job_id": jobs[0].job_id})
                assert replay.output_revision > 1
                assert await _business_hashes(repository, inputs + ("business_vendor_resolution_rows", "business_supplier_rollup_rows")) == prior
            assert await _policy_jobs(repository) == ((), [])
            repeated = await _queue_policy_compensation(repository, target["job_id"])
            assert repeated[0].job_id == jobs[0].job_id
            assert await _policy_jobs(repository) == ((), [])
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("manual_vendor", [False, True])
def test_policy_compensation_container_roundtrip_and_two_runtime_claims(postgres_dsn, monkeypatch, manual_vendor):
    """Use pinned real Linux consumers against the original synthetic PG fixture."""
    import asyncio
    import re
    import subprocess

    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    forward = os.environ.get("COSTFLOW_TEST_FORWARD_POLICY_IMAGE", "")
    rollback = os.environ.get("COSTFLOW_TEST_ROLLBACK_POLICY_IMAGE", "")
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", image) for image in (forward, rollback))
    # Bind the actual owned disposable database, not a historical bridge IP
    # that Docker may now have assigned to a different container.
    container_id = os.environ.get("COSTFLOW_TEST_CONTAINER_PG_ID", "")
    container_name = os.environ.get("COSTFLOW_TEST_CONTAINER_PG_NAME", "")
    assert re.fullmatch(r"[0-9a-f]{64}", container_id), "exact isolated database container ID required"
    assert re.fullmatch(r"costflow-profile-(?:gate|delta)-[A-Za-z0-9-]+", container_name)
    inspected = json.loads(subprocess.check_output([
        "docker", "inspect", "--format",
        '{"id":"{{.Id}}","name":"{{.Name}}","running":{{.State.Running}},'
        '"network":{{json .NetworkSettings.Networks}},"ports":{{json .NetworkSettings.Ports}}}',
        container_id,
    ], text=True))
    assert inspected["id"] == container_id and inspected["name"] == "/" + container_name
    assert inspected["running"] is True and set(inspected["network"]) == {"bridge"}
    host = inspected["network"]["bridge"]["IPAddress"]
    import ipaddress

    assert ipaddress.ip_address(host).is_private
    binding = conninfo_to_dict(postgres_dsn)
    assert binding["dbname"] == "costflow_shadow" and binding["user"] == "costflow_business"
    assert re.fullmatch(r"-c search_path=costflow_lane_a_[0-9a-f]+", binding["options"])
    assert binding.get("hostaddr", binding.get("host")) == "127.0.0.1"
    assert inspected["ports"]["5432/tcp"] == [
        {"HostIp": "127.0.0.1", "HostPort": str(binding["port"])}
    ]
    import psycopg

    with psycopg.connect(postgres_dsn) as connection:
        assert str(connection.execute("select inet_server_addr()").fetchone()[0]) == host
    # The host's loopback hint must not survive inside the Linux consumer.
    # Host libpq can read a process-only password so fixture failure reports
    # need not embed it in the DSN. The isolated consumer receives it on stdin.
    password = os.environ.get("PGPASSWORD") or binding.get("password")
    container_dsn = make_conninfo(postgres_dsn, host=host, hostaddr=host, port="5432",
                                  **({"password": password} if password else {}))
    assert conninfo_to_dict(container_dsn)["hostaddr"] == host
    # The retained production images include the already-deployed owner view;
    # initialize that exact existing migration in this disposable schema too.
    schema = binding["options"].split("=", 1)[1]
    migration = Path(os.environ.get("COSTFLOW_TEST_PROJECT_DIRECTORY_SCHEMA_SQL") or (
        Path(__file__).parent / "fixtures/project_directory_production.sql"
    )).read_bytes()
    assert hashlib.sha256(migration).hexdigest() == "5dfe2b6a2fe28d37af3e19c5550f7c52d30ddff9989bf00b363f575e80694ac5"
    # The common isolated fixture already applies these exact retained definitions.
    # Do not create the same objects a second time or patch the production schema.
    with psycopg.connect(postgres_dsn) as connection:
        assert connection.execute("select current_database()").fetchone()[0] == "costflow_shadow"
        for relation in ("business_api_entity_bindings", "cloud_legacy_project_owners",
                         "business_project_source_owners"):
            assert connection.execute("select to_regclass(%s)", (f"{schema}.{relation}",)).fetchone()[0]
    script = r'''
import asyncio,hashlib,json,re,sys
from pathlib import Path
sys.path.insert(0,'/app')
from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs,run_compute_projection_jobs
from business_api.job_control import PostgresJobRuntimeControl
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.vendor_supplier_jobs import require_recognition_runtime_policy
settings=json.loads(sys.stdin.readline())
assert require_recognition_runtime_policy()==settings['policy']
for path,expected in settings['pins'].items():
    assert hashlib.sha256(Path('/app',path).read_bytes()).hexdigest()==expected
async def main():
    repository=PostgresBusinessRepository(settings['dsn'])
    try:
        async with repository._pool.connection() as connection:
            target=await (await connection.execute('select current_database() as db,current_user as role,current_schema() as schema')).fetchone()
            assert target['db']=='costflow_shadow' and target['role']=='costflow_business'
            assert re.fullmatch(r'costflow_lane_a_[0-9a-f]+',target['schema'])
            await connection.commit()
            print('READY '+settings['policy'],flush=True)
            assert sys.stdin.readline().strip()=='BOOTSTRAP'
            async with connection.cursor() as cur:
                queued=await ensure_required_projection_bootstrap_jobs(cur)
            await connection.commit()
            print('BOOTSTRAP '+json.dumps(list(queued)),flush=True)
            command=sys.stdin.readline().strip()
            async def run():
                return await run_compute_projection_jobs(connection,max_jobs=10,
                    worker_id='container-'+settings['policy'],control=PostgresJobRuntimeControl(repository._pool))
            if command=='PREFLIGHT':
                result=await run()
                print('PREFLIGHT '+result.model_dump_json(),flush=True)
                command=sys.stdin.readline().strip()
            assert command=='RUN'
            result=await run()
            print('RESULT '+result.model_dump_json(),flush=True)
            command=sys.stdin.readline().strip()
            if command=='QUEUE_COMPENSATION':
                from uuid import uuid4
                from business_api.models import ComputeJobStartRequest, UserContext
                target_id=result.items[0].job_id
                row=await (await connection.execute("select payload from business_mutations where entity_key=%s",
                    (f"vendor-policy:{target_id}:manifest",))).fetchone()
                body=ComputeJobStartRequest(job_type='rebuild_vendor_resolution',idempotency_key='compensate-'+target_id,
                    payload={'recognition_compensates_job_id':target_id,'expected_revision':row['payload']['after_revision']})
                actor=UserContext(user_id='policy-admin',role='super_admin')
                first=await repository.queue_compute_job(body,user=actor,operation_id=uuid4().hex,diagnostics_id='policy-test')
                retry=await repository.queue_compute_job(body,user=actor,operation_id=uuid4().hex,diagnostics_id='policy-repeat')
                assert first.job_id==retry.job_id
                print('QUEUED '+first.job_id,flush=True)
                command=sys.stdin.readline().strip()
            if command=='POLL':
                assert result.attempted==0
                print('IDLE_CLAIM_REPOLL '+settings['policy'],flush=True)
                result=await run()
                print('RESULT '+result.model_dump_json(),flush=True)
                command=sys.stdin.readline().strip()
            assert command=='EXIT'
    finally:
        await repository._pool.close()
asyncio.run(main())
'''

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        children = []

        async def line(process, prefix):
            while True:
                output = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout=60)
                assert output, f"container exited before {prefix}; exit={process.poll()}"
                print("CONTAINER", output.rstrip())
                if output.startswith(prefix + " "):
                    return output[len(prefix) + 1:].strip()

        def signal(process, value):
            process.stdin.write(value + "\n")
            process.stdin.flush()

        async def start(image, policy, pins):
            name = "costflow-test-policy-" + uuid.uuid4().hex
            owned = OwnedTestContainer(name=name, image_id=image, labels={}, purpose="policy")
            children.append((owned, None))
            owned.create(["docker", "create", "--pull=never", "--name", name, "-i", "--read-only", "--cap-drop", "ALL",
                "--memory", "512m", "--cpus", "1", "--network", "bridge", "--entrypoint", "python",
                image, "-B", "-I", "-u", "-c", script])
            process = owned.start_attached()
            children[-1] = (owned, process)
            signal(process, json.dumps({"dsn": container_dsn, "policy": policy, "pins": pins}))
            assert await line(process, "READY") == policy
            return process

        def pins(kind, image):
            root = Path(os.environ.get("COSTFLOW_TEST_POLICY_OVERLAY_ROOT") or (
                Path(__file__).parent / "fixtures/retained_policy_images"
            ))
            directory = root / kind
            provenance = json.loads((directory / "provenance.json").read_text())
            assert provenance["image"] == image
            values = json.loads((directory / "source-pins.json").read_text())
            required = {"costflow/project_map.py", "costflow/services/supplier_identity.py",
                        "business_api/supplier_master.py", "business_api/compute_projection_jobs.py",
                        "business_api/vendor_supplier_jobs.py"}
            assert required <= values.keys() and len(values) == provenance["files"]
            return {name: value["after"] for name, value in values.items()}

        try:
            before = await _seed_old_policy(repository, monkeypatch, manual_vendor=manual_vendor)
            if manual_vendor:
                assert (before[1]["recognized_vendor_id"], before[1]["recognized_vendor_name"],
                        before[1]["recognized_vendor_state"]) == ("B", "Manual Recipient B", "user")
            old_groups = await _policy_group_amounts(repository)
            inputs = ("source_transactions", "cloud_vendor_master", "business_flow_projection_leaf_rows", "cell_state", "split_rows")
            protected = await _business_hashes(repository, inputs)
            new = await start(forward, "vendor_names.v5", pins("recognition-policy-forward-overlay", forward))
            signal(new, "BOOTSTRAP")
            assert json.loads(await line(new, "BOOTSTRAP")) == [
                "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"]
            signal(new, "RUN")
            upgrade = json.loads(await line(new, "RESULT"))
            assert len(upgrade["items"]) == 3 and all(row["status"] == "succeeded" for row in upgrade["items"])
            assert await _policy_group_amounts(repository) == {"A": 50, "B": 20}
            if manual_vendor:
                async with repository._pool.connection() as connection:
                    row = await (await connection.execute("select recognized_vendor_id,recognized_vendor_name,"
                        "recognized_vendor_state from business_vendor_resolution_rows where record_key='published-2'")).fetchone()
                assert (row["recognized_vendor_id"], row["recognized_vendor_name"],
                        row["recognized_vendor_state"]) == ("B", "Manual Recipient B", "user")
            # The retained forward image runs v5. Only that real matching runtime may plan its undo.
            signal(new, "QUEUE_COMPENSATION")
            queued_job_id = await line(new, "QUEUED")
            signal(new, "EXIT")
            assert await asyncio.to_thread(new.wait, timeout=30) == 0
            new, old = await asyncio.gather(
                start(forward, "vendor_names.v5", pins("recognition-policy-forward-overlay", forward)),
                start(rollback, "vendor_names.v2", pins("recognition-policy-rollback-overlay", rollback)))
            for process in (new, old):
                signal(process, "BOOTSTRAP")
            assert await asyncio.gather(line(new, "BOOTSTRAP"), line(old, "BOOTSTRAP")) == ["[]", "[]"]
            signal(new, "PREFLIGHT")
            assert json.loads(await line(new, "PREFLIGHT"))["attempted"] == 0
            for process in (new, old):
                signal(process, "RUN")
            latest, restored = [json.loads(value) for value in await asyncio.gather(line(new, "RESULT"), line(old, "RESULT"))]
            async with repository._pool.connection() as connection:
                pending = await (await connection.execute("select job_type,status,attempts,not_before,request_scope,last_error "
                    "from business_compute_jobs where status<>'succeeded' order by created_at")).fetchall()
                print("CONTAINER_PENDING_DIAGNOSTIC", json.dumps(pending, default=str))
            assert latest["attempted"] == 0
            signal(new, "EXIT")
            assert await asyncio.to_thread(new.wait, timeout=30) == 0
            if restored["attempted"] == 0:
                # The original nonblocking claim mutex may be held by the
                # other real process. Only an observed no-claim may repoll;
                # preserve every job/key/attempt, as the normal worker does.
                assert len(pending) == 3 and all(row["status"] == "queued" and row["attempts"] == 0 for row in pending)
                signal(old, "POLL")
                restored = json.loads(await line(old, "RESULT"))
            assert len(restored["items"]) == 3 and all(row["status"] == "succeeded" for row in restored["items"])
            signal(old, "EXIT")
            for process in (new, old):
                assert await asyncio.to_thread(process.wait, timeout=30) == 0
            async with repository._pool.connection() as connection:
                rows = await (await connection.execute("select to_jsonb(r)-array['output_revision','created_at','updated_at'] as state "
                    "from business_vendor_resolution_rows r order by source_key,record_key")).fetchall()
                assert [row["state"] for row in rows] == before
                jobs = await (await connection.execute("select status,attempts,lease_owner from business_compute_jobs "
                    "where operation_id=(select operation_id from business_compute_jobs where job_id=%s)",
                    (queued_job_id,))).fetchall()
                assert len(jobs) == 3 and all(row["status"] == "succeeded" and row["attempts"] == 1 for row in jobs)
            assert await _policy_group_amounts(repository) == old_groups == {"B": 20, "legacy-auto": 50}
            assert await _business_hashes(repository, inputs) == protected
            print("CONTAINER_ROUNDTRIP_OK", forward, rollback, "legacy-auto->A->legacy-auto", "total=70")
        finally:
            primary_error = sys.exception()
            try:
                await asyncio.to_thread(cleanup_containers, children, primary_error)
            finally:
                prior_error = primary_error or sys.exception()
                try:
                    await repository._pool.close()
                except Exception as error:
                    if prior_error is None:
                        raise
                    prior_error.add_note(f"Repository cleanup also failed: {type(error).__name__}")
    _run_async(scenario())


def test_policy_compensation_uses_existing_http_auth_and_session_boundary(postgres_dsn, monkeypatch):
    async def scenario():
        import asyncio

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed_old_policy(repository, monkeypatch)
            target = await _upgrade_policy(repository, monkeypatch)
            async with repository._pool.connection() as conn:
                head = await (await conn.execute("select revision from business_projection_revisions "
                                                "where projection_key='vendor_resolution'")).fetchone()

            def http_requests():
                from fastapi.testclient import TestClient

                from business_api import create_app
                from business_api.app import _default_account_security
                from business_api.config import Settings

                class Auth:
                    role = "super_admin"
                    forced = False

                    async def user_from_bearer(self, token):
                        assert token in {"policy-admin", "policy-editor", "policy-other"}
                        return UserContext(user_id="other-user" if token == "policy-other" else "user-1",
                                           role=self.role if token == "policy-admin" else "editor",
                                           force_password_change=self.forced)

                auth = Auth()
                api_repository = PostgresBusinessRepository(postgres_dsn)
                app = create_app(Settings(min_client_version="2.2.0", business_db_dsn=postgres_dsn),
                    auth_backend=auth, repository=api_repository, account_security=_default_account_security(Settings()))
                base = {"X-CostFlow-Client-Version": "2.4.13"}
                # Use the original fixture's already-authorized session. No
                # session-table write or permission change is part of this test.
                admin = {**base, "Authorization": "Bearer policy-admin", "X-CostFlow-Actor-Session-Id": "session-1"}
                editor = {**base, "Authorization": "Bearer policy-editor", "X-CostFlow-Actor-Session-Id": "session-1"}
                body = {"job_type": "rebuild_vendor_resolution", "idempotency_key": "http-compensate-" + target["job_id"],
                    "payload": {"recognition_compensates_job_id": target["job_id"], "expected_revision": head["revision"]}}
                with TestClient(app) as client:
                    assert client.post("/jobs", json=body, headers=base).status_code == 401
                    assert client.post("/jobs", json=body, headers=editor).status_code == 403
                    assert client.post("/jobs", json=body, headers={**base, "Authorization": "Bearer policy-admin"}).status_code == 401
                    auth.forced = True
                    assert client.post("/jobs", json=body, headers=admin).status_code == 403
                    auth.forced = False
                    forged = {**body, "scope": {"recognition_runtime_policy": "vendor_names.v2"}}
                    assert client.post("/jobs", json=forged, headers=admin).status_code == 400
                    stale = {**body, "payload": {**body["payload"], "expected_revision": head["revision"] - 1}}
                    assert client.post("/jobs", json=stale, headers=admin).status_code == 409
                    first = client.post("/jobs", json=body, headers=admin)
                    assert first.status_code == 200, first.text
                    replay = client.post("/jobs", json=body, headers=admin)
                    assert replay.status_code == 200, replay.text
                    assert replay.json()["job_id"] == first.json()["job_id"]
                    auth.role = "editor"
                    assert client.post("/jobs", json=body, headers=admin).status_code == 403
                    auth.role = "super_admin"
                    foreign = client.post("/jobs", json=body, headers={**admin, "Authorization": "Bearer policy-other"})
                    assert foreign.status_code == 401 and foreign.json()["code"] == "session_unknown"
                    return first.json()["job_id"]

            primary = await asyncio.to_thread(http_requests)
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select job.job_type,job.status,job.attempts,job.request_scope,"
                    "origin.user_id from business_compute_jobs job join business_mutations origin using(audit_id) "
                    "where job.operation_id=(select operation_id from business_compute_jobs where job_id=%s)", (primary,))).fetchall()
                assert len(rows) == 3 and {r["user_id"] for r in rows} == {"user-1"}
                assert all(r["status"] == "queued" and r["attempts"] == 0
                           and r["request_scope"]["recognition_runtime_policy"] == "vendor_names.v2" for r in rows)
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("change", ["manual", "manual_aba", "source", "new_referenced_supplier", "matching", "wrong_runtime", "bad_runtime_label"])
def test_policy_compensation_rejects_later_changes_without_partial_restore(postgres_dsn, monkeypatch, change):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed_old_policy(repository, monkeypatch)
            target = await _upgrade_policy(repository, monkeypatch)
            jobs = await _queue_policy_compensation(repository, target["job_id"])
            async with repository._pool.connection() as conn:
                if change in {"manual", "manual_aba"}:
                    await conn.execute('insert into cell_state(record_id,"column",value,is_user_modified,is_deleted,updated_at) '
                                       "values(901,'recognized_vendor_name','Manual recipient',1,0,1)")
                    if change == "manual_aba":
                        await conn.execute('update cell_state set value=null,is_deleted=1,updated_at=2 where record_id=901')
                elif change == "source":
                    await conn.execute("update source_transactions set payee='Later input',revision=revision+1 where record_key='published-1'")
                elif change == "new_referenced_supplier":
                    await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','later','Later supplier')")
                    await conn.execute("update cloud_off_process_cost set vendor_id='later' where id='cost'")
                elif change == "matching":
                    await conn.execute("update business_vendor_resolution_rows set recognized_vendor_name='Later matching' "
                                       "where record_key='published-1'")
            tables = ("source_transactions", "cloud_vendor_master", "cell_state", "split_rows", "cloud_off_process_cost",
                      "business_vendor_resolution_rows", "business_supplier_rollup_rows", "business_project_analysis_heads")
            before = await _business_hashes(repository, tables)
            if change != "wrong_runtime":
                _policy_runtime(monkeypatch, "vendor_names.v2", load_matcher=change != "bad_runtime_label")
            result = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(jobs[0].job_id,))
            if change == "wrong_runtime":
                assert result.attempted == 0 and result.items == []
                assert await _business_hashes(repository, tables) == before
                return
            assert result.items and result.items[0].status == "failed", result
            expected = ("actual matcher sources" if change == "bad_runtime_label" else
                        "matching changed" if change == "matching" else "protected inputs changed")
            assert expected in result.items[0].detail
            assert await _business_hashes(repository, tables) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("phase", ["upgrade", "compensation"])
def test_policy_write_failure_rolls_back_effects_rows_and_head(postgres_dsn, monkeypatch, phase):
    async def scenario():
        from business_api import vendor_supplier_jobs as module

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed_old_policy(repository, monkeypatch)
            if phase == "compensation":
                target = await _upgrade_policy(repository, monkeypatch)
                jobs = await _queue_policy_compensation(repository, target["job_id"])
                _policy_runtime(monkeypatch, "vendor_names.v2")
                target_id = jobs[0].job_id
            else:
                _policy_runtime(monkeypatch, "vendor_names.v16")
                _queued, jobs = await _policy_jobs(repository)
                target_id = jobs[0]["job_id"]
            tables = ("cloud_vendor_master", "source_transactions", "cell_state", "split_rows", "business_vendor_resolution_rows",
                      "business_projection_revisions", "business_vendor_resolution_outputs", "business_mutations")
            before = await _business_hashes(repository, tables)

            async def fail_after_rows(*args, **kwargs):
                raise RuntimeError("synthetic failure after resolution writes")

            monkeypatch.setattr(module, "_persist_vendor_resolution_output", fail_after_rows)
            result = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(target_id,))
            assert result.items and result.items[0].status == "failed", result
            assert "synthetic failure after resolution writes" in result.items[0].detail
            assert await _business_hashes(repository, tables) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_policy_upgrade_does_not_create_unknown_suppliers_or_accept_old_job_scope(postgres_dsn, monkeypatch):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed_old_policy(repository, monkeypatch, payee="Uncatalogued Fixture Recipient")
            before = await _business_hashes(repository, ("cloud_vendor_master", "source_transactions", "cell_state"))
            _policy_runtime(monkeypatch, "vendor_names.v16")
            old_jobs = await _queue_policy_compensation(repository, "old-unaudited-job", scope={"bootstrap": True})
            rejected = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(old_jobs[0].job_id,))
            assert rejected.items[0].status == "failed"
            assert "audited policy-only job" in rejected.items[0].detail
            assert await _business_hashes(repository, ("cloud_vendor_master", "source_transactions", "cell_state")) == before
            # A separate schema tests the successful producer below; failed
            # historical work is not reset or silently marked successful here.
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_policy_only_unknown_payee_leaves_master_directory_unchanged(postgres_dsn, monkeypatch):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed_old_policy(repository, monkeypatch, payee="Uncatalogued Fixture Recipient")
            before = await _business_hashes(repository, ("cloud_vendor_master", "source_transactions", "cell_state"))
            await _upgrade_policy(repository, monkeypatch)
            assert await _business_hashes(repository, ("cloud_vendor_master", "source_transactions", "cell_state")) == before
            async with repository._pool.connection() as conn:
                row = await (await conn.execute("select recognized_vendor_id,recognized_vendor_state "
                    "from business_vendor_resolution_rows where record_key='published-1'")).fetchone()
                assert row["recognized_vendor_id"] == "" and row["recognized_vendor_state"] in {"unmatched", "suggested", "ambiguous"}
        finally:
            await repository._pool.close()
    _run_async(scenario())


async def _business_hashes(repository, tables):
    result = {}
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            for table in tables:
                await cur.execute(sql.SQL("select md5(coalesce(jsonb_agg(to_jsonb(item) "
                                          "order by to_jsonb(item)::text),'[]'::jsonb)::text) as hash "
                                          "from {} item").format(sql.Identifier(table)))
                result[table] = (await cur.fetchone())["hash"]
    return result


def test_worker_typed_vendor_supplier_replay_preserves_all_business_versions(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            saved = await _commit(repository, UserContext(user_id="replay-owner", role="super_admin"),
                                  "vendor_master", "A", payload={"field_key": "supplier_name",
                                                                "new_value": "Recipient A Updated"})
            initial = await repository.run_queued_compute_jobs(max_jobs=10)
            assert initial.items and all(item.status == "succeeded" for item in initial.items), initial
            targets = tuple(job.job_id for job in saved.queued_jobs if job.job_type in {
                "rebuild_vendor_resolution", "recalculate_supplier_rollups"})
            assert len(targets) == 2
            tables = ("business_dependency_revisions", "business_revisions", "business_projection_revisions",
                      "source_transactions", "cloud_vendor_master", "business_flow_projection_leaf_rows",
                      "business_vendor_resolution_rows", "business_vendor_resolution_outputs",
                      "business_supplier_rollup_rows", "business_supplier_rollup_outputs",
                      "business_project_analysis_heads", "business_project_runtime_snapshots")
            before = await _business_hashes(repository, tables)
            # Simulate recovery with an already committed immutable output.
            async with repository._pool.connection() as conn:
                await conn.execute("update business_compute_jobs set status='queued',attempts=0,"
                                   "lease_token=null,lease_owner=null,lease_expires_at=null,not_before=now() "
                                   "where job_id=any(%s::text[])", (list(targets),))
            replay = await repository.run_queued_compute_jobs(max_jobs=2, target_job_ids=targets)
            assert len(replay.items) == 2 and all(item.status == "succeeded" for item in replay.items), replay
            assert await _business_hashes(repository, tables) == before
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select status,lease_token,output_revision from business_compute_jobs "
                                                "where job_id=any(%s::text[])", (list(targets),))).fetchall()
                assert all(row["status"] == "succeeded" and row["lease_token"] is None
                           and row["output_revision"] > 0 for row in rows)
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize(("published", "postgres_dsn"), [(False, "077"), (True, "085")], indirect=["postgres_dsn"])
def test_ramp_audit_only_refresh_keeps_dependency_generation_and_business_inputs(postgres_dsn, published):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="ramp-refresh", role="super_admin")

        async def submit(request):
            request = await _bind_request(repository, request)
            return await repository.import_source(request, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="audit-refresh")

        try:
            first = await submit(_request(rows=[_row()], base_revision=0, key="ramp-initial"))
            assert first.business_changed and first.queued_jobs
            if published:
                job_id = next(j.job_id for j in first.queued_jobs if j.job_type == "fingerprint_source_rows")
                result = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,))
                assert result.completed == 1
                async with repository._pool.connection() as conn:
                    old = await (await conn.execute("""select row_fingerprint,output_revision
                        from business_source_fingerprint_rows where source_key='ramp'""")).fetchone()
                    assert old
            tables = ("business_revisions", "business_compute_jobs",
                      "business_source_snapshot_manifests", "split_rows", "cell_state")
            before = await _business_hashes(repository, tables)
            async with repository._pool.connection() as conn:
                dependency_before = await (await conn.execute(
                    "select * from business_dependency_revisions order by org_id,scope_key"
                )).fetchall()
                original = await (await conn.execute("select record_key,amount,canonical_content_hash,revision "
                                                    "from source_transactions order by record_key")).fetchall()
            replay = await submit(_request(rows=[_row(raw_hash="e" * 64, provisional_key="ramp:other")],
                                           base_revision=first.revision, key="ramp-audit"))
            assert not replay.business_changed and replay.receipt_status == "audit_only"
            assert replay.revision == first.revision and replay.queued_jobs == []
            assert replay.source_meta.updated_at > first.source_meta.updated_at
            assert await _business_hashes(repository, tables) == before
            async with repository._pool.connection() as conn:
                dependency_after = await (await conn.execute(
                    "select * from business_dependency_revisions order by org_id,scope_key"
                )).fetchall()
                # 090 distinguishes submitted source input from financial/OCC
                # progress. Raw audit is a real source-input edit, but it must
                # neither advance financial revisions nor enqueue recomputation.
                expected_dependencies = [dict(row) for row in dependency_before]
                changed = [row for row in expected_dependencies
                           if row["org_id"] == "local" and row["scope_key"] == "global"]
                assert len(changed) == 1
                changed[0]["input_revision"] += 1
                assert dependency_after == expected_dependencies
                current = await (await conn.execute("select record_key,amount,canonical_content_hash,revision "
                                                   "from source_transactions order by record_key")).fetchall()
                assert current == original
                audit = await (await conn.execute("select count(*) as count from source_import_batches")).fetchone()
                assert audit["count"] == 2
                if published:
                    from business_api.authority_jobs import _hash
                    from business_api.empty_flow_coverage import SOURCE_FINGERPRINT_FIELDS

                    row = await (await conn.execute("""select s.*,f.row_fingerprint,f.output_revision,f.input_binding
                        from source_transactions s join business_source_fingerprint_rows f using(org_id,source_key,record_key)
                        where s.source_key='ramp'""")).fetchone()
                    digest = _hash({field: row[field] for field in SOURCE_FINGERPRINT_FIELDS})
                    assert row["output_revision"] == old["output_revision"]
                    assert row["row_fingerprint"] == digest != old["row_fingerprint"]
                    assert row["input_binding"] == f"{row['fingerprint_input_version']}/{digest}"

                    # Rechecking the entire source without an explicit batch
                    # must not manufacture a missing-batch recovery on restart.
                    from business_api.authority_jobs import fingerprint_source_rows

                    async with conn.cursor() as cur:
                        await fingerprint_source_rows(cur, {"job_id": "refresh-ramp", "source_key": "ramp"})
                        await cur.execute("""select m.source_batch_id, o.source_batch_id as observed
                            from business_source_snapshot_manifests m
                            join business_source_fingerprint_outputs o using (source_key)
                            where o.job_id='refresh-ramp'""")
                        receipt = await cur.fetchone()
                        assert receipt["source_batch_id"] and receipt["observed"] == receipt["source_batch_id"]
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("previous_failure", [False, True])
def test_invalidated_supplier_repaired_without_policy_upgrade(postgres_dsn, monkeypatch, previous_failure):
    import asyncio

    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from tests.test_deferred_project_publication_postgres import _initial_financial

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            await _policy_jobs(repository)
            baseline = await repository.run_queued_compute_jobs(max_jobs=30)
            assert all(item.status == "succeeded" for item in baseline.items), baseline
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                    before=FinancialLeafBaseline({}, 0))
                await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
                await cur.execute("update business_vendor_resolution_rows set recognition_schema_version='' "
                                  "where source_key='ramp' and record_key='published-1'")
                assert cur.rowcount == 1
                if previous_failure:
                    from business_api.compute_projection_jobs import _enqueue_projection_bootstrap
                    from business_api.recovery_inputs import recovery_target

                    # Reproduce the former scheduler's misclassification on a new
                    # input generation. Let the normal worker record the failure.
                    await cur.execute("""insert into business_dependency_revisions(org_id,scope_key,revision,input_revision)
                        values('local','project:project-1',1,1) on conflict(org_id,scope_key) do update
                        set input_revision=business_dependency_revisions.input_revision+1""")
                    target = await recovery_target(cur)
                    projects = ["project-1", "deferred-peer"]
                    targets = {p: await recovery_target(cur, project_id=p) for p in projects}
                    await _enqueue_projection_bootstrap(cur, repair_sources=[], global_job_types=[
                        "rebuild_vendor_resolution","recalculate_supplier_rollups","recalculate_project_rollups"],
                        project_ids=projects,policy_upgrade=True,target=target,targets=[target,*targets.values()],
                        scoped=False,financial_targets=targets)
                    await cur.execute("update business_compute_jobs set max_attempts=1 where operation_id=%s",
                                      ("projection-bootstrap-"+target,))
            if previous_failure:
                failed = await repository.run_queued_compute_jobs(max_jobs=8)
                assert any("recoverable previous policy" in str(i.detail) for i in failed.items), failed
            protected = ("source_transactions", "cloud_vendor_master", "business_flow_projection_leaf_rows", "cell_state")
            before = await _business_hashes(repository, protected)
            queued, jobs = await _policy_jobs(repository)
            assert queued == ("rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups")
            assert len(jobs) == 1
            scope = jobs[0]["request_scope"]
            assert scope["vendor_input_repair"] and "recognition_policy_upgrade" not in scope
            assert scope["source_records"] == [{"source_key": "ramp", "record_key": "published-1"}]
            assert (await _policy_jobs(repository))[0] == ()
            run = await repository.run_queued_compute_jobs(max_jobs=3)
            assert len(run.items) == 3 and all(item.status == "succeeded" for item in run.items), run
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select recognition_schema_version from business_vendor_resolution_rows "
                                                 "where source_key='ramp' and record_key='published-1'")).fetchall()
            assert [r["recognition_schema_version"] for r in rows] == ["vendor_names.v16"]
            if previous_failure:
                from business_api.postgres_read_models import PostgresReadModelProvider

                follow, checks = await _policy_jobs(repository)
                assert follow == ("rebuild_vendor_resolution","recalculate_supplier_rollups","recalculate_project_rollups")
                assert len(checks) == 1 and checks[0]["request_scope"]["supplier_coverage_check"]
                prior = await repository.run_queued_compute_jobs(max_jobs=8)
                assert prior.items and all(i.status == "succeeded" for i in prior.items), prior
                from business_api.vendor_repair_publication import verified_skipped_financial_jobs

                async with repository._pool.connection() as conn, conn.cursor() as cur:
                    skipped = await verified_skipped_financial_jobs(cur)
                    assert len(skipped) == len(projects)
                    await cur.execute("""select coverage.job_ids from business_project_financial_publications pub
                        join business_project_financial_seals seal on (seal.org_id,seal.input_hash)=(pub.org_id,pub.input_hash)
                        join business_project_terminal_coverage coverage on coverage.org_id=pub.org_id
                          and coverage.content_hash=seal.input_proof->'publication'->>'terminal_coverage_hash'
                        where pub.output_revision=(select max(output_revision) from business_project_rollup_outputs)
                          and pub.project_id=any(%s::text[])""", (projects,))
                    published = await cur.fetchall()
                    assert len(published) == len(projects) and all(skipped <= set(r["job_ids"]) for r in published)
                provider = PostgresReadModelProvider(postgres_dsn)
                for project in projects:
                    await asyncio.to_thread(provider.require_runtime_project_inputs,
                        {"scope_key":project,"project_ids":(project,),"view_key":"cost_summary"})
                assert (await _policy_jobs(repository))[0] == ()
            assert await _business_hashes(repository, protected) == before
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_cross_batch_supplier_invalidation_precedes_waiting_totals(postgres_dsn, monkeypatch):
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.project_publication_inputs import ProjectPublicationInputsChanged
    from business_api.vendor_supplier_jobs import _resolved_leaf_rows
    from tests.test_deferred_project_publication_postgres import _initial_financial
    from tests.test_projection_project_concurrency_postgres import _queue_job

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            await _policy_jobs(repository)
            baseline = await repository.run_queued_compute_jobs(max_jobs=30)
            assert all(item.status == "succeeded" for item in baseline.items), baseline
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                    before=FinancialLeafBaseline({}, 0))
                await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
                await cur.execute("update business_vendor_resolution_rows set recognition_schema_version='' "
                                  "where source_key='ramp' and record_key='published-1'")
                assert cur.rowcount == 1
                await _queue_job(conn, "other-page", ["project-1"])
            queued, jobs = await _policy_jobs(repository)
            assert queued == ("rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups")
            assert [j["request_scope"]["source_records"] for j in jobs] == [
                [{"source_key": "ramp", "record_key": "published-1"}]]
            assert (await _policy_jobs(repository))[0] == ()
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                with pytest.raises(ProjectPublicationInputsChanged):
                    await _resolved_leaf_rows(cur, project_ids=())
            run = await repository.run_queued_compute_jobs(max_jobs=6)
            assert len(run.items) == 4 and all(i.status == "succeeded" for i in run.items), run
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                assert await _resolved_leaf_rows(cur, project_ids=())
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_supplier_upgrade_revisits_existing_contracts(postgres_dsn, monkeypatch):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed_old_policy(repository, monkeypatch)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,"
                                   "vendor_id,vendor_name,contract_amount) values"
                                   "('old-owner','local','project-1','Test supplier','legacy-auto','VEN1234 Recipient A',50)")
            _policy_runtime(monkeypatch, "vendor_names.v16")
            queued, jobs = await _policy_jobs(repository)
            assert queued == ("rebuild_vendor_resolution", "recalculate_supplier_rollups",
                              "recalculate_contract_rollups", "recalculate_project_rollups")
            assert len(jobs) == 1 and jobs[0]["request_scope"]["recognition_policy_upgrade"]
            result = await repository.run_queued_compute_jobs(max_jobs=10)
            assert result.items and all(item.status == "succeeded" for item in result.items), result
            groups = await _policy_group_amounts(repository)
            assert groups.get("A") == 50 and sum(groups.values()) == 70
            async with repository._pool.connection() as conn:
                head = await (await conn.execute("select vendor_id,vendor_name from cloud_contract_ledger "
                                                 "where id='old-owner'")).fetchone()
                assert head == {"vendor_id": "A", "vendor_name": "VEN1234 Recipient A"}
                row = await (await conn.execute("select values from business_contract_rollup_rows "
                                                "where contract_id='old-owner'")).fetchone()
                assert row["values"]["vendor_id"] == "A"
                assert row["values"]["vendor_name"] == "Recipient A"
                assert row["values"]["contract_amount"] == 50
        finally:
            await repository._pool.close()

    _run_async(scenario())
