"""Source refreshes preserve unchanged rows, generations and personal edits."""

import asyncio
import uuid

import pytest

from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import RevisionConflict
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark"])
def test_unchanged_refresh_is_metadata_only_and_changed_snapshot_is_scoped(postgres_dsn, source_key):
    _run_async(_refresh(postgres_dsn, source_key))


async def _refresh(dsn, source_key):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    rows = [{"record_key": f"{source_key}:request:{key}", "request_no": f"20260906{index:02}",
             "amount": str(10 * index), "flow_split_amount": str(10 * index), "payee": "Acme", "status": "Approved",
             "flow_type": "Speed Lark" if source_key == "speed_lark" else "Payment - Project Expense (Hard Cost)",
             "desc_project": "16970 Cypress Way", "desc_cost_code": "01-01-0010",
             "sw_project_addr": "16970 Cypress Way", "sw_cost_code": "01-01-0010",
             "source_artifact_path": "first.xlsx", "imported_at": 1, "updated_at": 1}
            for index, key in enumerate(("a", "b", "c"), 1)]
    async def commit(rows, revision, *, mode="snapshot", request=None):
        body = request or SourceImportRequest(source_kind="source_rows", source_key=source_key,
            base_revision=revision, client_import_id=uuid.uuid4().hex, import_mode=mode, rows=rows)
        result = await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id=body.client_import_id, diagnostics_id="refresh-test")
        return result, body
    async def read(sql, params=()):
        async with repository._pool.connection() as conn:
            return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]
    async def finish(expected_cost):
        result = await repository.run_queued_compute_jobs(max_jobs=5)
        assert result.attempted == 5 and result.completed == 5, result.model_dump()
        def verify_readback():
            from business_api.postgres_read_models import PostgresReadModelProvider
            provider = PostgresReadModelProvider(dsn)
            try:
                coverage = provider.source_projection_coverage()
                assert coverage["complete"], coverage
                financial = provider.financial_summary(project_ids=("project-1",), scope_key="project-1")
                assert financial["metrics"]["dynamic_cost"] == expected_cost
            finally:
                provider.close()
        await asyncio.to_thread(verify_readback)
    try:
        async with repository._pool.connection() as conn:
            await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' where project_id='project-1'")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                               "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
            await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                               "values(1,'contracts','recalculate_contract_rollups',0)")
        first, _ = await commit(rows, 0)
        await finish(60)
        original = await read("select * from source_transactions order by record_key")
        original_leaves = await read("select * from business_flow_projection_leaf_rows order by record_key,row_id")
        manifest = await read("select * from business_source_snapshot_manifests")
        heads = await read("select * from business_project_analysis_heads")
        dependencies = await read("select * from business_dependency_revisions order by scope_key")
        assert heads and len(original_leaves) == 3
        # New download paths and receipt times are not new source content.
        same = [{**row, "source_artifact_path": "second.xlsx", "imported_at": 2, "updated_at": 2} for row in reversed(rows)]
        second, request = await commit(same, first.revision)
        assert not second.business_changed and not second.queued_jobs
        assert second.receipt_status == "audit_only" and second.rows_imported == 3
        assert second.revision == first.revision == 1
        assert second.source_meta.updated_at > first.source_meta.updated_at
        assert await read("select * from source_transactions order by record_key") == original
        assert await read("select * from business_source_snapshot_manifests") == manifest
        assert await read("select * from business_project_analysis_heads") == heads
        assert await read("select * from business_flow_projection_leaf_rows order by record_key,row_id") == original_leaves
        assert await read("select * from business_dependency_revisions order by scope_key") == dependencies
        event = await read("select entity_type,authoritative_result from business_change_events where operation_id=%s", (request.client_import_id,))
        assert len(event) == 1 and event[0]["entity_type"] == "source_metadata"
        assert event[0]["authoritative_result"]["source_meta"]["updated_at"] == second.source_meta.updated_at
        replay, _ = await commit([], 0, request=request)
        assert replay == second
        with pytest.raises(RevisionConflict):
            await commit(same, 0)
        # A partial refresh of one unchanged flow keeps absent rows active.
        partial, _ = await commit([same[0]], second.revision, mode="incremental")
        assert not partial.business_changed and not partial.queued_jobs
        assert await read("select * from business_dependency_revisions order by scope_key") == dependencies
        # Change A, remove C, preserve B and its published leaf byte for byte.
        changed, _ = await commit([{**rows[0], "amount": "15", "flow_split_amount": "15"}, rows[1]], partial.revision)
        assert changed.business_changed and changed.revision == 2
        expected_scope = [{"source_key": source_key, "record_key": rows[index]["record_key"]} for index in (0, 2)]
        assert all(job.request_scope["source_records"] == expected_scope for job in changed.queued_jobs if job.job_type != "rebuild_vendor_resolution")
        await finish(35)
        stored = {row["record_key"]: row for row in await read("select * from source_transactions")}
        assert stored[rows[1]["record_key"]] == original[1]
        assert stored[rows[0]["record_key"]]["amount"] == "15"
        assert stored[rows[2]["record_key"]]["is_deleted"] == 1
        leaves = await read("select * from business_flow_projection_leaf_rows order by record_key,row_id")
        assert len(leaves) == 2
        assert next(row for row in leaves if row["record_key"] == rows[1]["record_key"]) == original_leaves[1]
        # Reappearing source identities must be restored and recalculated.
        restored, _ = await commit([rows[2]], changed.revision, mode="incremental")
        assert restored.business_changed and restored.revision == 3
        await finish(65)
        assert (await read("select is_deleted from source_transactions where record_key=%s", (rows[2]["record_key"],)))[0]["is_deleted"] == 0
        if source_key == "payment_lark":
            # A later unchanged refresh may recreate a deleted supplier without
            # rerunning source fingerprints or any Flow split calculation.
            before = await read("select * from business_flow_projection_leaf_rows order by record_key,row_id")
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id='vendor-1'")
            generation = (await read("select revision from business_dependency_revisions where scope_key='global'"))[0]["revision"]
            supplemented, _ = await commit([rows[2]], restored.revision, mode="incremental")
            assert not supplemented.business_changed
            assert (await read("select revision from business_dependency_revisions where scope_key='global'"))[0]["revision"] == generation + 1
            assert [job.job_type for job in supplemented.queued_jobs] == [
                "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"]
            finished = await repository.run_queued_compute_jobs(max_jobs=3)
            assert finished.completed == 3, finished.model_dump()
            assert await read("select * from business_flow_projection_leaf_rows order by record_key,row_id") == before
            automatic = await read("select vendor_id from cloud_vendor_master where is_supplemental and is_deleted=0")
            assert len(automatic) == 1
            resolved = await read("select distinct recognized_vendor_id from business_vendor_resolution_rows")
            assert resolved == [{"recognized_vendor_id": automatic[0]["vendor_id"]}]
    finally:
        await repository._pool.close()
