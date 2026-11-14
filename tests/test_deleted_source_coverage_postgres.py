"""Deleting a source's final leaf publishes zero, while missing inputs stay blocked."""

import asyncio
import uuid

import pytest

from business_api.authority_jobs import recalculate_contract_rollups
from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, SourceImportRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import _build_with_transaction_reader
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_input_coverage_postgres import _coverage
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("publication_mode", ["eager", "deferred_v1"])
def test_final_leaf_delete_restore_and_invalid_zero_proofs(postgres_dsn, monkeypatch, publication_mode):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", publication_mode)
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="empty-flow", role="super_admin")
        impact = ImpactGraph()

        async def read(sql, params=()):
            async with repository._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]

        def coverage():
            provider = PostgresReadModelProvider(postgres_dsn)
            try:
                return (provider.project_input_coverage(project_ids=("project-1",)),
                        provider.project_input_coverage(project_ids=("project-1",),
                            source_records=(("speed_lark", "speed_lark:request:empty-1"),)),
                        provider.source_projection_coverage())
            finally:
                provider.close()

        try:
            # Complete the real one-time startup change before sealing inputs.
            # First-time supplier retirement legitimately invalidates old proofs.
            from business_api.supplier_retirement import ensure_supplier_retirement

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await ensure_supplier_retirement(cur)
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                                   "('local','01-74-0000','Cleaning',2)")
                # A real empty baseline keeps the output and revision counter aligned.
                async with conn.cursor() as cur:
                    baseline = await recalculate_contract_rollups(cur, {"job_id": "empty-contracts"})
                    assert baseline.output_revision == 1 and baseline.row_count == 0
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=[{
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-01T00:00:00Z"}},
                    "record_key": f"speed_lark:request:empty-{index}", "request_no": f"20260911{index:04}",
                    "amount": "32.78", "flow_split_amount": "32.78", "payee": "Home Depot",
                    "status": "Approved", "flow_type": "Speed Lark", "desc_project": "16970 Cypress Way",
                    "desc_cost_code": "01-74-0000", "sw_project_addr": "16970 Cypress Way", "sw_cost_code": "01-74-0000"
                } for index in (1, 2)])
            await repository.import_source(body, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=body.client_import_id, diagnostics_id="empty-import")
            assert not (await repository.run_queued_compute_jobs(max_jobs=20)).failed
            originals = await read("select * from source_transactions order by record_key")
            leaves = await read("select * from business_flow_projection_leaf_rows where is_leaf order by record_key")
            assert len(leaves) == 2
            target = leaves[0]
            before = await asyncio.to_thread(coverage)
            assert all(result["complete"] for result in before), before

            # Coverage must distinguish a missing record from an extra one,
            # and reject stale leaves even when all row counts still match.
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                cases = [
                    ("delete from business_source_fingerprint_rows where record_key=%s",
                     (target["record_key"],), {"fingerprint.rows", "fingerprint.missing_rows"}, set()),
                    ("update business_source_fingerprint_rows set record_key='orphan' where record_key=%s",
                     (target["record_key"],), {"fingerprint.missing_rows", "fingerprint.extra_rows"}, set()),
                    ("delete from business_flow_projection_leaf_rows where row_id=%s",
                     (target["row_id"],), {"flow.rows", "flow.missing_rows"}, {"leaf.rows", "leaf.missing_rows"}),
                    ("update business_flow_projection_leaf_rows set record_key='orphan' where row_id=%s",
                     (target["row_id"],), {"flow.missing_rows", "flow.extra_rows"}, {"leaf.missing_rows", "leaf.extra_rows"}),
                    ("update business_flow_projection_leaf_rows set source_batch_id='stale' where row_id=%s",
                     (target["row_id"],), {"flow.stale_rows"}, {"leaf.stale_rows"}),
                    ("insert into business_flow_projection_leaf_rows "
                     "(org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,source_batch_id,output_revision) "
                     "select org_id,source_key,record_key,record_id,'stale-sibling',level,sort_order,true,'stale',output_revision-1 "
                     "from business_flow_projection_leaf_rows leaf where row_id=%s",
                     (target["row_id"],), {"flow.stale_rows"}, {"leaf.stale_rows"}),
                    ("insert into business_flow_projection_leaf_rows "
                     "(org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,source_batch_id,output_revision) "
                     "select org_id,source_key,record_key,record_id,'current-sibling',level,sort_order,true,source_batch_id,output_revision "
                     "from business_flow_projection_leaf_rows leaf where row_id=%s",
                     (target["row_id"],), set(), set()),
                ]
                for sql, params, source_missing, global_missing in cases:
                    await cur.execute("savepoint invalid_source_coverage")
                    await cur.execute(sql, params)
                    result = await _build_with_transaction_reader(cur, lambda fetchall:
                        PostgresReadModelProvider("", query_runner=fetchall,
                            query_runner_trust_jsonb=True).source_projection_coverage())
                    assert result["complete"] is (not source_missing and not global_missing), (sql, result)
                    assert source_missing <= set(result["sources"][0]["missing_requirements"]), (sql, result)
                    assert global_missing <= set(result["global_projection"]["missing_requirements"]), (sql, result)
                    await cur.execute("rollback to savepoint invalid_source_coverage")

            async def mutate(operation):
                stored = await read("select revision from split_rows where row_id=%s", (target["row_id"],))
                revision = stored[0]["revision"] if stored else target["output_revision"]
                command = MutationDryRunRequest(operation=operation, entity_type="split_row", entity_id=target["row_id"],
                    revision_scope="row", expected_revision=revision, client_mutation_id=uuid.uuid4().hex,
                    payload={"row_id": target["row_id"], "project_id": "project-1"})
                await repository.commit_mutation(command, user=user, impact=impact.resolve(operation, "split_row"),
                    operation_id=command.client_mutation_id, diagnostics_id="empty-delete-restore")
                jobs = await repository.run_queued_compute_jobs(max_jobs=20)
                assert not jobs.failed, jobs.model_dump()

            await mutate("delete")
            after = await asyncio.to_thread(coverage)
            assert all(result["complete"] for result in after), after
            assert after[0]["active_source_count"] == 2
            assert after[1]["active_source_count"] == 1
            assert after[2]["global_projection"]["active_source_count"] == 2
            assert len(await read("select row_id from business_flow_projection_leaf_rows where is_leaf")) == 1
            assert await read("select * from source_transactions order by record_key") == originals

            # The idle worker must not turn a successful last-leaf deletion
            # into endless global rebuilds and permanently pending views.
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                assert await ensure_required_projection_bootstrap_jobs(cur) == ()
                assert await ensure_required_projection_bootstrap_jobs(cur) == ()

            # Unchanged import may repair the vendor master without scheduling
            # FLOW. Its coverage gate must reuse the same proven zero result.
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id in "
                                   "(select recognized_vendor_id from business_vendor_resolution_rows)")
            unchanged = body.model_copy(update={"base_revision": 1, "client_import_id": uuid.uuid4().hex})
            refresh = await repository.import_source(unchanged, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=unchanged.client_import_id, diagnostics_id="empty-unchanged-refresh")
            assert [job.job_type for job in refresh.queued_jobs] == [
                "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"]
            refreshed = await repository.run_queued_compute_jobs(max_jobs=20)
            assert not refreshed.failed, refreshed.model_dump()
            assert all(result["complete"] for result in await asyncio.to_thread(coverage))

            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select job_id from business_compute_jobs where "
                                  "jsonb_array_length(coalesce(output_detail->'empty_source_records','[]'::jsonb))>0")
                proof_job = (await cur.fetchone())["job_id"]
                cases = [
                    ("missing proof", "update business_compute_jobs set output_detail=output_detail-'empty_source_records' where job_id=%s", (proof_job,)),
                    ("failed output", "update business_compute_jobs set status='failed' where job_id=%s", (proof_job,)),
                    ("cancelled output", "update business_compute_jobs set cancel_requested_at=now() where job_id=%s", (proof_job,)),
                    ("missing output manifest", "update business_compute_jobs set output_revision=999999 where job_id=%s", (proof_job,)),
                    ("foreign proof", "update business_compute_jobs set output_detail=jsonb_set(output_detail,'{empty_source_records,0,org_id}','\"foreign\"') where job_id=%s", (proof_job,)),
                    ("new source batch", "update source_transactions set source_batch_id='new-batch' where record_key=%s", (target["record_key"],)),
                    ("new source revision", "update source_transactions set revision=revision+1 where record_key=%s", (target["record_key"],)),
                    ("changed source content", "update source_transactions set amount='99' where record_key=%s", (target["record_key"],)),
                    ("changed deletion input", "update split_rows set leaf_overrides_json='{\"remark\":\"changed\"}' where row_id=%s", (target["row_id"],)),
                    ("restored input awaiting projection", "update split_rows set is_deleted=0,revision=revision+1 where row_id=%s", (target["row_id"],)),
                ]
                for label, sql, params in cases:
                    await cur.execute("savepoint invalid_zero_output")
                    await cur.execute(sql, params)
                    result = await _coverage(cur, source_records=(("speed_lark", target["record_key"]),))
                    assert not result["complete"], label
                    assert "leaf.missing_or_stale_rows" in result["missing_counts"], (label, result)
                    queued = await ensure_required_projection_bootstrap_jobs(cur)
                    if label == "failed output":
                        # Its retryable job already owns repair; do not queue
                        # a competing operation while that job is active.
                        assert queued == (), label
                    else:
                        assert "rebuild_split_rows" in queued, label
                    await cur.execute("rollback to savepoint invalid_zero_output")
                await cur.execute("savepoint pending_new_projection")
                await _queue_job(conn, "empty-late-flow", ["project-1"], status="dead")
                await cur.execute("update business_compute_jobs set job_type='rebuild_split_rows',request_scope="
                    "jsonb_build_object('source_records',jsonb_build_array(jsonb_build_object("
                    "'source_key','speed_lark','record_key',%s::text))) where job_id='empty-late-flow'", (target["record_key"],))
                pending = await _coverage(cur, source_records=(("speed_lark", target["record_key"]),))
                assert not pending["complete"] and pending["missing_counts"]["source.project_jobs_pending"] == 1
                await cur.execute("rollback to savepoint pending_new_projection")
                await cur.execute("savepoint genuinely_missing_sibling")
                await cur.execute("delete from business_flow_projection_leaf_rows where row_id=%s", (leaves[1]["row_id"],))
                assert not (await _coverage(cur))["complete"], "A different source's deletion cannot cover a missing sibling source"
                assert "rebuild_split_rows" in await ensure_required_projection_bootstrap_jobs(cur)
                await cur.execute("rollback to savepoint genuinely_missing_sibling")
            changed = body.model_copy(update={"base_revision": 1, "client_import_id": uuid.uuid4().hex,
                "import_mode": "incremental", "rows": [{**body.rows[0], "amount": "64", "flow_split_amount": "64",
                    "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}}}]})
            await repository.import_source(changed, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=changed.client_import_id, diagnostics_id="empty-new-source-batch")
            rebuilt = await repository.run_queued_compute_jobs(max_jobs=20)
            assert not rebuilt.failed, rebuilt.model_dump()
            assert all(result["complete"] for result in await asyncio.to_thread(coverage))
            assert len(await read("select row_id from business_flow_projection_leaf_rows where is_leaf")) == 1
            updated_sources = await read("select * from source_transactions order by record_key")
            assert updated_sources[0]["amount"] == "64" and updated_sources[1]["amount"] == originals[1]["amount"]
            await mutate("restore")
            restored = await asyncio.to_thread(coverage)
            assert all(result["complete"] for result in restored), restored
            assert len(await read("select row_id from business_flow_projection_leaf_rows where is_leaf")) == 2
            assert await read("select * from source_transactions order by record_key") == updated_sources
        finally:
            await repository._pool.close()

    _run_async(scenario())
