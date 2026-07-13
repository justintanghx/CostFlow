from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from business_api.authority_jobs import ReportSnapshotResult, capture_cost_report_snapshot
from business_api.models import ImpactRule, MutationDryRunRequest, SourceImportRequest, UserContext
from business_api.postgres_mutations import apply_typed_mutation
from business_api.postgres_repository import PostgresBusinessRepository

POSTGRES_DSN = os.environ.get("COSTFLOW_TEST_POSTGRES_DSN", "").strip()
POSTGRES_ADMIN_DSN = os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", "").strip()
CUTOVER_POLICY_PATH = Path(
    os.environ.get(
        "COSTFLOW_TEST_CUTOVER_POLICY_PATH",
        Path(__file__).resolve().parents[1] / "config/full_cloud_cutover_policy_v1.json",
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
                    primary_key = [
                        str(row["column_name"]) for row in await cur.fetchall()
                    ]
                    if not primary_key:
                        issues.append(f"cutover target has no primary key: {target}")
                    if not required:
                        issues.append(
                            f"cutover target has no required insert identity: {target}"
                        )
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
