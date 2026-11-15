"""Real bounded FLOW/vendor transactions keep per-record generation authority."""

import pytest
from psycopg import AsyncConnection
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.vendor_supplier_jobs import (
    VENDOR_RESOLUTION_COVERAGE_SQL,
    _require_record_flow_provenance,
    recalculate_supplier_rollups,
    validate_vendor_resolution_coverage,
)
from costflow.schema import record_id_for_key
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn


def _scope(*records):
    return {"scope_version": 2, "scope_kind": "records", "global_reason": None,
            "write_project_ids": [], "comparison_project_ids": [],
            "source_records": [{"source_key": "ramp", "record_key": record} for record in records]}


async def _queue(conn, job_id, job_type, records, operation="bounded-rebuild"):
    await _queue_job(conn, job_id, [], job_type=job_type, request_scope=_scope(*records))
    await conn.execute("update business_compute_jobs set operation_id=%s where job_id=%s", (operation, job_id))


async def _run(repository, job_id):
    result = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,))
    assert len(result.items) == 1 and result.items[0].status == "succeeded", result
    return result.items[0].output_revision


async def _seed(repository, *, split_one=False):
    async with repository._pool.connection() as conn:
        await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                           "values('local','bounded-project','Bounded Project')")
        await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                           "values('local','bounded-vendor','Bounded Supplier')")
        await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                           "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                           "('local','01-01-0010','Labor',3)")
        for record in ("one", "two", "three"):
            await conn.execute("insert into source_transactions(source_key,record_key,payee,amount,flow_type,status,"
                "desc_project,sw_project_addr,sw_cost_code,desc_cost_code,source_batch_id) "
                "values('ramp',%s,'Bounded Supplier','100','Ramp','Approved','Bounded Project','Bounded Project',"
                "'01-01-0010','01-01-0010','bounded-batch')", (record,))
        if split_one:
            # Real source amount entries produce a split group, not an unsplit
            # level-0 root that should contribute again after its children go.
            await conn.execute("update source_transactions set flow_split_amount='50 | 50',"
                "sw_cost_code='01-01-0010 | 01-01-0010' where record_key='one'")
        await _queue(conn, "bounded-flow-a", "rebuild_split_rows", ("one", "two"))
        await _queue(conn, "bounded-flow-b", "rebuild_split_rows", ("three",))
    first = await _run(repository, "bounded-flow-a")
    second = await _run(repository, "bounded-flow-b")
    return first, second


@pytest.mark.parametrize("overlap_operation", ["bounded-rebuild", "newer-manual-operation"])
def test_bounded_vendor_jobs_bind_disjoint_and_overlapping_flow(postgres_dsn, overlap_operation):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            first, second = await _seed(repository)
            async with repository._pool.connection() as conn:
                await _queue(conn, "bounded-overlap", "rebuild_split_rows", ("one",), overlap_operation)
            overlap = await _run(repository, "bounded-overlap")
            async with repository._pool.connection() as conn:
                before = await (await conn.execute("select row_id,output_revision,split_amount,source_batch_id "
                    "from business_flow_projection_leaf_rows where is_leaf order by row_id")).fetchall()
                assert len(before) == 3
                await _queue(conn, "bounded-vendor-a", "rebuild_vendor_resolution", ("one", "two"))
                await _queue(conn, "bounded-vendor-b", "rebuild_vendor_resolution", ("three",))
            await _run(repository, "bounded-vendor-a")
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select record_key,flow_output_revision from business_vendor_resolution_rows "
                                                "order by record_key")).fetchall()
                assert rows == [{"record_key": "one", "flow_output_revision": overlap},
                                {"record_key": "two", "flow_output_revision": first}]
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                assert coverage["extra_resolution_count"] == 0
                with pytest.raises(RuntimeError, match="missing=1"):
                    validate_vendor_resolution_coverage(coverage)
                # Even an existing intermediate vendor receipt cannot publish a
                # final supplier output while a required identity is missing.
                with pytest.raises(RuntimeError, match="missing=1"):
                    async with conn.transaction():
                        async with conn.cursor() as cur:
                            await recalculate_supplier_rollups(cur, {"job_id": "early-supplier",
                                "job_type": "recalculate_supplier_rollups", "operation_id": "bounded-rebuild",
                                "project_ids": ["bounded-project"]})
            await _run(repository, "bounded-vendor-b")
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select record_key,flow_output_revision from business_vendor_resolution_rows "
                                                "order by record_key")).fetchall()
                assert rows == [{"record_key": "one", "flow_output_revision": overlap},
                                {"record_key": "three", "flow_output_revision": second},
                                {"record_key": "two", "flow_output_revision": first}]
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                assert validate_vendor_resolution_coverage(coverage)["current_resolution_count"] == 3
                assert await (await conn.execute("select row_id,output_revision,split_amount,source_batch_id "
                    "from business_flow_projection_leaf_rows where is_leaf order by row_id")).fetchall() == before
                await _queue_job(conn, "bounded-supplier", ["bounded-project"], job_type="recalculate_supplier_rollups")
                await conn.execute("update business_compute_jobs set operation_id='bounded-rebuild' where job_id='bounded-supplier'")
            await _run(repository, "bounded-supplier")
            async with repository._pool.connection() as conn:
                total = await (await conn.execute("select sum(split_amount) as amount from business_supplier_rollup_rows "
                                                  "where project_id='bounded-project'")).fetchone()
                assert total["amount"] == 300
                outputs = await (await conn.execute("select row_count from business_vendor_resolution_outputs "
                                                    "order by output_revision")).fetchall()
                assert [row["row_count"] for row in outputs] == [2, 3]
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("corruption", ["missing_job", "missing_output", "unrelated_scope", "stale_batch",
                                       "stale_revision", "missing_leaf", "unrelated_newer_revision"])
def test_record_flow_provenance_rejects_invalid_persisted_inputs(postgres_dsn, corruption):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            first, second = await _seed(repository)
            async with repository._pool.connection() as conn:
                if corruption == "missing_job":
                    await conn.execute("update business_compute_jobs set status='failed' where job_id='bounded-flow-a'")
                elif corruption == "missing_output":
                    await conn.execute("delete from business_flow_projection_outputs where output_revision=%s", (first,))
                elif corruption == "unrelated_scope":
                    await conn.execute("update business_compute_jobs set request_scope=%s where job_id='bounded-flow-a'",
                                       (Jsonb(_scope("other")),))
                elif corruption == "stale_batch":
                    await conn.execute("update source_transactions set source_batch_id='new-batch' where record_key='one'")
                elif corruption == "stale_revision":
                    await conn.execute("update business_flow_projection_leaf_rows set output_revision=0 where record_key='one'")
                elif corruption == "missing_leaf":
                    await conn.execute("delete from business_flow_projection_leaf_rows where record_key='one'")
                else:
                    await conn.execute("update business_flow_projection_leaf_rows set output_revision=%s where record_key='one'",
                                       (second,))
                async with conn.cursor() as cur:
                    with pytest.raises(RuntimeError, match="vendor resolution requires"):
                        await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),))
                assert not await (await conn.execute("select 1 from business_vendor_resolution_outputs")).fetchall()
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_newer_scalar_leaf_requires_its_exact_committed_audit_binding(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            first, second = await _seed(repository)
            async with repository._pool.connection() as conn:
                leaf = await (await conn.execute("select org_id,source_key,record_key,row_id from business_flow_projection_leaf_rows "
                                                 "where record_key='one' and is_leaf")).fetchone()
                assert leaf
                revision = second + 1
                await conn.execute("insert into business_flow_projection_outputs(output_revision,source_key,source_batch_id,leaf_rows) "
                                   "values(%s,'ramp','bounded-batch',1)", (revision,))
                await conn.execute("update business_flow_projection_leaf_rows set output_revision=%s where row_id=%s",
                                   (revision, leaf["row_id"]))
                async with conn.cursor() as cur:
                    with pytest.raises(RuntimeError, match="current proven flow"):
                        await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),))
                delta = {"schema_version": "scalar_edit.v1", "flow_publication": {"output_revision": revision},
                         "projects": {"bounded-project": {"upserted_leaves": [{**leaf, "output_revision": revision}]}}}
                await conn.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,"
                    "operation,entity_type,entity_id,base_revision,revision,authoritative_result) "
                    "values('scalar','scalar','scalar','user','scalar','update','split_row',%s,1,2,%s)",
                    (leaf["row_id"], Jsonb({"committed_delta": delta})))
                async with conn.cursor() as cur:
                    assert await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),)) == first
                delta["projects"]["bounded-project"]["upserted_leaves"][0]["record_key"] = "other"
                await conn.execute("update business_mutations set authoritative_result=%s where audit_id='scalar'",
                                   (Jsonb({"committed_delta": delta}),))
                async with conn.cursor() as cur:
                    with pytest.raises(RuntimeError, match="current proven flow"):
                        await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),))
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_older_supplier_operation_binds_newer_manual_vendor_head_without_rewriting_peer(postgres_dsn, monkeypatch):
    import business_api.vendor_supplier_jobs as jobs

    original_lock = jobs._lock_current_vendor_resolution_revision
    observed_heads = []

    async def checked_lock(cur, *, minimum_revision):
        current = await original_lock(cur, minimum_revision=minimum_revision)
        # The existing publication counter is held, not just sampled before a
        # different writer can advance it between coverage and output commit.
        async with await AsyncConnection.connect(postgres_dsn) as contender:
            with pytest.raises(LockNotAvailable):
                async with contender.transaction():
                    await contender.execute("select revision from business_projection_revisions "
                                            "where projection_key='vendor_resolution' for update nowait")
        observed_heads.append((minimum_revision, current))
        return current

    monkeypatch.setattr(jobs, "_lock_current_vendor_resolution_revision", checked_lock)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)

        async def peer_rows():
            async with repository._pool.connection() as conn:
                return await (await conn.execute("select to_jsonb(row) as value,xmin::text as physical_version "
                    "from business_supplier_rollup_rows row where project_id='peer-project' order by group_key")).fetchall()

        async def supplier(job_id, project, operation):
            async with repository._pool.connection() as conn:
                await _queue_job(conn, job_id, [project], job_type="recalculate_supplier_rollups")
                await conn.execute("update business_compute_jobs set operation_id=%s where job_id=%s", (operation, job_id))
            await _run(repository, job_id)

        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values('local','peer-project','Peer Project')")
                await conn.execute("update source_transactions set desc_project='Peer Project',sw_project_addr='Peer Project',"
                                   "revision=revision+1 where record_key='three'")
                await _queue(conn, "peer-project-flow", "rebuild_split_rows", ("three",))
            await _run(repository, "peer-project-flow")
            async with repository._pool.connection() as conn:
                await _queue(conn, "original-vendor-a", "rebuild_vendor_resolution", ("one", "two"))
                await _queue(conn, "original-vendor-b", "rebuild_vendor_resolution", ("three",))
            await _run(repository, "original-vendor-a")
            original_vendor_revision = await _run(repository, "original-vendor-b")
            await supplier("original-supplier-first", "bounded-project", "bounded-rebuild")
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                   "values('local','manual-vendor','Manual Supplier')")
                for field, value in (("recognized_vendor_id", "manual-vendor"), ("recognized_vendor_name", "Manual Supplier")):
                    await conn.execute("insert into cell_state(record_id,\"column\",value,is_user_modified,updated_at) "
                                       "values(%s,%s,%s,1,0)", (record_id_for_key("three"), field, value))
                await _queue(conn, "manual-flow", "rebuild_split_rows", ("three",), "manual-operation")
                await _queue(conn, "manual-vendor", "rebuild_vendor_resolution", ("three",), "manual-operation")
            await _run(repository, "manual-flow")
            manual_vendor_revision = await _run(repository, "manual-vendor")
            assert manual_vendor_revision > original_vendor_revision
            await supplier("manual-peer-supplier", "peer-project", "manual-operation")
            before_peer = await peer_rows()
            assert len(before_peer) == 1 and before_peer[0]["value"]["vendor_id"] == "manual-vendor"
            assert before_peer[0]["value"]["split_amount"] == 100
            async with repository._pool.connection() as conn:
                before_vendor = await (await conn.execute("select to_jsonb(row) as value,xmin::text as physical_version "
                    "from business_vendor_resolution_rows row where record_key='three'")).fetchone()
            await supplier("original-supplier-last", "bounded-project", "bounded-rebuild")
            assert await peer_rows() == before_peer
            assert observed_heads[-1] == (original_vendor_revision, manual_vendor_revision)
            async with repository._pool.connection() as conn:
                after_vendor = await (await conn.execute("select to_jsonb(row) as value,xmin::text as physical_version "
                    "from business_vendor_resolution_rows row where record_key='three'")).fetchone()
                assert after_vendor == before_vendor
                assert after_vendor["value"]["is_user_override"] is True
                assert after_vendor["value"]["recognized_vendor_name"] == "Manual Supplier"
                output = await (await conn.execute("select vendor_resolution_revision from business_supplier_rollup_outputs "
                                                  "where job_id='original-supplier-last'")).fetchone()
                assert output["vendor_resolution_revision"] == manual_vendor_revision
                coverage = await (await conn.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))).fetchone()
                assert validate_vendor_resolution_coverage(coverage)["current_resolution_count"] == 3
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("tree_shape", ["deleted_root", "deleted_children"])
def test_deleted_source_requires_normal_fingerprint_then_new_flow_empty_receipt(postgres_dsn, tree_shape):
    """An empty derived fixture must recover through jobs, never inferred absence."""
    from business_api.file_imports import _queue_jobs
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from business_api.postgres_mutations import (
        _materialize_automatic_projection_tree,
        apply_split_row_mutation,
    )

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository, split_one=tree_shape == "deleted_children")
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select row_id,record_id,parent_row_id,level,is_leaf,split_amount,output_revision "
                                  "from business_flow_projection_leaf_rows where record_key='one' order by sort_order,row_id")
                tree = await cur.fetchall()
                parent = next(row for row in tree if row["parent_row_id"] is None)
                leaves = [row for row in tree if row["is_leaf"]]
                assert sum(row["split_amount"] for row in leaves) == 100
                if tree_shape == "deleted_children":
                    assert len(tree) == 3 and len(leaves) == 2
                    assert parent["level"] in (1, 2) and not parent["is_leaf"]
                    assert {row["parent_row_id"] for row in leaves} == {parent["row_id"]}
                    assert all(row["split_amount"] == 50 for row in leaves)
                else:
                    assert tree == leaves == [parent] and parent["level"] == 0
                leaf = leaves[0]
                await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(
                    operation="delete", entity_type="split_row", entity_id=leaf["row_id"],
                    expected_revision=leaf["output_revision"], client_mutation_id="deleted-source-fixture"),
                    row_id=leaf["row_id"])
                user = UserContext(user_id="deleted-source-fixture", role="super_admin")
                deleting = [row["row_id"] for row in leaves]
                for row_id in deleting:
                    await cur.execute("select revision from split_rows where row_id=%s", (row_id,))
                    revision = (await cur.fetchone())["revision"]
                    await apply_split_row_mutation(cur, MutationDryRunRequest(
                        operation="delete", entity_type="split_row", entity_id=row_id,
                        expected_revision=revision, client_mutation_id=f"delete-{row_id}"), user)
                await cur.execute("select to_jsonb(source) as value from source_transactions source where record_key='one'")
                before_source = await cur.fetchone()
                await cur.execute("select to_jsonb(input) as value from split_rows input where record_key='one' order by row_id")
                before_manual = await cur.fetchall()
                active = [row["value"] for row in before_manual if not row["value"]["is_deleted"]]
                deleted = [row["value"] for row in before_manual if row["value"]["is_deleted"]]
                if tree_shape == "deleted_children":
                    assert len(active) == 1 and active[0]["row_id"] == parent["row_id"]
                    assert active[0]["level"] in (1, 2)
                    assert len(deleted) == 2 and {row["parent_row_id"] for row in deleted} == {parent["row_id"]}
                    assert {row["row_id"] for row in deleted} == set(deleting)
                else:
                    assert active == [] and len(deleted) == 1 and deleted[0]["row_id"] == leaf["row_id"]
                await _queue(conn, "deleted-without-fingerprint", "rebuild_split_rows", ("one",))
            await _run(repository, "deleted-without-fingerprint")
            async with repository._pool.connection() as conn:
                old_receipt = await (await conn.execute("select output_revision,output_detail from business_compute_jobs "
                    "where job_id='deleted-without-fingerprint'")).fetchone()
                assert old_receipt["output_detail"]["empty_source_records"] == []
                assert not await (await conn.execute("select 1 from business_flow_projection_leaf_rows "
                                                     "where record_key='one' and is_leaf")).fetchall()
                async with conn.cursor() as cur:
                    with pytest.raises(RuntimeError, match="current complete persisted flow coverage"):
                        await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),))
                async with conn.cursor() as cur:
                    impact = ImpactGraph().resolve("import", "source_rows").model_copy(
                        update={"compute_jobs": ["fingerprint_source_rows"]})
                    jobs = await _queue_jobs(cur, impact, audit_id="deleted-without-fingerprint",
                        operation_id="bounded-rebuild", diagnostics_id="deleted-source-recovery",
                        source_detail="fingerprint prerequisite regression", rows_imported=0, rows_skipped=0,
                        request_scope=_scope("one"), source_key="ramp")
                    assert len(jobs) == 1
                    fingerprint_job_id = jobs[0].job_id
            await _run(repository, fingerprint_job_id)
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                # A fingerprint does not retroactively certify the old zero output.
                with pytest.raises(RuntimeError, match="current complete persisted flow coverage"):
                    await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),))
                await _queue(conn, "deleted-flow-recovery", "rebuild_split_rows", ("one",))
            new_revision = await _run(repository, "deleted-flow-recovery")
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select output_detail from business_compute_jobs where job_id='deleted-flow-recovery'")
                proofs = (await cur.fetchone())["output_detail"]["empty_source_records"]
                assert len(proofs) == 1 and proofs[0]["record_key"] == "one"
                assert proofs[0]["source_batch_id"] == before_source["value"]["source_batch_id"]
                assert proofs[0]["source_revision"] == before_source["value"]["revision"]
                assert proofs[0]["source_hash"] and proofs[0]["input_hash"]
                assert await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"}, (("ramp", "one"),)) == new_revision
                await _queue(conn, "deleted-vendor-recovery", "rebuild_vendor_resolution", ("one",))
            await _run(repository, "deleted-vendor-recovery")
            async with repository._pool.connection() as conn:
                assert await (await conn.execute("select output_revision,output_detail from business_compute_jobs "
                    "where job_id='deleted-without-fingerprint'")).fetchone() == old_receipt
                assert await (await conn.execute("select to_jsonb(source) as value from source_transactions source "
                    "where record_key='one'")).fetchone() == before_source
                assert await (await conn.execute("select to_jsonb(input) as value from split_rows input "
                    "where record_key='one' order by row_id")).fetchall() == before_manual
                assert not await (await conn.execute("select 1 from business_vendor_resolution_rows where record_key='one'")).fetchall()
                assert not await (await conn.execute("select 1 from business_flow_projection_leaf_rows "
                                                     "where record_key='one' and is_leaf")).fetchall()
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_deleting_unsplit_root_children_restores_root_and_current_vendor_provenance(postgres_dsn):
    """A retained level-0 root is a live leaf, not an empty-source receipt."""
    from business_api.models import MutationDryRunRequest, UserContext
    from business_api.postgres_mutations import (
        _materialize_automatic_projection_tree,
        apply_split_row_mutation,
    )

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="unsplit-root-fixture", role="super_admin")
        child_ids = ["deleted-child-1", "deleted-child-2"]
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select row_id,record_id,parent_row_id,level,split_amount,output_revision "
                                  "from business_flow_projection_leaf_rows where record_key='one' and is_leaf")
                root = await cur.fetchone()
                assert root["level"] == 0 and root["parent_row_id"] is None and root["split_amount"] == 100
                await _materialize_automatic_projection_tree(cur, MutationDryRunRequest(
                    operation="delete", entity_type="split_row", entity_id=root["row_id"],
                    expected_revision=root["output_revision"], client_mutation_id="unsplit-root-fixture"),
                    row_id=root["row_id"])
                for index, child_id in enumerate(child_ids, 1):
                    await cur.execute("select revision from split_rows where row_id=%s", (root["row_id"],))
                    parent_revision = (await cur.fetchone())["revision"]
                    await apply_split_row_mutation(cur, MutationDryRunRequest(
                        operation="insert", entity_type="split_row", entity_id=child_id,
                        expected_revision=0, client_mutation_id=f"create-child-{index}",
                        payload={"record_id": root["record_id"], "parent_row_id": root["row_id"],
                                 "parent_expected_revision": parent_revision, "level": 1,
                                 "sort_order": index, "split_amount": 50, "is_user_modified": 1,
                                 "project_name": "Bounded Project", "recognized_project_id": "bounded-project",
                                 "recognized_project_name": "Bounded Project", "recognized_project_state": "user",
                                 "recognized_cost_code": "01-01-0010", "recognized_cost_code_state": "user"}), user)
                await _queue(conn, "unsplit-children-flow", "rebuild_split_rows", ("one",))
            await _run(repository, "unsplit-children-flow")
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("select row_id,split_amount from business_flow_projection_leaf_rows "
                                  "where record_key='one' and is_leaf order by row_id")
                assert await cur.fetchall() == [{"row_id": child_id, "split_amount": 50} for child_id in child_ids]
                for child_id in child_ids:
                    await cur.execute("select revision from split_rows where row_id=%s", (child_id,))
                    revision = (await cur.fetchone())["revision"]
                    await apply_split_row_mutation(cur, MutationDryRunRequest(
                        operation="delete", entity_type="split_row", entity_id=child_id,
                        expected_revision=revision, client_mutation_id=f"delete-{child_id}"), user)
                await cur.execute("select to_jsonb(source) as value from source_transactions source where record_key='one'")
                before_source = await cur.fetchone()
                await cur.execute("select to_jsonb(input) as value from split_rows input where record_key='one' order by row_id")
                before_manual = await cur.fetchall()
                active = [row["value"] for row in before_manual if not row["value"]["is_deleted"]]
                deleted = [row["value"] for row in before_manual if row["value"]["is_deleted"]]
                assert len(active) == 1 and active[0]["row_id"] == root["row_id"] and active[0]["level"] == 0
                assert len(deleted) == 2 and {row["row_id"] for row in deleted} == set(child_ids)
                assert {row["parent_row_id"] for row in deleted} == {root["row_id"]}
            for generation in (1, 2):
                flow_job = f"unsplit-root-flow-{generation}"
                vendor_job = f"unsplit-root-vendor-{generation}"
                async with repository._pool.connection() as conn:
                    await _queue(conn, flow_job, "rebuild_split_rows", ("one",))
                revision = await _run(repository, flow_job)
                async with repository._pool.connection() as conn, conn.cursor() as cur:
                    await cur.execute("select row_id,parent_row_id,level,is_leaf,split_amount,output_revision "
                                      "from business_flow_projection_leaf_rows where record_key='one'")
                    assert await cur.fetchall() == [{"row_id": root["row_id"], "parent_row_id": None,
                        "level": 0, "is_leaf": True, "split_amount": 100, "output_revision": revision}]
                    await cur.execute("select output_detail from business_compute_jobs where job_id=%s", (flow_job,))
                    assert (await cur.fetchone())["output_detail"]["empty_source_records"] == []
                    assert await _require_record_flow_provenance(cur, {"operation_id": "bounded-rebuild"},
                                                                (("ramp", "one"),)) == revision
                    await _queue(conn, vendor_job, "rebuild_vendor_resolution", ("one",))
                vendor_revision = await _run(repository, vendor_job)
                async with repository._pool.connection() as conn:
                    vendor = await (await conn.execute("select flow_output_revision,output_revision,recognized_vendor_id "
                        "from business_vendor_resolution_rows where record_key='one'")).fetchall()
                    assert vendor == [{"flow_output_revision": revision, "output_revision": vendor_revision,
                                       "recognized_vendor_id": "bounded-vendor"}]
                    assert await (await conn.execute("select to_jsonb(source) as value from source_transactions source "
                        "where record_key='one'")).fetchone() == before_source
                    assert await (await conn.execute("select to_jsonb(input) as value from split_rows input "
                        "where record_key='one' order by row_id")).fetchall() == before_manual
        finally:
            await repository._pool.close()

    _run_async(scenario())
