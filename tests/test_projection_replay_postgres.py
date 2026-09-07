"""Real worker/source replays retain business inputs and dependency generations."""

from psycopg import sql

from business_api.impact import ImpactGraph
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_master_edit_history_postgres import _commit
from tests.test_postgres_ramp_reconciliation import _bind_request, _request, _row
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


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


def test_ramp_audit_only_refresh_keeps_dependency_generation_and_business_inputs(postgres_dsn):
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
            tables = ("business_dependency_revisions", "business_revisions", "business_compute_jobs",
                      "business_source_snapshot_manifests", "split_rows", "cell_state")
            before = await _business_hashes(repository, tables)
            async with repository._pool.connection() as conn:
                original = await (await conn.execute("select record_key,amount,canonical_content_hash,revision "
                                                    "from source_transactions order by record_key")).fetchall()
            replay = await submit(_request(rows=[_row(raw_hash="e" * 64, provisional_key="ramp:other")],
                                           base_revision=first.revision, key="ramp-audit"))
            assert not replay.business_changed and replay.receipt_status == "audit_only"
            assert replay.revision == first.revision and replay.queued_jobs == []
            assert replay.source_meta.updated_at > first.source_meta.updated_at
            assert await _business_hashes(repository, tables) == before
            async with repository._pool.connection() as conn:
                current = await (await conn.execute("select record_key,amount,canonical_content_hash,revision "
                                                   "from source_transactions order by record_key")).fetchall()
                assert current == original
                audit = await (await conn.execute("select count(*) as count from source_import_batches")).fetchone()
                assert audit["count"] == 2
        finally:
            await repository._pool.close()
    _run_async(scenario())
