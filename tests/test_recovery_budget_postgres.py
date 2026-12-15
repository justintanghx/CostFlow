"""Real PG publication contract for retained per-project recovery budgets.

Uses the existing disposable-schema fixture and synthetic business rows only.
The retained failed audit is a seeded historical state, not a simulated query.
"""

import asyncio
import uuid

import pytest
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from business_api.compute_projection_jobs import (
    REQUIRED_PROJECTION_BOOTSTRAP_LOCK,
    ensure_required_projection_bootstrap_jobs,
)
from business_api.deferred_project_publication import DEFERRED_PUBLICATION_MODE
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.recovery_inputs import recovery_target
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_deferred_project_publication_postgres import _initial_financial, _rows, _status
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


@pytest.mark.parametrize("repair", ["source", "ledger", "financial", "vendor"])
def test_repaired_source_publishes_unclaimed_projects_once(postgres_dsn, monkeypatch, repair):
    from business_api.compute_projection_jobs import (
        _coalesce_source_recovery_projects,
        _enqueue_projection_bootstrap,
        _projection_recovery_target_retained,
    )

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        projects = ["deferred-peer", "project-1"]
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                target = await recovery_target(cur)
                targets = {p: await recovery_target(cur, project_id=p) for p in projects}
                sources = [{"source_key": "retired-source", "source_batch_id": "empty", "row_count": 0}] if repair == "source" else []
                upstream = {"source": ["rebuild_vendor_resolution", "recalculate_supplier_rollups"],
                            "vendor": ["rebuild_vendor_resolution", "recalculate_supplier_rollups"],
                            "ledger": ["recalculate_contract_rollups"], "financial": []}[repair]
                await _enqueue_projection_bootstrap(
                    cur, repair_sources=sources,
                    global_job_types=[*upstream, "recalculate_project_rollups"],
                    project_ids=projects, policy_upgrade=False, target=target, targets=[target, *targets.values()],
                    scoped=False, financial_targets=targets)
                await _coalesce_source_recovery_projects(cur, operation_id="unrelated")
                await cur.execute("""select count(*) as waiting from business_compute_jobs
                    where operation_id=%s and status='queued' and job_type='recalculate_project_rollups'""",
                    ("projection-bootstrap-" + target,))
                assert (await cur.fetchone())["waiting"] == 2
                await _coalesce_source_recovery_projects(cur, operation_id="projection-bootstrap-" + target)
                await _coalesce_source_recovery_projects(cur)
                for t in targets.values():
                    assert await _projection_recovery_target_retained(cur, t, failed_only=True)
            run = await repository.run_queued_compute_jobs(max_jobs=8)
            assert run.completed == {"ledger": 2, "source": 5, "financial": 1, "vendor": 3}[repair], run.model_dump()
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("""select project_ids,status,job_id,request_scope from business_compute_jobs
                    where operation_id=%s and job_type='recalculate_project_rollups' order by status""",
                    ("projection-bootstrap-" + target,))
                old, live = await cur.fetchall()
                assert old["status"] == "cancelled" and live["status"] == "succeeded"
                assert old["request_scope"]["_coalesced_into_job_id"] == live["job_id"]
                assert live["project_ids"] == live["request_scope"]["write_project_ids"] == projects
                for t in targets.values():
                    assert not await _projection_recovery_target_retained(cur, t, failed_only=True)
            for project in projects:
                assert _status(postgres_dsn, project)["state"] == "ready"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_completed_standalone_source_refresh_repairs_current_vendor_bindings_once(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    from tests.test_project_analysis_outputs_postgres import _seed

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into business_source_snapshot_manifests"
                                   "(source_key,revision,content_hash,row_count,source_batch_id) "
                                   "values('ramp',1,'fixture',2,'same-import')")
                await conn.execute("update source_transactions set source_batch_id='same-import', "
                                   "sw_project_addr='Published project', sw_cost_code='01-01-0010'")
            for kind in ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                         "recalculate_supplier_rollups", "recalculate_project_rollups"):
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, kind, [], job_type=kind, request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
                    await conn.execute("update business_compute_jobs set operation_id='initial-import' where job_id=%s", (kind,))
                    if kind in ("fingerprint_source_rows", "rebuild_split_rows"):
                        await conn.execute("update business_compute_jobs set source_key='ramp',source_batch_id='same-import' "
                                           "where job_id=%s", (kind,))
                run = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(kind,))
                assert run.completed == 1, run.model_dump()
            for split_id in ("split-again", "another-request"):
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, split_id, [], job_type="rebuild_split_rows")
                    await conn.execute("update business_mutations set entity_type='compute_job',operation='start' "
                                       "where audit_id=%s", (split_id,))
                    await conn.execute("update business_compute_jobs set source_key='ramp',source_batch_id='same-import' "
                                       "where job_id=%s", (split_id,))
                run = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(split_id,))
                assert run.completed == 1, run.model_dump()
                async with repository._pool.connection() as conn, conn.cursor() as cur:
                    jobs = await ensure_required_projection_bootstrap_jobs(cur)
                    assert set(jobs) == {"rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"}
                    await cur.execute("select request_scope from business_compute_jobs where status='queued'")
                    scopes = [row["request_scope"] for row in await cur.fetchall()]
                    assert len(scopes) == 3
                    assert all(scope["vendor_input_repair"] and scope["source_records"] == [
                        {"source_key": "ramp", "record_key": f"published-{i}"} for i in (1, 2)] for scope in scopes)
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
                run = await repository.run_queued_compute_jobs(max_jobs=3)
                assert run.completed == 3 and not run.failed, run.model_dump()
                assert not await _rows(repository, "select 1 from business_flow_projection_leaf_rows l "
                    "left join business_vendor_resolution_rows v using(org_id,source_key,record_key) "
                    "where l.is_leaf and l.output_revision is distinct from v.flow_output_revision")
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_joint_recovery_waits_for_live_native_page_before_its_project_set_is_known(postgres_dsn):
    from business_api.compute_projection_jobs import _project_publication_inputs_ready

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                publisher = {"job_type": "recalculate_project_rollups", "project_ids": ["first", "second"],
                             "request_scope": {"scope_version": 2, "scope_kind": "projects", "bootstrap": True}}
                await _queue_job(conn, "unassigned-page", [], job_type="rebuild_split_rows",
                    request_scope={"scope_version": 2, "scope_kind": "records",
                                   "source_records": [{"source_key": "payment_lark", "record_key": "row"}]})
                assert not await _project_publication_inputs_ready(cur, publisher)
                assert await _project_publication_inputs_ready(cur, dict(publisher, project_ids=["first"]))
                previous_page = dict(publisher, request_scope={
                    "scope_version": 2, "scope_kind": "records", "source_contract_followup_v1": True,
                    "source_records": [{"source_key": "payment_lark", "record_key": "previous"}]})
                assert not await _project_publication_inputs_ready(cur, previous_page)
                await cur.execute("""update business_compute_jobs set project_ids='["unrelated"]'::jsonb
                                     where job_id='unassigned-page'""")
                assert await _project_publication_inputs_ready(cur, previous_page)
                await cur.execute("update business_compute_jobs set project_ids='[]'::jsonb where job_id='unassigned-page'")
                await cur.execute("update business_compute_jobs set status='succeeded' where job_id='unassigned-page'")
                assert await _project_publication_inputs_ready(cur, publisher)
                assert await _project_publication_inputs_ready(cur, previous_page)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_other_project_commit_does_not_republish_consumed_project_seal(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        retained_job = "retained-p1-financial-failure"
        p2 = "deferred-peer"
        publication_sql = """select publication.financial_revision,publication.input_hash,
            publication.presentation_hash,version.content_hash as financial_hash
            from business_project_financial_publications publication
            join business_project_financial_versions version using(org_id,project_id,financial_revision)
            where publication.org_id='local' and publication.project_id='project-1'
              and publication.output_revision=(select max(output_revision) from business_project_rollup_outputs)"""
        try:
            # Retained targets must describe the post-startup input generation,
            # not precede the real one-time supplier retirement migration.
            from business_api.supplier_retirement import ensure_supplier_retirement

            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await ensure_supplier_retirement(cur)

            async def current_identity(conn):
                # The initial financial fixture seeds FLOW revision 1 directly.
                # Include its producer so this scenario exercises an independent
                # project edit after startup, without a pending policy migration.
                from business_api.compute_projection_jobs import (
                    _STALE_PROJECT_POLICY_SQL,
                    PROJECT_IDENTITY_POLICY,
                )

                await _queue_job(conn, "initial-identity", [], status="succeeded", job_type="rebuild_project_resolution")
                await conn.execute("""update business_compute_jobs set output_revision=1,
                    output_detail=jsonb_build_object('project_identity_policy',%s::text)
                    where job_id='initial-identity'""", (PROJECT_IDENTITY_POLICY,))
                state = await (await conn.execute("select " + _STALE_PROJECT_POLICY_SQL + " as stale",
                                                  (PROJECT_IDENTITY_POLICY,))).fetchone()
                assert state["stale"] is False

            await _initial_financial(repository, seed_extension=current_identity)
            p1_before = await _rows(repository, publication_sql)
            assert len(p1_before) == 1
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    old_targets = [await recovery_target(cur),
                                   await recovery_target(cur, project_id="project-1"),
                                   await recovery_target(cur, project_id=p2)]
                await _queue_job(conn, retained_job, ["project-1"], status="dead", request_scope={
                    "scope_version": 2, "scope_kind": "projects", "write_project_ids": ["project-1"],
                    "comparison_project_ids": ["project-1"], "publication_mode": DEFERRED_PUBLICATION_MODE})
                await conn.execute("update business_mutations set entity_type='compute_projection',"
                    "operation='bootstrap',payload=%s where audit_id=%s",
                    (Jsonb({"recovery_targets": old_targets}), retained_job))
                await conn.execute("update business_compute_jobs set attempts=max_attempts,"
                    "last_error='synthetic retained financial failure' where job_id=%s", (retained_job,))
                # Preserve a genuine shared upstream repair requirement.
                await conn.execute("update business_contract_rollup_outputs set row_count=row_count+1 "
                    "where output_revision=(select max(output_revision) from business_contract_rollup_outputs)")

            edit = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id=p2,
                expected_revision=0, client_mutation_id=uuid.uuid4().hex,
                payload={"field_key": "project_type", "new_value": "Residential"})
            committed = await repository.commit_mutation(edit, user=UserContext(user_id="test", role="super_admin"),
                impact=ImpactGraph().resolve("upsert", "project_profile"),
                operation_id=uuid.uuid4().hex, diagnostics_id="cross-project-recovery-budget")
            async with repository._pool.connection() as conn:
                # Model a terminal original calculation after the actual input
                # commit, so it cannot remain a live owner of the new p2 input.
                await conn.execute("update business_compute_jobs set status='dead',attempts=max_attempts,"
                    "last_error='synthetic original calculation failure' where audit_id=%s", (committed.audit_id,))
                async with conn.cursor() as cur:
                    assert await recovery_target(cur, project_id="project-1") == old_targets[1]
                    assert await recovery_target(cur, project_id=p2) != old_targets[2]
                    required = await ensure_required_projection_bootstrap_jobs(cur)
                    assert "recalculate_contract_rollups" in required
                    assert "recalculate_project_rollups" in required

            jobs = await _rows(repository, "select job.job_id,job.job_type,job.project_ids,job.request_scope "
                "from business_compute_jobs job join business_mutations audit using(audit_id) "
                "where audit.entity_type='compute_projection' and audit.operation='bootstrap' "
                "and audit.audit_id<>%s", (retained_job,))
            financial = [job for job in jobs if job["job_type"] == "recalculate_project_rollups"]
            assert len(financial) == 1
            assert financial[0]["project_ids"] == [p2]
            assert financial[0]["request_scope"]["scope_kind"] == "projects"
            assert financial[0]["request_scope"]["write_project_ids"] == [p2]
            assert financial[0]["request_scope"]["comparison_project_ids"] == [p2]
            run = await repository.run_queued_compute_jobs(max_jobs=20,
                target_job_ids=tuple(job["job_id"] for job in jobs))
            assert run.completed == len(jobs) and not run.failed, run.model_dump()
            assert await _rows(repository, publication_sql) == p1_before
            assert _status(postgres_dsn, "project-1")["state"] == "failed"
            assert _status(postgres_dsn, p2)["state"] == "ready"
            retained = await _rows(repository, "select status,last_error from business_compute_jobs where job_id=%s",
                                   (retained_job,))
            assert retained == [{"status": "dead", "last_error": "synthetic retained financial failure"}]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_two_connections_admit_one_recovery_for_same_target(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                await _queue_job(conn, "concurrent-recovery-history", ["project-1"], status="dead",
                    request_scope={"scope_version": 2, "scope_kind": "projects",
                                   "write_project_ids": ["project-1"], "comparison_project_ids": ["project-1"]})

            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as first:
                async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as second:
                    assert first.info.backend_pid != second.info.backend_pid
                    await first.execute("set statement_timeout='8s'")
                    await second.execute("set statement_timeout='8s'")
                    await first.execute("select pg_advisory_xact_lock(%s)", (REQUIRED_PROJECTION_BOOTSTRAP_LOCK,))
                    async with first.cursor() as cur:
                        first_result = await ensure_required_projection_bootstrap_jobs(cur)
                    assert first_result

                    async def second_admission():
                        async with second.cursor() as cur:
                            return await ensure_required_projection_bootstrap_jobs(cur)

                    contender = asyncio.create_task(second_admission())
                    try:
                        async def wait_until_blocked():
                            while True:
                                row = await (await first.execute(
                                    "select %s=any(pg_blocking_pids(%s)) as blocked",
                                    (first.info.backend_pid, second.info.backend_pid))).fetchone()
                                if row["blocked"]:
                                    return
                                await asyncio.sleep(0.01)

                        await asyncio.wait_for(wait_until_blocked(), timeout=3)
                        await first.commit()
                        assert await asyncio.wait_for(contender, timeout=5) == ()
                        await second.commit()
                    finally:
                        if not contender.done():
                            contender.cancel()
                            await asyncio.gather(contender, return_exceptions=True)

            audits = await _rows(repository, "select audit_id from business_mutations "
                "where entity_type='compute_projection' and operation='bootstrap'")
            assert len(audits) == 1
            jobs = await _rows(repository, "select job_type,project_ids,idempotency_key from business_compute_jobs "
                               "where audit_id=%s", (audits[0]["audit_id"],))
            assert jobs
            assert len({row["idempotency_key"] for row in jobs}) == len(jobs)
            financial = [tuple(row["project_ids"]) for row in jobs if row["job_type"] == "recalculate_project_rollups"]
            assert financial and len(set(financial)) == len(financial)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_recovery_input_migration_starts_legacy_rows_at_zero(postgres_dsn):
    from business_api.dependency_scopes import DependencyScope, acquire_scope
    from business_api.recovery_inputs import advance_input_revision
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
    from tests.test_source_generation_lease_postgres import _refresh_test_admin

    # Reconstruct pre-090 only inside the fixture's allowlisted disposable schema.
    # Dropping the column removes its dependent index, but not the payload index.
    with _refresh_test_admin(postgres_dsn) as setup:
        schema = setup.execute("select current_schema()").fetchone()[0]
        setup.execute(sql.SQL("drop index {}.business_projection_recovery_targets")
                      .format(sql.Identifier(schema)))
        setup.execute("alter table business_dependency_revisions drop column input_revision")
        setup.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
                      "values('local','project:project-1',17) "
                      "on conflict(org_id,scope_key) do update set revision=17")
        setup.execute(_schema_scoped_sql("business_api/sql/090_recovery_input_revisions.sql", schema))
        assert setup.execute("select revision,input_revision from business_dependency_revisions "
                             "where org_id='local' and scope_key='project:project-1'").fetchone() == (17, 0)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        scope = DependencyScope(project_ids=("project-1",))
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    legacy_target = await recovery_target(cur, project_id="project-1")
            with pytest.raises(RuntimeError, match="synthetic rollback"):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await acquire_scope(cur, scope)
                        await advance_input_revision(cur, scope)
                        raise RuntimeError("synthetic rollback")
            rows = await _rows(repository, "select revision,input_revision from business_dependency_revisions "
                               "where org_id='local' and scope_key='project:project-1'")
            assert rows == [{"revision": 17, "input_revision": 0}]
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await recovery_target(cur, project_id="project-1") == legacy_target
                    await acquire_scope(cur, scope)
                    await advance_input_revision(cur, scope)
            rows = await _rows(repository, "select revision,input_revision from business_dependency_revisions "
                               "where org_id='local' and scope_key='project:project-1'")
            assert rows == [{"revision": 18, "input_revision": 1}]
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await recovery_target(cur, project_id="project-1") != legacy_target
        finally:
            await repository._pool.close()

    _run_async(scenario())
