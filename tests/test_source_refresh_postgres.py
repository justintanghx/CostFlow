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


@pytest.mark.parametrize(("source_batch", "leaf_batches", "rejected"), [
    (None, [None, None], False), ("", ["", ""], False), ("new", ["new", "new"], False),
    ("new", ["new", "old"], True), (None, [""], True), ("", [None], True),
])
def test_automatic_source_batch_guard_preserves_null_identity_and_checks_every_leaf(source_batch, leaf_batches, rejected):
    from business_api.repository import MutationRejected
    from business_api.split_edit_inputs import require_current_automatic_source

    class Cursor:
        async def execute(self, sql, params):
            assert "from source_transactions" in sql and "coalesce(is_deleted,0)=0" in sql
            assert params == ("local", "speed_lark", "guard-record")

        async def fetchone(self):
            return {"source_batch_id": source_batch}

    rows = [{"org_id": "local", "source_key": "speed_lark", "record_key": "guard-record",
             "source_batch_id": batch} for batch in leaf_batches]
    if rejected:
        with pytest.raises(MutationRejected) as error:
            _run_async(require_current_automatic_source(Cursor(), rows, org_id="local"))
        assert error.value.status_code == 409 and error.value.code == "split_projection_pending"
    else:
        _run_async(require_current_automatic_source(Cursor(), rows, org_id="local"))


@pytest.mark.parametrize(("dormant", "interleaved"), [(False, False), (True, False), (False, True)],
                         ids=["first-edit", "dormant-input", "interleaved-independent-edit"])
def test_source_refresh_rejects_stale_automatic_edit_before_materializing_amount(postgres_dsn, dormant, interleaved):
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_mutations import _materialize_automatic_projection_tree
    from business_api.repository import MutationRejected

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="source-edit-race", role="super_admin")
        impact = ImpactGraph()

        async def read(sql, params=()):
            async with repository._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]

        async def import_rows(rows, revision):
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=revision, client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            return await repository.import_source(request, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="stale-auto-import")

        def command(row, value="01-01-0020"):
            return MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                field_key="recognized_cost_code", expected_revision=row.get("revision", row["output_revision"]),
                revision_scope="row", client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": row["row_id"], "project_id": "project-1",
                         "field_key": "recognized_cost_code", "new_value": value})

        async def edit(row):
            body = command(row)
            return await repository.commit_mutation(body, user=user, impact=impact.resolve("update", "split_row"),
                operation_id=body.client_mutation_id, diagnostics_id="stale-auto-edit")

        async def state():
            return {table: await read("select to_jsonb(value) as row from " + table +
                " value order by to_jsonb(value)::text") for table in (
                    "source_transactions", "split_rows", "business_revisions", "business_mutations",
                    "business_compute_jobs", "business_change_events", "business_audit_history")}

        async def rejects_without_writes(row):
            before = await state()
            rejected = None
            try:
                await edit(row)
            except MutationRejected as exc:
                rejected = exc
            materialized = await read("select split_amount,is_user_modified from split_rows where row_id=%s",
                                      (row["row_id"],))
            assert rejected is not None, {"unexpected_successful_edit": materialized,
                "source_amount": "200", "old_leaf_amount": "100"}
            assert rejected.status_code == 409 and rejected.code == "split_projection_pending"
            assert await state() == before

        try:
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' "
                                   "where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                                   "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                                   "('local','01-01-0010','Original',3),('local','01-01-0020','Changed',3)")
                await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                   "values(1,'stale-auto-contracts','recalculate_contract_rollups',0)")
            rows = [{"record_key": f"speed_lark:request:stale-{key}", "request_no": f"20260909{index:04}",
                     "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                     "flow_type": "Speed Lark", "desc_project": "16970 Cypress Way",
                     "desc_cost_code": "01-01-0010", "sw_project_addr": "16970 Cypress Way",
                     "sw_cost_code": "01-01-0010"} for index, key in enumerate(("b", "c"), 1)]
            imported = await import_rows(rows, 0)
            completed = await repository.run_queued_compute_jobs(max_jobs=5)
            assert completed.attempted == completed.completed == 5
            leaves = await read("select * from business_flow_projection_leaf_rows where is_leaf order by record_key")
            assert len(leaves) == 2 and all(row["split_amount"] == 100 for row in leaves)
            target, unchanged = leaves
            if dormant:
                # Use the real materializer and genuine published input; do not
                # manufacture a split amount or a source/projection identity.
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        from business_api.financial_ledger_accounting import (
                            lock_accounting_mutation_scope,
                        )

                        body = command(target)
                        await lock_accounting_mutation_scope(cur, body, user)
                        await _materialize_automatic_projection_tree(cur, body, row_id=target["row_id"])
                assert (await read("select is_user_modified from split_rows where row_id=%s", (target["row_id"],))) == [
                    {"is_user_modified": 0}]
            await import_rows([{**rows[0], "amount": "200", "flow_split_amount": "200"}, rows[1]], imported.revision)
            await rejects_without_writes(target)
            fingerprint = await repository.run_queued_compute_jobs(max_jobs=1)
            assert fingerprint.completed == 1 and fingerprint.items[0].job_type == "fingerprint_source_rows"
            await rejects_without_writes(target)
            # Another source record retains its own batch/OCC, even though the
            # same project's changed source is still waiting for its flow job.
            if interleaved:
                await edit(unchanged)
            completed = await repository.run_queued_compute_jobs(max_jobs=20)
            assert completed.failed == 0, [(item.job_type, item.detail) for item in completed.items if item.status == "failed"]
            fresh = (await read("select * from business_flow_projection_leaf_rows where row_id=%s", (target["row_id"],)))[0]
            assert fresh["split_amount"] == 200
            if dormant:
                fresh["revision"] = (await read("select revision from split_rows where row_id=%s", (target["row_id"],)))[0]["revision"]
            sources = await read("select * from source_transactions order by record_key")
            await edit(fresh)
            assert await read("select split_amount,is_user_modified,recognized_cost_code from split_rows where row_id=%s",
                              (target["row_id"],)) == [{"split_amount": 200, "is_user_modified": 1,
                                                       "recognized_cost_code": "01-01-0020"}]
            assert await read("select * from source_transactions order by record_key") == sources
            completed = await repository.run_queued_compute_jobs(max_jobs=10)
            assert completed.failed == 0 and completed.completed > 0
            def readers():
                from business_api.postgres_read_models import PostgresReadModelProvider
                from costflow.services.project_facts import (
                    project_facts_content_hash,
                    unpack_project_facts,
                )

                versions = []
                for _ in range(2):
                    provider = PostgresReadModelProvider(postgres_dsn)
                    try:
                        assert provider.source_projection_coverage()["complete"]
                        payload, digest, revision, _ = provider.project_runtime_snapshot(
                            project_id="project-1", view_key="project_facts", metadata_only=False)
                        assert project_facts_content_hash(payload) == digest
                        scope = unpack_project_facts(payload, expected_hash=digest,
                            expected_org_id="local", expected_project_id="project-1")
                        flow = next(row for row in scope["flows"] if row["row_id"] == target["row_id"])
                        assert flow["recognized_cost_code"] == "01-01-0020" and float(flow["split_amount"]) == 200
                        versions.append((digest, revision))
                    finally:
                        provider.close()
                assert versions[0] == versions[1]
            await asyncio.to_thread(readers)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_fingerprint_batches_keep_hash_scope_replay_and_cancel_rollback(postgres_dsn):
    from business_api.authority_jobs import _hash, fingerprint_source_rows
    from business_api.job_control import (
        ComputeJobCancelled,
        bind_job_runtime_control,
        reset_job_runtime_control,
    )

    class CountCursor:
        def __init__(self, cursor):
            self.cursor, self.writes, self.source_rows = cursor, [], []
            self.reading_source = False

        async def execute(self, sql, params=()):
            self.reading_source = "select source_key,record_key,flow_type" in sql
            if "insert into business_source_fingerprint_rows(" in sql:
                self.writes.append(len(params[2]) if isinstance(params[2], list) else 1)
            return await self.cursor.execute(sql, params)

        async def fetchall(self):
            rows = await self.cursor.fetchall()
            if self.reading_source:
                self.source_rows = rows
            return rows

        def __getattr__(self, key):
            return getattr(self.cursor, key)

    class Progress:
        def __init__(self, *, cancel_at=None):
            self.boundaries, self.cancel_at = [], cancel_at

        async def checkpoint(self, job, *, stage, current, total):
            self.boundaries.append((current, total))
            return self.cancel_at is not None and current >= self.cancel_at

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        async def stored():
            async with repository._pool.connection() as conn:
                return await (await conn.execute("select * from business_source_fingerprint_rows "
                                                  "order by org_id,source_key,record_key")).fetchall()
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into source_transactions(source_key,record_key,amount,raw_json) "
                                   "select 'batch-source','row-'||lpad(n::text,3,'0'),n::text,"
                                   "jsonb_build_object('description','金额','row',n) from generate_series(1,251) n")
                await conn.execute("insert into business_source_fingerprint_rows "
                                   "(org_id,source_key,record_key,row_fingerprint,output_revision) values "
                                   "('other-org','batch-source','row-001','foreign',8),"
                                   "('local','unrelated-source','keep','unrelated',9)")
            job = {"job_id": "batch-first", "source_key": "batch-source"}
            progress = Progress()
            token = bind_job_runtime_control(progress)
            try:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        counted = CountCursor(cur)
                        result = await fingerprint_source_rows(counted, job)
                        expected_hashes = {row["record_key"]: _hash(dict(row)) for row in counted.source_rows}
            finally:
                reset_job_runtime_control(token)
            assert result.row_count == 251 and result.output_revision == 1
            assert progress.boundaries == [(0, 1), (100, 251), (200, 251), (251, 251)]
            first = await stored()
            local = {row["record_key"]: row for row in first if row["org_id"] == "local"
                     and row["source_key"] == "batch-source"}
            assert {key: row["row_fingerprint"] for key, row in local.items()} == expected_hashes
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    replay_cursor = CountCursor(cur)
                    assert await fingerprint_source_rows(replay_cursor, job) == result
                    assert replay_cursor.writes == []
                await conn.execute("update source_transactions set amount='changed' "
                                   "where source_key='batch-source' and record_key='row-001'")
                await conn.execute("update source_transactions set is_deleted=1 "
                                   "where source_key='batch-source' and record_key='row-003'")
                async with conn.cursor() as cur:
                    scoped = await fingerprint_source_rows(cur, {"job_id": "batch-partial", "source_key": "batch-source",
                        "request_scope": {"source_records": [
                            {"source_key": "batch-source", "record_key": key} for key in ("row-001", "row-003")]}})
            assert scoped.row_count == 1 and scoped.output_revision == 2
            second = await stored()
            remaining = {(row["org_id"], row["source_key"], row["record_key"]): row for row in second}
            assert ("local", "batch-source", "row-003") not in remaining
            for row in first:
                key = (row["org_id"], row["source_key"], row["record_key"])
                if key not in {("local", "batch-source", "row-001"), ("local", "batch-source", "row-003")}:
                    assert remaining[key] == row
            cancelled = Progress(cancel_at=100)
            token = bind_job_runtime_control(cancelled)
            try:
                with pytest.raises(ComputeJobCancelled):
                    async with repository._pool.connection() as conn:
                        async with conn.cursor() as cur:
                            await fingerprint_source_rows(cur, {"job_id": "batch-cancel", "source_key": "batch-source"})
            finally:
                reset_job_runtime_control(token)
            assert cancelled.boundaries == [(0, 1), (100, 250)]
            assert await stored() == second
            async with repository._pool.connection() as conn:
                assert (await (await conn.execute("select count(*) as n from business_source_fingerprint_outputs "
                                                  "where job_id='batch-cancel'")).fetchone())["n"] == 0
            assert counted.writes == [100, 100, 51], "Fingerprint writes must follow the existing 100-row checkpoints"
        finally:
            await repository._pool.close()

    _run_async(scenario())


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


def test_source_import_batches_vendor_writes_and_reaches_two_independent_fact_readers(postgres_dsn, monkeypatch):
    import time

    from psycopg import AsyncCursor

    from business_api import vendor_supplier_jobs
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_facts import project_facts_content_hash, unpack_project_facts

    count = 251
    writes = {"vendor_resolution": [], "supplier_rollups": []}
    checkpoints = {key: [] for key in writes}
    execute, executemany = AsyncCursor.execute, AsyncCursor.executemany
    checkpoint = vendor_supplier_jobs.checkpoint_job

    def kind(sql):
        text = " ".join(str(sql).lower().split())
        if "insert into business_vendor_resolution_rows(" in text:
            return "vendor_resolution"
        if "insert into business_supplier_rollup_rows(" in text:
            return "supplier_rollups"
        return None

    async def counted_execute(self, sql, params=None, **kwargs):
        key = kind(sql)
        if key:
            writes[key].append(1)
        return await execute(self, sql, params, **kwargs)

    async def counted_many(self, sql, params, **kwargs):
        key = kind(sql)
        if key:
            writes[key].append(len(params))
        return await executemany(self, sql, params, **kwargs)

    async def counted_checkpoint(job, *, stage, current, total):
        if stage in checkpoints:
            checkpoints[stage].append((current, total))
        return await checkpoint(job, stage=stage, current=current, total=total)

    monkeypatch.setattr(AsyncCursor, "execute", counted_execute)
    monkeypatch.setattr(AsyncCursor, "executemany", counted_many)
    monkeypatch.setattr(vendor_supplier_jobs, "checkpoint_job", counted_checkpoint)
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' "
                                   "where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                                   "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                                   "('local','01-01-0010','Labor',3)")
                await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                   "values(1,'contracts','recalculate_contract_rollups',0)")
            rows = [{"record_key": f"speed_lark:request:medium-{index}", "request_no": f"20260908{index:04}",
                     "amount": "1", "flow_split_amount": "1", "payee": f"Supplier {index % 251}",
                     "status": "Approved", "flow_type": "Speed Lark", "desc_project": "16970 Cypress Way",
                     "desc_cost_code": "01-01-0010", "sw_project_addr": "16970 Cypress Way",
                     "sw_cost_code": "01-01-0010"} for index in range(count)]
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                                       client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows)
            started = time.perf_counter()
            imported = await repository.import_source(
                body, user=UserContext(user_id="source-terminal", role="super_admin"),
                impact=ImpactGraph().resolve("import", "source_rows"), operation_id=body.client_import_id,
                diagnostics_id="source-medium-terminal")
            assert imported.business_changed and imported.rows_imported == count
            expected = {"fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
                        "recalculate_supplier_rollups", "recalculate_project_rollups"}
            assert {job.job_type for job in imported.queued_jobs} == expected
            finished = await repository.run_queued_compute_jobs(max_jobs=5)
            assert finished.attempted == finished.completed == 5, finished.model_dump()
            assert {item.job_type for item in finished.items} == expected
            elapsed = time.perf_counter() - started

            def readback():
                versions = []
                for _ in range(2):
                    provider = PostgresReadModelProvider(postgres_dsn)
                    try:
                        assert provider.source_projection_coverage()["complete"]
                        summary = provider.financial_summary(project_ids=("project-1",), scope_key="project-1")
                        assert summary["metrics"]["dynamic_cost"] == count
                        payload, digest, revision, _ = provider.project_runtime_snapshot(
                            project_id="project-1", view_key="project_facts", metadata_only=False)
                        assert project_facts_content_hash(payload) == digest
                        scope = unpack_project_facts(payload, expected_hash=digest, expected_org_id="local",
                                                     expected_project_id="project-1")
                        assert len(scope["flows"]) == count
                        assert {row["record_key"] for row in scope["flows"]} == {row["record_key"] for row in rows}
                        versions.append((digest, revision))
                    finally:
                        provider.close()
                assert versions[0] == versions[1]
            await asyncio.to_thread(readback)
            for key, batches in writes.items():
                total = sum(batches)
                assert total >= count
                assert checkpoints[key] == [(0, 1)] + [(current, total) for current in
                                                      [*range(100, total, 100), total]]
                assert batches == [min(100, total - start) for start in range(0, total, 100)]
            print({"source_rows": count, "actual_job_types": 5, "independent_readers": 2,
                   "import_and_compute_seconds": round(elapsed, 3)})
        finally:
            await repository._pool.close()

    _run_async(scenario())
