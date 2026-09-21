"""Project isolation at the shipping projection transaction boundary."""

from __future__ import annotations

import asyncio
import json

import pytest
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


async def _seed_global_flow_copy(cur):
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_mutations import _materialize_automatic_projection_tree
    from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows, _source_row

    for project in _project_rows():
        await cur.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) "
                          "values('local',%s,%s,%s)",
                          (project["project_id"], project["project_number"], project["project_name"]))
    for code in _cost_code_rows():
        await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                          (code["code"], code["description"], code["level"]))
    for suffix in ("manual", "automatic"):
        source = {**_source_row(), "record_key": f"flow-copy:{suffix}"}
        await cur.execute("insert into source_transactions(source_key,record_key,source_batch_id,amount,flow_split_amount,"
            "sw_project_addr,sw_cost_code,desc_project,desc_details) values(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            tuple(source[key] for key in ("source_key", "record_key", "source_batch_id", "amount",
                "flow_split_amount", "sw_project_addr", "sw_cost_code", "desc_project", "desc_details")))
    result = await flow_projection_jobs.rebuild_flow_projection(cur, {
        "job_id": "seed-copy", "job_type": "rebuild_split_rows", "source_key": "speed_lark"})
    assert result.leaf_rows == 6
    await cur.execute("select row_id from business_flow_projection_leaf_rows "
                      "where record_key='flow-copy:manual' and is_leaf order by sort_order limit 1")
    row_id = (await cur.fetchone())["row_id"]
    await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(operation="update", entity_type="split_row",
        entity_id=row_id, expected_revision=result.output_revision, field_key="split_amount", client_mutation_id="copy-fixture"),
        row_id=row_id)
    await cur.execute("update split_rows set is_user_modified=1,split_amount=73 where row_id=%s", (row_id,))
    return result, row_id


@pytest.mark.parametrize("outcome", ["commit", "cancel", "error"])
def test_global_flow_copy_revision_is_atomic_without_rewriting_the_leaf_set(postgres_dsn, monkeypatch, outcome):  # noqa: F811
    from psycopg import AsyncCursor
    from psycopg.errors import LockNotAvailable

    from business_api.postgres_repository import PostgresBusinessRepository

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        copy_calls = []
        statements = []
        original_copy = AsyncCursor.copy
        original_execute = AsyncCursor.execute
        original_rebuild = flow_projection_jobs.rebuild_flow_leaf_projection
        job_id = f"global-copy-{outcome}"

        async def state():
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as observer:
                result = {}
                for table in ("business_flow_projection_leaf_rows", "business_flow_projection_outputs",
                              "business_dependency_revisions", "source_transactions", "split_rows"):
                    result[table] = await (await observer.execute(
                        f"select to_jsonb(value) as row from {table} value order by to_jsonb(value)::text")).fetchall()
                result["counter"] = await (await observer.execute(
                    "select revision from business_projection_revisions where projection_key='flow'")).fetchall()
                return result

        def copy(self, statement, *args, **kwargs):
            copy_calls.append(str(statement))
            return original_copy(self, statement, *args, **kwargs)

        async def execute(self, statement, params=None, **kwargs):
            statements.append(" ".join(str(statement).lower().split()))
            return await original_execute(self, statement, params, **kwargs)

        async def rebuilt(cur, *, source_key, output_revision, job):
            assert output_revision == initial.output_revision + 1
            assert job["_dependency_guard"].scope.global_write is True
            count = await original_rebuild(cur, source_key=source_key, output_revision=output_revision, job=job)
            assert count == 6
            await cur.execute("select row_id,output_revision,split_amount,is_user_modified "
                              "from business_flow_projection_leaf_rows")
            rows = await cur.fetchall()
            assert len(rows) == 6 and {row["output_revision"] for row in rows} == {output_revision}
            manual = next(row for row in rows if row["row_id"] == manual_id)
            assert manual["split_amount"] == 73 and manual["is_user_modified"] is True
            # The reservation and COPY are uncommitted: another real connection
            # still sees the old complete authority and counter.
            assert await state() == before
            with pytest.raises(LockNotAvailable):
                async with await AsyncConnection.connect(postgres_dsn) as contender:
                    await contender.execute("select revision from business_projection_revisions "
                                            "where projection_key='flow' for update nowait")
            if outcome == "cancel":
                async with await AsyncConnection.connect(postgres_dsn) as observer:
                    await observer.execute("update business_compute_jobs set cancel_requested_at=clock_timestamp() "
                                           "where job_id=%s", (job_id,))
                # Let the real monitor observe the committed cancellation and
                # interrupt this still-open output transaction.
                await asyncio.sleep(2)
                pytest.fail("durable cancellation did not interrupt global COPY publication")
            if outcome == "error":
                raise RuntimeError("failure after real global COPY")
            return count

        try:
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as setup:
                async with setup.cursor() as cur:
                    initial, manual_id = await _seed_global_flow_copy(cur)
                await _queue_job(setup, job_id, [], job_type="rebuild_split_rows")
            before = await state()
            monkeypatch.setattr(AsyncCursor, "copy", copy)
            monkeypatch.setattr(AsyncCursor, "execute", execute)
            monkeypatch.setattr(flow_projection_jobs, "rebuild_flow_leaf_projection", rebuilt)
            completed = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,))
            assert completed.attempted == 1
            expected = {"commit": "succeeded", "cancel": "cancelled", "error": "failed"}[outcome]
            assert completed.items[0].status == expected, completed.items[0].detail
            assert len(copy_calls) == 1 and "business_flow_projection_leaf_rows" in copy_calls[0]
            assert not any("update business_flow_projection_leaf_rows" in sql for sql in statements)
            after = await state()
            if outcome == "commit":
                assert after["counter"] == [{"revision": initial.output_revision + 1}]
                assert len(after["business_flow_projection_outputs"]) == 2
                assert {item["row"]["output_revision"] for item in after["business_flow_projection_leaf_rows"]} == {
                    initial.output_revision + 1}
                assert after["source_transactions"] == before["source_transactions"]
                assert after["split_rows"] == before["split_rows"]
            else:
                assert after == before
                if outcome == "error":
                    assert "failure after real global COPY" in completed.items[0].detail
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_different_projects_compute_before_global_flow_publication(postgres_dsn, monkeypatch):  # noqa: F811
    """The second project's expensive recognition must not wait on the first."""

    async def scenario():
        entered = {project: asyncio.Event() for project in ("project-a", "project-b")}
        release = asyncio.Event()

        async def recognition_boundary(cur, *, source_key, output_revision, job):
            assert output_revision == 0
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


async def _queue_job(connection, job_id, projects, *, status="queued", age=0,
                     job_type="recalculate_project_rollups", request_scope=None):
    await connection.execute(
        "insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
        "entity_key,operation,entity_type,base_revision,revision) "
        "values(%s,%s,%s,'test-user',%s,'upsert','project_profile',0,1)",
        (job_id, job_id, job_id, job_id),
    )
    await connection.execute(
        "insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,"
        "job_type,project_ids,status,created_at,not_before,lease_expires_at,request_scope) "
        "values(%s,%s,%s,%s,%s,%s,%s,"
        "now()-(%s*interval '1 second'),now()-interval '1 minute',now()+interval '1 minute',%s)",
        (job_id, job_id, job_id, job_id, job_type, Jsonb(projects), status, age, Jsonb(request_scope or {})),
    )


@pytest.mark.parametrize("change", ["cancel", "reclaim", "renew"])
def test_cancellation_poll_reads_fresh_state_without_rewriting_lease(postgres_dsn, monkeypatch, change):  # noqa: F811
    import business_api.job_control as control_module
    from business_api.models import UserContext
    from business_api.postgres_repository import PostgresBusinessRepository

    clock = [1000.0]
    monkeypatch.setattr(control_module, "monotonic", lambda: clock[0])

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        control = control_module.PostgresJobRuntimeControl(repository._pool, lease_seconds=60)
        job = {"job_id": "poll-lease", "lease_token": "first-lease"}
        async def state():
            async with repository._pool.connection() as conn:
                return await (await conn.execute("select xmin::text as physical_version,status,heartbeat_at,"
                    "lease_expires_at,lease_token from business_compute_jobs where job_id='poll-lease'")).fetchone()
        try:
            async with repository._pool.connection() as conn:
                await _queue_job(conn, job["job_id"], ["project-1"], status="running")
                await conn.execute("update business_compute_jobs set lease_token=%s where job_id=%s",
                                   (job["lease_token"], job["job_id"]))
            assert await control.checkpoint(job, stage="working", current=0, total=100) is False
            before = await state()
            for _ in range(100):
                clock[0] += 0.05
                assert await control.observe_cancellation(job) is False
            assert await state() == before
            if change == "cancel":
                await repository.cancel_compute_job(job["job_id"], user=UserContext(user_id="test-user", role="super_admin"))
                assert await control.observe_cancellation(job) is True
                assert (await state())["status"] == "running", "terminal cancellation follows domain rollback"
                await control.finalize_cancelled(job)
                assert (await state())["status"] == "cancelled"
            elif change == "reclaim":
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set lease_token='replacement' where job_id='poll-lease'")
                with pytest.raises(RuntimeError, match="lease was lost"):
                    await control.observe_cancellation(job)
                assert await control.observe_cancellation({**job, "lease_token": "replacement"}) is False
            else:
                clock[0] = 1021.0
                assert await control.observe_cancellation(job) is False
                after = await state()
                assert after["physical_version"] != before["physical_version"]
                assert after["lease_expires_at"] > before["lease_expires_at"]
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("projects", [["project-1"], []], ids=["scoped", "older-global"])
def test_publication_waits_for_later_operations_without_consuming_attempts(postgres_dsn, projects):  # noqa: F811
    """Global fairness must not keep a waiting publisher ahead of its inputs."""
    input_types = (
        "fingerprint_source_rows", "rebuild_split_rows", "rebuild_project_resolution",
        "rebuild_vendor_resolution", "recalculate_supplier_rollups",
        "recalculate_contract_rollups", "scan_cost_code_projection_changes",
    )

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "older-publication", projects, age=20)
            for index, job_type in enumerate(input_types):
                await _queue_job(connection, f"later-input-{index}", ["project-1"], age=1, job_type=job_type)
            await connection.commit()
            result = await run_compute_projection_jobs(connection, max_jobs=1, target_job_id="older-publication")
            assert result.attempted == 0 and not result.items
            waiting = await (await connection.execute(
                "select status,attempts,started_at from business_compute_jobs where job_id='older-publication'"
            )).fetchone()
            assert waiting == {"status": "queued", "attempts": 0, "started_at": None}
            await connection.commit()

            await connection.execute("update business_compute_jobs set status='failed',attempts=1,"
                                     "not_before=not_before+interval '1 day' where job_id='later-input-0'")
            await connection.commit()
            async with connection.cursor() as cur:
                assert await claim_compute_job(cur, worker_id="waiting-worker", target_job_id="older-publication") is None
            await connection.execute("update business_compute_jobs set status='queued',attempts=0,"
                                     "not_before=not_before-interval '1 day' where job_id='later-input-0'")
            await connection.commit()

            for index in range(len(input_types)):
                async with connection.cursor() as cur:
                    selected = await claim_compute_job(cur, worker_id="input-worker")
                assert selected and selected["job_id"] == f"later-input-{index}"
                # This test exercises real durable admission. Domain completion
                # is covered by the source-import/edit interleaving regression.
                await connection.execute("update business_compute_jobs set status='succeeded' where job_id=%s",
                                         (selected["job_id"],))
                await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="publication-worker")
            assert selected and selected["job_id"] == "older-publication" and selected["attempts"] == 1

    _run_async(scenario())


@pytest.mark.parametrize("shared_record", [False, True], ids=["disjoint-project", "shared-physical-record"])
def test_publication_input_wait_uses_project_and_record_scope(postgres_dsn, shared_record):  # noqa: F811
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            scope = {"source_records": [{"source_key": "ramp", "record_key": "shared"}]} if shared_record else {}
            await _queue_job(connection, "publication-b", ["project-b"], age=2, request_scope=scope)
            await _queue_job(connection, "input-a", ["project-a"], age=1,
                             job_type="rebuild_split_rows", request_scope=scope)
            await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="worker", target_job_id="publication-b")
            if shared_record:
                assert selected is None
                waiting = await (await connection.execute(
                    "select status,attempts from business_compute_jobs where job_id='publication-b'"
                )).fetchone()
                assert waiting == {"status": "queued", "attempts": 0}
            else:
                assert selected and selected["job_id"] == "publication-b"

    _run_async(scenario())


@pytest.mark.parametrize("scope_kind,shared_record,blocked", [
    ("records", False, False), ("records", True, True), ("global", False, True),
    ("legacy", False, True),
])
def test_v2_empty_write_set_is_not_global_admission_scope(
    postgres_dsn, scope_kind, shared_record, blocked,  # noqa: F811
):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            record = {"source_key": "speed_lark", "record_key": "scope-record"}
            scope = {} if scope_kind == "legacy" else {
                "scope_version": 2, "scope_kind": scope_kind,
                "write_project_ids": [], "comparison_project_ids": [],
                "source_records": [record] if shared_record else [],
                "global_reason": "explicit_repair" if scope_kind == "global" else None,
            }
            await _queue_job(connection, "input-empty", [], age=2,
                             job_type="rebuild_split_rows", request_scope=scope)
            await _queue_job(connection, "publication-a", ["project-a"], age=1,
                             request_scope={"scope_version": 2, "scope_kind": "projects",
                                 "write_project_ids": ["project-a"], "comparison_project_ids": [],
                                 "source_records": [record], "global_reason": None})
            await connection.commit()
            async with connection.cursor() as cur:
                selected = await claim_compute_job(cur, worker_id="scope-worker",
                                                   target_job_id="publication-a")
            assert (selected is None) is blocked
            if selected:
                assert selected["job_id"] == "publication-a"

    _run_async(scenario())


@pytest.mark.parametrize("deferral_race", ["wait", "cancel", "expired", "reclaimed"])
@pytest.mark.parametrize("publication_job_type", ["recalculate_project_rollups", "materialize_project_facts"])
def test_publication_rechecks_later_inputs_after_claim_before_input_gate(postgres_dsn, monkeypatch, deferral_race, publication_job_type):  # noqa: F811
    from business_api import compute_projection_jobs, dependency_scopes, project_publication_inputs
    from business_api.job_control import PostgresJobRuntimeControl
    from business_api.postgres_repository import PostgresBusinessRepository
    from tests.test_project_analysis_outputs_postgres import _seed

    demand = publication_job_type == "materialize_project_facts"
    lock_module = project_publication_inputs if demand else dependency_scopes
    lock_name = "lock_project_publication_snapshot" if demand else "lock_projection_scope"
    original_lock = getattr(lock_module, lock_name)
    original_defer = compute_projection_jobs._defer_project_publication
    injected = []
    fenced_state = []

    async def insert_after_claim(cur, job, **kwargs):
        if job["job_id"] == "claimed-publication" and not injected:
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as writer:
                claimed = await (await writer.execute(
                    "select status,attempts from business_compute_jobs where job_id='claimed-publication'"
                )).fetchone()
                assert claimed == {"status": "running", "attempts": 1}
                await _queue_job(writer, "arrived-after-claim", ["project-1"],
                                 job_type="recalculate_project_rollups" if demand else "rebuild_split_rows",
                                 request_scope={"source_records": [{"source_key": "ramp", "record_key": "published-1"}]})
            injected.append(True)
        return await original_lock(cur, job, **kwargs)

    monkeypatch.setattr(lock_module, lock_name, insert_after_claim)

    async def race_before_refund(cur, job):
        changes = {"cancel": "cancel_requested_at=clock_timestamp()",
                   "expired": "lease_expires_at=clock_timestamp()-interval '1 second'",
                   "reclaimed": "lease_token='replacement-token',lease_owner='replacement-owner',attempts=attempts+1"}
        if deferral_race in changes:
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as writer:
                await writer.execute("update business_compute_jobs set " + changes[deferral_race] + " "
                                     "where job_id=%s and lease_token=%s", (job["job_id"], job["lease_token"]))
                fenced_state.append(await (await writer.execute(
                    "select to_jsonb(job) as value from business_compute_jobs job where job_id=%s", (job["job_id"],)
                )).fetchone())
        return await original_defer(cur, job)

    monkeypatch.setattr(compute_projection_jobs, "_defer_project_publication", race_before_refund)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            scope = {}
            if demand:
                from business_api.deferred_project_publication import (
                    DEFERRED_PUBLICATION_MODE,
                    target_for_status,
                )
                from tests.test_deferred_project_publication_postgres import (
                    _initial_financial,
                    _status,
                )

                monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
                await _initial_financial(repository)
                state = await asyncio.to_thread(_status, postgres_dsn)
                scope = {"org_id": "local", "project_id": "project-1",
                    "publication_mode": DEFERRED_PUBLICATION_MODE, "input_hash": state["input_hash"],
                    "financial_revision": state["financial_revision"],
                    "target_key": target_for_status(org_id="local", project_id="project-1", status=state)}
            else:
                await _seed(repository)
            async with repository._pool.connection() as connection:
                await _queue_job(connection, "claimed-publication", ["project-1"], age=2,
                                 job_type=publication_job_type, request_scope=scope)
                await connection.commit()
                versions = await (await connection.execute(
                    "select scope_key,revision from business_dependency_revisions order by scope_key"
                )).fetchall()
                await connection.commit()
                if deferral_race in {"expired", "reclaimed"}:
                    with pytest.raises(RuntimeError, match="lease was lost before input deferral"):
                        await run_compute_projection_jobs(connection, max_jobs=1, target_job_id="claimed-publication",
                                                          control=PostgresJobRuntimeControl(repository._pool))
                    assert await (await connection.execute(
                        "select to_jsonb(job) as value from business_compute_jobs job where job_id='claimed-publication'"
                    )).fetchone() == fenced_state[0], "Lost ownership must not renew, fail or refund the job"
                else:
                    result = await run_compute_projection_jobs(connection, max_jobs=1, target_job_id="claimed-publication",
                                                               control=PostgresJobRuntimeControl(repository._pool))
                    assert result.failed == result.completed == 0
                assert injected
                waiting = await (await connection.execute(
                    "select status,attempts,started_at,lease_owner,lease_token,last_error,progress_stage "
                    "from business_compute_jobs where job_id='claimed-publication'"
                )).fetchone()
                if deferral_race == "cancel":
                    assert result.attempted == 1 and result.items[0].status == "cancelled"
                    assert waiting == {"status": "cancelled", "attempts": 1, "started_at": waiting["started_at"],
                                       "lease_owner": None, "lease_token": None, "last_error": None,
                                       "progress_stage": "cancelled"}
                    assert waiting["started_at"] is not None
                    cancelled = await (await connection.execute(
                        "select cancel_requested_at,cancelled_at from business_compute_jobs where job_id='claimed-publication'"
                    )).fetchone()
                    assert cancelled["cancel_requested_at"] is not None and cancelled["cancelled_at"] is not None
                elif deferral_race == "wait":
                    assert result.attempted == 0 and not result.items
                    assert waiting == {"status": "queued", "attempts": 0, "started_at": None,
                                       "lease_owner": None, "lease_token": None, "last_error": None,
                                       "progress_stage": "queued"}
                assert await (await connection.execute(
                    "select scope_key,revision from business_dependency_revisions order by scope_key"
                )).fetchall() == versions, "Deferral must roll back its input-version write fence"
                assert (await (await connection.execute(
                    "select count(*) as count from business_project_analysis_heads"
                )).fetchone())["count"] == 0
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_input_deferral_refunds_only_the_owned_uncancelled_attempt(postgres_dsn):  # noqa: F811
    from business_api.compute_projection_jobs import _defer_project_publication

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            await _queue_job(connection, "owned-publication", ["project-1"], status="running")
            await connection.execute("update business_compute_jobs set attempts=2,lease_owner='owner',"
                                     "lease_token='owned-token',started_at=now()-interval '1 minute' "
                                     "where job_id='owned-publication'")
            owned = {"job_id": "owned-publication", "lease_token": "owned-token", "attempts": 2}
            async with connection.cursor() as cur:
                for change in ("lease_token='new-owner'", "lease_expires_at=now()-interval '1 second'",
                               "lease_expires_at=null", "cancel_requested_at=now()", "attempts=3",
                               "status='cancelled'", "job_type='rebuild_split_rows'"):
                    await cur.execute("savepoint fence_case")
                    await cur.execute("update business_compute_jobs set " + change + " where job_id='owned-publication'")
                    await cur.execute("select to_jsonb(job) as value from business_compute_jobs job where job_id='owned-publication'")
                    before = await cur.fetchone()
                    assert not await _defer_project_publication(cur, owned)
                    await cur.execute("select to_jsonb(job) as value from business_compute_jobs job where job_id='owned-publication'")
                    assert await cur.fetchone() == before
                    await cur.execute("rollback to savepoint fence_case")
                await cur.execute("select started_at from business_compute_jobs where job_id='owned-publication'")
                first_started = (await cur.fetchone())["started_at"]
                assert await _defer_project_publication(cur, owned)
                await cur.execute("select status,attempts,started_at,lease_owner,lease_token from business_compute_jobs "
                                  "where job_id='owned-publication'")
                assert await cur.fetchone() == {"status": "queued", "attempts": 1, "started_at": first_started,
                                                "lease_owner": None, "lease_token": None}

    _run_async(scenario())


@pytest.mark.parametrize("status", ["dead", "cancelled", "failed"])
def test_terminal_input_failure_remains_visible_instead_of_waiting_forever(postgres_dsn, status):  # noqa: F811
    from business_api.postgres_repository import PostgresBusinessRepository
    from tests.test_project_analysis_outputs_postgres import _seed

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as connection:
                await _queue_job(connection, "publication", ["project-1"], age=2)
                await _queue_job(connection, "terminal-input", ["project-1"], status=status,
                                 job_type="rebuild_split_rows", request_scope={"source_records": [
                                     {"source_key": "ramp", "record_key": "published-1"}]})
                if status == "failed":
                    await connection.execute("update business_compute_jobs set attempts=max_attempts "
                                             "where job_id='terminal-input'")
                await connection.commit()
                result = await run_compute_projection_jobs(connection, max_jobs=1, target_job_id="publication")
                assert result.attempted == result.failed == 1 and result.completed == 0
                assert "source.project_jobs_pending=1" in result.items[0].detail
                assert (await (await connection.execute(
                    "select count(*) as count from business_project_analysis_heads"
                )).fetchone())["count"] == 0
        finally:
            await repository._pool.close()

    _run_async(scenario())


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
            await _queue_job(connection, "rollup-seed", ["unaffected"])
            seed_job = {"job_id": "rollup-seed", "project_ids": ["unaffected"]}
            async with connection.cursor() as cur:
                await lock_projection_scope(cur, seed_job)
                seeded = await publish_prepared_project_rollup(cur, seed_job,
                    PreparedProjectRollup(("unaffected",), {"unaffected": {"summary_dynamic_cost": 70}}))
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
                "select project_id,values from business_project_financial_current_read order by project_id"
            )).fetchall()
            assert {row["project_id"]: row["values"]["summary_dynamic_cost"] for row in rows} == {
                "project-a": 100, "project-b": 200, "unaffected": 70,
            }
            assert result_b.output_revision == result_a.output_revision + 1
            assert {row["project_id"]: row["values"]["financial_output_revision"] for row in rows} == {
                "project-a": result_a.output_revision,
                "project-b": result_b.output_revision,
                "unaffected": seeded.output_revision,
            }
            snapshot = await (await connection.execute(
                "select project_id,values from business_project_financial_snapshot_read "
                "where output_revision=%s order by project_id", (result_b.output_revision,)
            )).fetchall()
            assert snapshot == rows

    _run_async(scenario())
