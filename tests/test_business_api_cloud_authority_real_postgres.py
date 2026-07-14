from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from business_api.ai_analysis_jobs import APPLY_AI_COST_ANALYSIS_JOB_TYPE
from business_api.authority_jobs import ReportSnapshotResult, capture_cost_report_snapshot
from business_api.change_events import canonical_content_hash
from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.models import (
    ComputeJobStartRequest,
    ImpactRule,
    MutationDryRunRequest,
    SourceImportRequest,
    UserContext,
)
from business_api.postgres_mutations import apply_typed_mutation
from business_api.postgres_pool import AsyncPostgresPool
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.schema import record_id_for_key

POSTGRES_DSN = os.environ.get("COSTFLOW_TEST_POSTGRES_DSN", "").strip()
POSTGRES_ADMIN_DSN = os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", "").strip()
CUTOVER_POLICY_PATH = Path(
    os.environ.get(
        "COSTFLOW_TEST_CUTOVER_POLICY_PATH",
        Path(__file__).resolve().parents[1] / "business_api/full_cloud_cutover_policy_v1.json",
    )
)
pytestmark = pytest.mark.skipif(not POSTGRES_DSN, reason="disposable PostgreSQL DSN not configured")


def _body(operation: str, entity_type: str, entity_id: str, payload: dict):
    return MutationDryRunRequest(
        operation=operation,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload,
        client_mutation_id=f"pg-{operation}-{entity_type}",
    )


def test_cutover_before_image_schema_has_post_apply_hash_guard() -> None:
    if not POSTGRES_ADMIN_DSN:
        pytest.skip("disposable PostgreSQL operator DSN not configured")
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(POSTGRES_ADMIN_DSN, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select is_nullable,column_default
                    from information_schema.columns
                    where table_schema='public'
                      and table_name='business_cutover_before_images'
                      and column_name='applied_content_hash'"""
                )
                row = await cur.fetchone()
                assert row is not None
                assert row["is_nullable"] == "NO"
                assert "''::text" in str(row["column_default"])
        finally:
            await conn.close()

    asyncio.run(scenario())


def test_cutover_policy_targets_have_complete_real_postgres_schema_matrix() -> None:
    if not POSTGRES_ADMIN_DSN:
        pytest.skip("disposable PostgreSQL operator DSN not configured")
    if not CUTOVER_POLICY_PATH.is_file():
        pytest.skip("full-cloud cutover policy is not present on this candidate branch")
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    policy = json.loads(CUTOVER_POLICY_PATH.read_text(encoding="utf-8"))
    target_actions: dict[str, set[str]] = {}
    for table_policy in policy["tables"].values():
        target = str(table_policy.get("target_table") or "").strip()
        if target:
            target_actions.setdefault(target, set()).add(
                str(table_policy.get("cloud_absent_action") or "preserve")
            )
    assert len(target_actions) == 39

    async def scenario() -> None:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(POSTGRES_ADMIN_DSN, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                issues: list[str] = []
                for target, actions in sorted(target_actions.items()):
                    await cur.execute(
                        """select column_name,is_nullable,column_default,is_identity,is_generated
                        from information_schema.columns
                        where table_schema='public' and table_name=%s
                        order by ordinal_position""",
                        (target,),
                    )
                    columns = [dict(row) for row in await cur.fetchall()]
                    if not columns:
                        issues.append(f"cutover target is absent: {target}")
                        continue
                    names = {str(row["column_name"]) for row in columns}
                    required = {
                        str(row["column_name"])
                        for row in columns
                        if str(row["is_nullable"]).upper() == "NO"
                        and row["column_default"] is None
                        and str(row["is_identity"]).upper() != "YES"
                        and str(row["is_generated"]).upper() in {"", "NEVER"}
                    }
                    await cur.execute(
                        """select attribute.attname as column_name
                        from pg_catalog.pg_index index_definition
                        join pg_catalog.pg_class target_table
                          on target_table.oid=index_definition.indrelid
                        join pg_catalog.pg_namespace namespace
                          on namespace.oid=target_table.relnamespace
                        join lateral unnest(index_definition.indkey)
                          with ordinality as key(attnum,key_order) on true
                        join pg_catalog.pg_attribute attribute
                          on attribute.attrelid=target_table.oid
                         and attribute.attnum=key.attnum
                        where namespace.nspname='public'
                          and target_table.relname=%s
                          and index_definition.indisprimary
                        order by key.key_order""",
                        (target,),
                    )
                    primary_key = [str(row["column_name"]) for row in await cur.fetchall()]
                    if not primary_key:
                        issues.append(f"cutover target has no primary key: {target}")
                    if not required:
                        issues.append(f"cutover target has no required insert identity: {target}")
                    if "tombstone" in actions:
                        missing = {"org_id", "is_deleted", "deleted_at"} - names
                        if missing:
                            issues.append(
                                f"cutover target lacks tombstones: {target}: {sorted(missing)}"
                            )
                assert not issues, "\n".join(issues)
        finally:
            await conn.close()

    asyncio.run(scenario())


def test_cloud_authority_targets_upsert_tombstone_restore_in_real_postgres() -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        user = UserContext(user_id="pg-user", role="editor", project_ids=[])
        conn = await AsyncConnection.connect(POSTGRES_DSN, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                cases = (
                    (
                        "knowledge_base_entry",
                        "991001",
                        {"id": 991001, "content": "real-postgres"},
                        "cloud_knowledge_base_entries",
                        "id",
                        991001,
                    ),
                    (
                        "reconciliation_result",
                        "991002",
                        {"record_id": 991002, "status": "matched", "payload": {"ok": True}},
                        "cloud_reconciliation_results",
                        "record_id",
                        991002,
                    ),
                    (
                        "ai_cost_analysis",
                        "pg-analysis-991003",
                        {"id": "pg-analysis-991003", "status": "pending"},
                        "ai_cost_analysis",
                        "id",
                        "pg-analysis-991003",
                    ),
                    (
                        "source_version_record",
                        "pg-source:pg-version",
                        {
                            "source_key": "pg-source",
                            "version_id": "pg-version",
                            "row_count": 3,
                        },
                        "cloud_source_version_records",
                        "source_key || ':' || version_id",
                        "pg-source:pg-version",
                    ),
                )
                for entity_type, entity_id, payload, table, key_sql, key_value in cases:
                    for operation in ("upsert", "delete", "restore"):
                        await apply_typed_mutation(
                            cur,
                            _body(operation, entity_type, entity_id, payload),
                            user,
                        )
                    await cur.execute(
                        f"""select revision,is_deleted from {table}
                        where org_id='local' and {key_sql}=%s""",
                        (key_value,),
                    )
                    row = await cur.fetchone()
                    assert row is not None
                    assert int(row["revision"]) == 3
                    assert int(row["is_deleted"]) == 0
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_report_capture_job_persists_authoritative_snapshot_in_real_postgres() -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        run_id = uuid.uuid4().hex
        project_id = f"pg-report-project-{run_id}"
        job_id = f"pg-report-job-{run_id}"
        conn = await AsyncConnection.connect(POSTGRES_DSN, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into business_project_rollup_rows(
                        org_id,project_id,values,output_revision,updated_at
                    ) values('local',%s,%s::jsonb,77,now())""",
                    (
                        project_id,
                        '{"summary_budget_amount":1200,"summary_dynamic_cost":450}',
                    ),
                )
                result = await capture_cost_report_snapshot(
                    cur,
                    {
                        "job_id": job_id,
                        "job_type": "capture_cost_report_snapshot",
                        "project_ids": [project_id],
                        "request_payload": {"label": "Real PG report"},
                    },
                )
                assert isinstance(result, ReportSnapshotResult)
                assert result.output_revision > 0
                assert result.row_count == 1
                await cur.execute(
                    """select snapshot_json,content_hash from cloud_cost_snapshots
                    where org_id='local' and project_id=%s""",
                    (project_id,),
                )
                snapshot = await cur.fetchone()
                assert snapshot is not None
                assert len(str(snapshot["content_hash"])) == 64
                await cur.execute(
                    """select row_count from business_report_capture_outputs
                    where job_id=%s and output_revision=%s""",
                    (job_id, result.output_revision),
                )
                assert int((await cur.fetchone())["row_count"]) == 1
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_source_import_replacement_tombstones_missing_rows_and_keeps_distinct_history() -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        repository = PostgresBusinessRepository(POSTGRES_DSN)
        user = UserContext(user_id="pg-user", role="editor")
        run_id = uuid.uuid4().hex
        source_key = f"pg-source-{run_id}"
        impact = ImpactRule(
            operation="import",
            entity_type="source_rows",
            direct_tables=["source_transactions"],
            read_models=["flow_projection"],
            compute_jobs=[],
            cache_scopes=["source"],
        )
        first = SourceImportRequest(
            source_kind="source_rows",
            source_key=source_key,
            base_revision=0,
            client_import_id=f"pg-import-1-{run_id}",
            idempotency_key=f"pg-import-1-{run_id}",
            rows=[{"record_key": "row-1"}, {"record_key": "row-2"}],
        )
        second = SourceImportRequest(
            source_kind="source_rows",
            source_key=source_key,
            base_revision=1,
            client_import_id=f"pg-import-2-{run_id}",
            idempotency_key=f"pg-import-2-{run_id}",
            rows=[{"record_key": "row-2", "status": "updated"}],
        )
        await repository.import_source(
            first,
            user=user,
            impact=impact,
            operation_id="pg-source-op-1",
            diagnostics_id="pg-source-diag-1",
        )
        await repository.import_source(
            second,
            user=user,
            impact=impact,
            operation_id="pg-source-op-2",
            diagnostics_id="pg-source-diag-2",
        )
        conn = await AsyncConnection.connect(POSTGRES_DSN, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select record_key,revision,is_deleted from source_transactions
                    where source_key=%s order by record_key""",
                    (source_key,),
                )
                rows = [dict(row) for row in await cur.fetchall()]
                assert rows == [
                    {"record_key": "row-1", "revision": 2, "is_deleted": 1},
                    {"record_key": "row-2", "revision": 2, "is_deleted": 0},
                ]
                await cur.execute(
                    """select count(*) as count from cloud_source_import_versions
                    where org_id='local' and source_key=%s
                      and coalesce(is_deleted,0)=0""",
                    (source_key,),
                )
                assert int((await cur.fetchone())["count"]) == 2
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_apply_ai_analysis_job_is_leased_idempotent_revision_guarded_and_multi_project() -> None:
    if not POSTGRES_ADMIN_DSN:
        pytest.skip("disposable PostgreSQL operator DSN not configured")
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        token = uuid.uuid4().hex
        source_key = f"ai-source-{token}"
        source_batch_id = f"ai-batch-{token}"
        record_key = f"request_no:ai-{token}"
        record_id = record_id_for_key(record_key)
        analysis_id = f"ai-analysis-{token}"
        project_ids = (f"ai-p1-{token}", f"ai-p2-{token}")
        project_names = (f"AI Project One {token}", f"AI Project Two {token}")
        cost_codes = (f"91-01-{token[:4]}", f"91-02-{token[:4]}")
        idempotency_key = f"ai-job-{token}"
        stale_idempotency_key = f"ai-job-stale-{token}"
        pool = AsyncPostgresPool(POSTGRES_DSN, min_size=1, max_size=2)
        repository = PostgresBusinessRepository(POSTGRES_DSN, connection_pool=pool)
        admin = await AsyncConnection.connect(POSTGRES_ADMIN_DSN, row_factory=dict_row)
        runtime = None
        first_job_id = ""
        stale_job_id = ""
        output_revision = 0
        try:
            async with admin.cursor() as cur:
                for project_id, project_name in zip(project_ids, project_names, strict=True):
                    await cur.execute(
                        """insert into cloud_project_master(
                          org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                        ) values('local',%s,%s,%s,'{}',1,0)
                        on conflict(org_id,project_id) do update set
                          project_name=excluded.project_name,project_number=excluded.project_number,
                          is_deleted=0""",
                        (project_id, project_name, project_id),
                    )
                for sort_index, code in enumerate(cost_codes, start=1):
                    await cur.execute(
                        """insert into cloud_cost_code_dict(
                          org_id,code,description,desc_zh,scope_en,scope_zh,level,
                          sort_index,revision,is_deleted
                        ) values('local',%s,%s,%s,'','',3,%s,1,0)
                        on conflict(org_id,code) do update set is_deleted=0""",
                        (code, f"AI code {sort_index}", f"AI code {sort_index}", sort_index),
                    )
                await cur.execute(
                    """insert into source_transactions(
                      source_key,record_key,amount,sw_project_addr,desc_project_addr,
                      source_record_id,source_batch_id,org_id,revision,is_deleted
                    ) values(%s,%s,'1000',%s,%s,%s,%s,'local',1,0)""",
                    (
                        source_key,
                        record_key,
                        project_names[0],
                        project_names[0],
                        str(record_id),
                        source_batch_id,
                    ),
                )
                await cur.execute(
                    """insert into ai_cost_analysis(
                      id,org_id,record_id,project_id,status,reported_total,rows_json,
                      revision,is_deleted
                    ) values(%s,'local',%s,%s,'pending',990,%s,1,0)""",
                    (
                        analysis_id,
                        record_id,
                        project_ids[0],
                        json.dumps(
                            [
                                {
                                    "project": project_names[0],
                                    "code": cost_codes[0],
                                    "amount": 600,
                                },
                                {
                                    "project": project_names[1],
                                    "code": cost_codes[1],
                                    "amount": 390,
                                },
                            ],
                            ensure_ascii=False,
                        ),
                    ),
                )
            await admin.commit()

            user = UserContext(
                user_id=f"ai-user-{token}", role="editor", project_ids=list(project_ids)
            )
            request = ComputeJobStartRequest(
                job_type=APPLY_AI_COST_ANALYSIS_JOB_TYPE,
                payload={"analysis_id": analysis_id, "expected_analysis_revision": 1},
                project_ids=["client-untrusted-project"],
                idempotency_key=idempotency_key,
            )
            first = await repository.queue_compute_job(
                request,
                user=user,
                operation_id=f"ai-op-{token}",
                diagnostics_id=f"ai-diag-{token}",
            )
            replay = await repository.queue_compute_job(
                request,
                user=user,
                operation_id=f"ai-op-replay-{token}",
                diagnostics_id=f"ai-diag-replay-{token}",
            )
            first_job_id = first.job_id
            assert first.project_ids == list(project_ids)
            assert replay.job_id == first.job_id
            async with admin.cursor() as cur:
                await cur.execute(
                    "update business_compute_jobs set not_before='1970-01-01' where job_id=%s",
                    (first_job_id,),
                )
            await admin.commit()

            runtime = await AsyncConnection.connect(POSTGRES_DSN, row_factory=dict_row)
            run = await run_compute_projection_jobs(
                runtime,
                max_jobs=1,
                worker_id=f"ai-worker-{token}",
                lease_seconds=30,
                retry_delay_seconds=0,
            )
            assert run.completed == 1
            assert run.failed == 0
            assert run.items[0].job_id == first_job_id
            output_revision = int(run.items[0].output_revision or 0)
            assert output_revision > 0

            async with runtime.cursor() as cur:
                await cur.execute(
                    """select status,revision from ai_cost_analysis
                    where org_id='local' and id=%s""",
                    (analysis_id,),
                )
                assert dict(await cur.fetchone()) == {"status": "applied", "revision": 2}
                await cur.execute(
                    """select level,sort_order,parent_row_id,split_amount,
                              recognized_project_id,recognized_cost_code
                    from split_rows where org_id='local' and record_id=%s
                      and coalesce(is_deleted,0)=0 order by sort_order,row_id""",
                    (record_id,),
                )
                split_rows = [dict(row) for row in await cur.fetchall()]
                assert [int(row["level"]) for row in split_rows] == [1, 3, 3]
                assert (
                    sum(
                        float(row["split_amount"] or 0)
                        for row in split_rows
                        if int(row["level"]) == 3
                    )
                    == 1000.0
                )
                assert {
                    str(row["recognized_project_id"])
                    for row in split_rows
                    if int(row["level"]) == 3
                } == set(project_ids)
                await cur.execute(
                    """select status,attempts,lease_owner,lease_token,output_revision
                    from business_compute_jobs where job_id=%s""",
                    (first_job_id,),
                )
                job = dict(await cur.fetchone())
                assert job["status"] == "succeeded"
                assert int(job["attempts"]) == 1
                assert job["lease_owner"] is None
                assert job["lease_token"] is None
                assert int(job["output_revision"]) == output_revision
                await cur.execute(
                    """select event_sequences,row_count,analysis_revision
                    from business_ai_analysis_apply_outputs where job_id=%s""",
                    (first_job_id,),
                )
                manifest = dict(await cur.fetchone())
                event_sequences = [int(value) for value in manifest["event_sequences"]]
                assert len(event_sequences) == 2
                assert int(manifest["row_count"]) == 3
                assert int(manifest["analysis_revision"]) == 2
                await cur.execute(
                    """select event_sequence,scope_key,authoritative_result,content_hash
                    from business_change_events where event_sequence=any(%s)
                    order by scope_key""",
                    (event_sequences,),
                )
                events = [dict(row) for row in await cur.fetchall()]
                assert [str(row["scope_key"]) for row in events] == sorted(project_ids)
                assert all(
                    str(row["content_hash"])
                    == canonical_content_hash(dict(row["authoritative_result"]))
                    for row in events
                )

            stale = await repository.queue_compute_job(
                ComputeJobStartRequest(
                    job_type=APPLY_AI_COST_ANALYSIS_JOB_TYPE,
                    payload={"analysis_id": analysis_id, "expected_analysis_revision": 1},
                    idempotency_key=stale_idempotency_key,
                ),
                user=user,
                operation_id=f"ai-stale-op-{token}",
                diagnostics_id=f"ai-stale-diag-{token}",
            )
            stale_job_id = stale.job_id
            async with admin.cursor() as cur:
                await cur.execute(
                    "update business_compute_jobs set not_before='1970-01-01' where job_id=%s",
                    (stale_job_id,),
                )
            await admin.commit()
            stale_run = await run_compute_projection_jobs(
                runtime,
                max_jobs=1,
                worker_id=f"ai-stale-worker-{token}",
                lease_seconds=30,
                retry_delay_seconds=0,
            )
            assert stale_run.completed == 0
            assert stale_run.failed == 1
            assert stale_run.items[0].job_id == stale_job_id
            assert stale_run.items[0].status == "failed"
            assert "revision is stale" in stale_run.items[0].detail
        finally:
            if runtime is not None:
                await runtime.close()
            await pool.close()
            try:
                await admin.rollback()
                async with admin.cursor() as cur:
                    await cur.execute(
                        "delete from business_ai_analysis_apply_outputs where job_id=any(%s)",
                        ([value for value in (first_job_id, stale_job_id) if value],),
                    )
                    await cur.execute(
                        "delete from business_change_events where entity_id=%s",
                        (analysis_id,),
                    )
                    await cur.execute(
                        "delete from business_compute_jobs where job_id=any(%s)",
                        ([value for value in (first_job_id, stale_job_id) if value],),
                    )
                    await cur.execute(
                        "delete from business_mutations where entity_id=any(%s)",
                        ([value for value in (first_job_id, stale_job_id) if value],),
                    )
                    await cur.execute(
                        "delete from business_flow_projection_outputs where source_key=%s",
                        (source_key,),
                    )
                    for table in (
                        "business_flow_projection_leaf_rows",
                        "business_flow_projection_rollups",
                        "business_flow_projection_rows",
                    ):
                        await cur.execute(f"delete from {table} where source_key=%s", (source_key,))
                    await cur.execute(
                        "delete from split_rows where org_id='local' and record_id=%s",
                        (record_id,),
                    )
                    await cur.execute(
                        "delete from ai_cost_analysis where org_id='local' and id=%s",
                        (analysis_id,),
                    )
                    await cur.execute(
                        "delete from source_transactions where source_key=%s",
                        (source_key,),
                    )
                    await cur.execute(
                        "delete from cloud_project_master where org_id='local' and project_id=any(%s)",
                        (list(project_ids),),
                    )
                    await cur.execute(
                        "delete from cloud_cost_code_dict where org_id='local' and code=any(%s)",
                        (list(cost_codes),),
                    )
                await admin.commit()
            finally:
                await admin.close()

    asyncio.run(scenario())
