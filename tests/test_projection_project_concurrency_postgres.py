"""Project isolation at the shipping projection transaction boundary."""

from __future__ import annotations

import asyncio
import json

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from business_api import flow_projection_jobs
from business_api.compute_projection_jobs import claim_compute_job, run_compute_projection_jobs
from business_api.dependency_scopes import lock_projection_scope
from business_api.project_rollup_jobs import (
    PreparedProjectRollup,
    ProjectRollupResult,
    publish_prepared_project_rollup,
)
from tests.test_business_api_postgres_roundtrip import _run_async, postgres_dsn  # noqa: F401


def test_different_projects_compute_before_global_flow_publication(postgres_dsn, monkeypatch):  # noqa: F811
    """The second project's expensive recognition must not wait on the first."""

    async def scenario():
        entered = {project: asyncio.Event() for project in ("project-a", "project-b")}
        release = asyncio.Event()

        async def recognition_boundary(cur, *, source_key, output_revision, job):
            entered[job["project_ids"][0]].set()
            await release.wait()
            return 0

        monkeypatch.setattr(flow_projection_jobs, "rebuild_flow_leaf_projection", recognition_boundary)
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as setup:
            for index, project in enumerate(entered, start=1):
                await setup.execute(
                    "insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)",
                    (project, project),
                )
                await setup.execute(
                    "insert into source_transactions(source_key,record_key,request_no,payee,amount) "
                    "values('speed',%s,%s,'Fixture supplier',100)", (project, project),
                )
                await setup.execute(
                    "insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                    "level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) "
                    "values('local','speed',%s,%s,%s,0,0,true,%s,100,1)",
                    (project, index, project, project),
                )
            await setup.execute(
                "insert into business_projection_revisions(projection_key,revision) "
                "values('flow',0) on conflict(projection_key) do nothing"
            )
            await setup.commit()

        async def run(project):
            connection = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
            try:
                async with connection.cursor() as cur:
                    return await flow_projection_jobs.rebuild_flow_projection(cur, {
                        "job_id": project,
                        "operation_id": project,
                        "project_ids": [project],
                        "request_scope": {"source_records": [
                            {"source_key": "speed", "record_key": project},
                        ]},
                    })
            finally:
                await connection.rollback()
                await connection.close()

        first = asyncio.create_task(run("project-a"))
        second = None
        try:
            await asyncio.wait_for(entered["project-a"].wait(), 3)
            second = asyncio.create_task(run("project-b"))
            await asyncio.wait_for(entered["project-b"].wait(), 1)
        finally:
            release.set()
            await asyncio.gather(first, *([second] if second is not None else []))

    _run_async(scenario())


async def _queue_job(connection, job_id, projects, *, status="queued", age=0):
    await connection.execute(
        "insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
        "entity_key,operation,entity_type,base_revision,revision) "
        "values(%s,%s,%s,'test-user',%s,'upsert','project_profile',0,1)",
        (job_id, job_id, job_id, job_id),
    )
    await connection.execute(
        "insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,"
        "job_type,project_ids,status,created_at,not_before,lease_expires_at) "
        "values(%s,%s,%s,%s,'recalculate_project_rollups',%s,%s,"
        "now()-(%s*interval '1 second'),now()-interval '1 minute',now()+interval '1 minute')",
        (job_id, job_id, job_id, job_id, Jsonb(projects), status, age),
    )


def test_job_claim_time_excludes_work_before_the_claim(postgres_dsn):  # noqa: F811
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "timed-claim", ["project-1"])
            await connection.commit()
            await connection.execute("select pg_sleep(0.1)")
            before_claim = (await (await connection.execute("select clock_timestamp() as at")).fetchone())["at"]
            async with connection.cursor() as cur:
                job = await claim_compute_job(cur, worker_id="timing-worker")
            assert job and job["job_id"] == "timed-claim"
            row = await (await connection.execute(
                "select started_at from business_compute_jobs where job_id='timed-claim'"
            )).fetchone()
            assert row["started_at"] >= before_claim, "A claim must not inherit the transaction start time"

    _run_async(scenario())


def test_job_completion_records_execution_time_and_safe_log(postgres_dsn, capsys):  # noqa: F811
    handler_finished = []

    async def delayed_persisted_output(cur, job):
        await cur.execute("select pg_sleep(0.1)")
        await cur.execute("select clock_timestamp() as at")
        handler_finished.append((await cur.fetchone())["at"])
        await cur.execute(
            "insert into business_project_rollup_outputs(output_revision,job_id,job_type) values(1,%s,%s)",
            (job["job_id"], job["job_type"]),
        )
        return ProjectRollupResult(output_revision=1, row_count=0)

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "timed-completion", ["project-1"])
            await connection.commit()
            result = await run_compute_projection_jobs(
                connection, max_jobs=1, handlers={"recalculate_project_rollups": delayed_persisted_output},
            )
            assert result.completed == 1, result
            row = await (await connection.execute(
                "select extract(epoch from finished_at-started_at) as seconds,"
                "heartbeat_at,progress_updated_at,finished_at from business_compute_jobs "
                "where job_id='timed-completion'"
            )).fetchone()
            assert row["finished_at"] >= handler_finished[0], "Completion must follow the actual handler execution"
            assert float(row["seconds"]) >= 0.08, "Durable duration must include the handler's real execution"
            assert abs((row["heartbeat_at"] - row["finished_at"]).total_seconds()) < 0.01
            assert abs((row["progress_updated_at"] - row["finished_at"]).total_seconds()) < 0.01

    _run_async(scenario())
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    measured = [record for record in records if record.get("event") == "compute_job_finished"]
    assert len(measured) == 1
    assert set(measured[0]) == {"event", "job_type", "status", "elapsed_ms"}
    assert measured[0]["job_type"] == "recalculate_project_rollups"
    assert measured[0]["status"] == "succeeded" and measured[0]["elapsed_ms"] >= 80


def test_claim_skips_busy_project_and_progresses_other_project(postgres_dsn):  # noqa: F811
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "active-a", ["project-a"], status="running", age=3)
            await _queue_job(connection, "next-a", ["project-a"], age=2)
            await _queue_job(connection, "next-b", ["project-b"], age=1)
            await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="second-worker")
            assert selected and selected["job_id"] == "next-b"
            await connection.rollback()

    _run_async(scenario())


def test_claim_keeps_older_global_work_from_starvation(postgres_dsn):  # noqa: F811
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "active-a", ["project-a"], status="running", age=3)
            await _queue_job(connection, "global", [], age=2)
            await _queue_job(connection, "later-b", ["project-b"], age=1)
            await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="second-worker")
            assert selected is None, "Global work must wait for A; later B cannot keep it waiting forever"
            await connection.rollback()
            await connection.execute("update business_compute_jobs set status='succeeded' where job_id='active-a'")
            await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="second-worker")
            assert selected and selected["job_id"] == "global"
            await connection.rollback()

    _run_async(scenario())


def test_parallel_claim_cannot_miss_an_uncommitted_same_project_lease(postgres_dsn):  # noqa: F811
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as first:
            await _queue_job(first, "first-a", ["project-a"], age=3)
            await _queue_job(first, "next-a", ["project-a"], age=2)
            await _queue_job(first, "next-b", ["project-b"], age=1)
            await first.commit()
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as second:
                async with first.cursor() as cur:
                    selected = await claim_compute_job(cur, worker_id="first-worker")
                assert selected and selected["job_id"] == "first-a"
                async with second.cursor() as cur:
                    selected = await asyncio.wait_for(claim_compute_job(cur, worker_id="second-worker"), 1)
                assert selected is None, "A claim cannot use a snapshot missing the first uncommitted lease"
                await second.commit()
                await first.commit()
                async with second.cursor() as cur:
                    selected = await claim_compute_job(cur, worker_id="second-worker")
                assert selected and selected["job_id"] == "next-b"
                await second.rollback()

    _run_async(scenario())


def test_waiting_global_runtime_publication_does_not_block_its_newer_inputs(postgres_dsn):  # noqa: F811
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "waiting-runtime", [], age=2)
            await connection.execute(
                "update business_compute_jobs set job_type='publish_runtime_transfer' where job_id='waiting-runtime'"
            )
            await _queue_job(connection, "project-input", ["project-a"], age=1)
            await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="worker")
            assert selected and selected["job_id"] == "project-input"
            await connection.rollback()

    _run_async(scenario())


def test_prepared_project_publication_merges_latest_unaffected_project(postgres_dsn):  # noqa: F811
    """B calculated before A commits must retain A's newly published result."""

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "rollup-a", ["project-a"])
            await _queue_job(connection, "rollup-b", ["project-b"])
            await connection.execute(
                "insert into business_project_rollup_rows(org_id,project_id,values,output_revision) "
                "values('local','unaffected',%s,0)",
                (Jsonb({"summary_dynamic_cost": 70}),),
            )
            await connection.commit()
            a = PreparedProjectRollup(("project-a",), {"project-a": {"summary_dynamic_cost": 100}})
            b = PreparedProjectRollup(("project-b",), {"project-b": {"summary_dynamic_cost": 200}})
            a_job = {"job_id": "rollup-a", "project_ids": ["project-a"]}
            b_job = {"job_id": "rollup-b", "project_ids": ["project-b"]}
            async with connection.cursor() as cur:
                await lock_projection_scope(cur, a_job)
                result_a = await publish_prepared_project_rollup(cur, a_job, a)
            await connection.commit()
            async with connection.cursor() as cur:
                await lock_projection_scope(cur, b_job)
                result_b = await publish_prepared_project_rollup(cur, b_job, b)
            await connection.commit()
            rows = await (await connection.execute(
                "select project_id,values from business_project_rollup_rows order by project_id"
            )).fetchall()
            assert {row["project_id"]: row["values"]["summary_dynamic_cost"] for row in rows} == {
                "project-a": 100, "project-b": 200, "unaffected": 70,
            }
            assert result_b.output_revision == result_a.output_revision + 1
            assert {row["project_id"]: row["values"]["financial_output_revision"] for row in rows} == {
                "project-a": result_a.output_revision,
                "project-b": result_b.output_revision,
                "unaffected": 0,
            }
            snapshot = await (await connection.execute(
                "select project_id,values from business_project_rollup_snapshot_rows "
                "where output_revision=%s order by project_id", (result_b.output_revision,)
            )).fetchall()
            assert snapshot == rows

    _run_async(scenario())
