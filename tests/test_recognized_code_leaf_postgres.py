"""Repeated source-leaf code edits publish one replacement Cost Code detail."""

import asyncio
import json
import uuid

import pytest

from business_api.authority_jobs import recalculate_contract_rollups
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, SourceImportRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from costflow.services.project_fact_views import build_project_view_native
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark", "ramp"])
@pytest.mark.parametrize("migrated_automatic", [False, True])
def test_recognized_code_edit_replaces_one_published_detail(postgres_dsn, source_key, migrated_automatic):
    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="code-move", role="super_admin")
        impact = ImpactGraph()
        async def read(sql, params=()):
            async with repo._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','project-1','yes')")
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way' where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                    "('local','01-00-0000','General',1),('local','01-74-0000','Cleaning',2),"
                    "('local','01-74-0019','Waste Management',3)")
                # Establish an actual empty baseline with its revision counter;
                # a hand-inserted output alone collides with the next real job.
                async with conn.cursor() as cur:
                    baseline = await recalculate_contract_rollups(cur, {"job_id": "code-move-contracts"})
                    assert baseline.output_revision == 1 and baseline.row_count == 0
            sources = [{"record_key": f"{source_key}:request:code-move-{index}",
                "request_no": f"20260910{index:04}", "amount": "32.78", "flow_split_amount": "32.78",
                "payee": "Home Depot", "status": "Approved", "flow_type": {
                    "speed_lark": "Speed Lark", "payment_lark": "Payment - Project Expense (Hard Cost)", "ramp": "Ramp"}[source_key],
                "desc_project": "16970 Cypress Way", "desc_cost_code": "01-74-0000",
                "desc_reason": "Garbage Bag", "sw_project_addr": "16970 Cypress Way", "sw_cost_code": "01-74-0000"}
                for index in range(1, 4)]
            if source_key == "ramp":
                # Recreate an already-imported legacy Ramp source; the bug is
                # the subsequent edit, not the form-specific import adapter.
                from business_api.authority_jobs import fingerprint_source_rows
                from business_api.flow_projection_jobs import rebuild_flow_projection
                from business_api.project_analysis_outputs import rebuild_project_analysis
                from business_api.vendor_supplier_jobs import rebuild_vendor_resolution

                async with repo._pool.connection() as conn:
                    for source in sources:
                        fields = list(source)
                        await conn.execute("insert into source_transactions(" + ",".join(fields) + ",source_key,source_batch_id) values("
                            + ",".join(["%s"] * (len(fields) + 2)) + ")", [*source.values(), source_key, "code-move-ramp"])
                    async with conn.cursor() as cur:
                        await fingerprint_source_rows(cur, {"job_id": "code-move-fingerprint", "source_key": source_key})
                        await rebuild_flow_projection(cur, {"job_id": "code-move-before"})
                        await rebuild_vendor_resolution(cur, {"job_id": "code-move-vendors", "source_key": source_key})
                        await rebuild_project_analysis(cur, {"job_id": "code-move-analysis", "project_ids": ["project-1"]})
            else:
                body = SourceImportRequest(source_kind="source_rows", source_key=source_key, base_revision=0,
                    client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=sources)
                await repo.import_source(body, user=user, impact=impact.resolve("import", "source_rows"),
                    operation_id=body.client_import_id, diagnostics_id="code-move-import")
            result = await repo.run_queued_compute_jobs(max_jobs=20)
            assert not result.failed, result.model_dump()
            originals = await read("select * from source_transactions order by record_key")
            before = await read("select * from business_flow_projection_leaf_rows where is_leaf order by record_key")
            assert len(before) == 3
            target = before[0]
            if migrated_automatic:
                # The production row retained its old numeric row_id when the
                # source record_id/key migrated. It was not manually edited and
                # no longer belonged to the current automatic projection.
                async with repo._pool.connection() as conn:
                    await conn.execute("""insert into split_rows(
                        org_id,row_id,record_id,record_key,parent_row_id,level,sort_order,
                        project_name,cost_code,split_amount,split_basis,warning_flags,is_user_modified,
                        recognized_project_id,recognized_project_state,recognized_project_name,
                        recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,revision)
                        select org_id,'7334749266667006843-L1',record_id,record_key,null,level,sort_order,
                        project_name,cost_code,split_amount,split_basis,warning_flags::text,0,
                        recognized_project_id,recognized_project_state,recognized_project_name,
                        recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,2
                        from business_flow_projection_leaf_rows where row_id=%s""", (target["row_id"],))
                legacy_before = (await read("select * from split_rows where row_id='7334749266667006843-L1'"))[0]
                rejected = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=target["row_id"],
                    field_key="include_in_dynamic", revision_scope="row", expected_revision=target["output_revision"],
                    client_mutation_id=uuid.uuid4().hex, payload={"row_id": target["row_id"], "project_id": "project-1",
                        "field_key": "include_in_dynamic", "new_value": "invalid-choice"})
                with pytest.raises(MutationRejected, match="boolean choice"):
                    await repo.commit_mutation(rejected, user=user, impact=impact.resolve("update", "split_row"),
                        operation_id=rejected.client_mutation_id, diagnostics_id="code-move-rollback")
                assert await read("select * from split_rows where row_id='7334749266667006843-L1'") == [legacy_before]
                assert not await read("select * from split_rows where row_id=%s", (target["row_id"],))
            def native_details():
                provider = PostgresReadModelProvider(postgres_dsn)
                try:
                    facts, digest, _, _ = provider.project_runtime_snapshot(
                        project_id="project-1", view_key="project_facts", metadata_only=False)
                    native = build_project_view_native(facts, "cost_code", expected_hash=digest,
                        expected_org_id="local", expected_project_id="project-1")
                    return [row["values"] for row in native["rows"] if row["values"]["row_kind"] == "detail"]
                finally:
                    provider.close()
            first = await asyncio.to_thread(native_details)
            assert len(first) == 3
            for code in ("01-74-0019", "01-74-0000", "01-74-0019"):
                revisions = await read("select revision from split_rows where row_id=%s", (target["row_id"],))
                revision = revisions[0]["revision"] if revisions else target["output_revision"]
                command = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=target["row_id"],
                    field_key="recognized_cost_code", revision_scope="row", expected_revision=revision,
                    client_mutation_id=uuid.uuid4().hex, payload={"row_id": target["row_id"], "project_id": "project-1",
                        "field_key": "recognized_cost_code", "new_value": code})
                await repo.commit_mutation(command, user=user, impact=impact.resolve("update", "split_row"),
                    operation_id=command.client_mutation_id, diagnostics_id="code-move-edit")
                result = await repo.run_queued_compute_jobs(max_jobs=20)
                assert not result.failed, result.model_dump()
                after = await read("select * from business_flow_projection_leaf_rows where is_leaf order by record_key")
                assert [row["row_id"] for row in after] == [row["row_id"] for row in before]
                rendered = await asyncio.to_thread(native_details)
                assert len(rendered) == 3
                moved = [row for row in rendered if row["row_id"] == target["row_id"]]
                assert len(moved) == 1
                assert moved[0]["recognized_cost_code_key"] == code
                assert moved[0]["flow_cost_code"] == "01-74-0000"
                assert sum(float(row["split_amount"]) for row in rendered) == pytest.approx(98.34)
                assert await read("select * from source_transactions order by record_key") == originals
                if migrated_automatic:
                    retired = (await read("select * from split_rows where row_id='7334749266667006843-L1'"))[0]
                    assert retired["is_deleted"] == 1 and retired["revision"] == legacy_before["revision"] + 1
                    assert json.loads(retired["raw_json"])["superseded_by_projection"]["row_id"] == target["row_id"]
                    changed = {key for key in retired if retired[key] != legacy_before[key]}
                    assert changed == {"is_deleted", "deleted_at", "updated_at", "revision", "raw_json"}
            from tests.test_edit_history_postgres import _move

            history = await repo.edit_history(user=user)
            assert len(history["undo"]) == 3
            for direction in ("undo", "redo"):
                moved = await _move(repo, user, direction=direction, target=history[direction][-1]["action_id"],
                                    revision=history["revision"])
                history = moved["history"]
                result = await repo.run_queued_compute_jobs(max_jobs=20)
                assert not result.failed, result.model_dump()
                rendered = await asyncio.to_thread(native_details)
                assert len(rendered) == 3
                assert {row["row_id"] for row in rendered} == {row["row_id"] for row in before}
                assert sum(float(row["split_amount"]) for row in rendered) == pytest.approx(98.34)
                if migrated_automatic:
                    assert (await read("select is_deleted from split_rows where row_id='7334749266667006843-L1'"))[0]["is_deleted"] == 1
            if migrated_automatic:
                # Later valid topology changes must not undo the proof recorded
                # during materialization and make the old alias active again.
                current = (await read("select * from split_rows where row_id=%s", (target["row_id"],)))[0]
                with pytest.raises(ValueError, match="split amount provenance is server-owned"):
                    MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=target["row_id"],
                        revision_scope="row", expected_revision=current["revision"], client_mutation_id=uuid.uuid4().hex,
                        payload={**current, "sort_order": 17, "project_id": "project-1"})
                reorder = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=target["row_id"],
                    revision_scope="row", expected_revision=current["revision"], client_mutation_id=uuid.uuid4().hex,
                    payload={**{key: current[key] for key in (
                        "record_id", "parent_row_id", "level", "project_name", "cost_code",
                        "split_amount", "split_basis", "warning_flags", "recognized_project_state",
                        "recognized_project_name", "recognized_cost_code", "recognized_cost_code_state",
                        "recognized_cost_code_desc")}, "sort_order": 17, "project_id": "project-1"})
                await repo.commit_mutation(reorder, user=user, impact=impact.resolve("update", "split_row"),
                    operation_id=reorder.client_mutation_id, diagnostics_id="code-move-reorder")
                result = await repo.run_queued_compute_jobs(max_jobs=20)
                assert not result.failed, result.model_dump()
                rendered = await asyncio.to_thread(native_details)
                assert {row["row_id"] for row in rendered} == {row["row_id"] for row in before}
            if source_key == "ramp":
                from business_api.postgres_repository import _load_ramp_repository_rows

                async with repo._pool.connection() as conn, conn.cursor() as cur:
                    preview_rows = await _load_ramp_repository_rows(cur)
                preview_target = next(row for row in preview_rows if row["record_key"] == target["record_key"])
                assert len(preview_target["manual_leaves"]) == 1
                assert preview_target["manual_leaves"][0]["row_id"] == target["row_id"]
            for operation, expected_count in (("delete", 2), ("restore", 3)):
                revision = (await read("select revision from split_rows where row_id=%s", (target["row_id"],)))[0]["revision"]
                command = MutationDryRunRequest(operation=operation, entity_type="split_row", entity_id=target["row_id"],
                    revision_scope="row", expected_revision=revision, client_mutation_id=uuid.uuid4().hex,
                    payload={"row_id": target["row_id"], "project_id": "project-1"})
                await repo.commit_mutation(command, user=user, impact=impact.resolve(operation, "split_row"),
                    operation_id=command.client_mutation_id, diagnostics_id="code-move-delete-restore")
                result = await repo.run_queued_compute_jobs(max_jobs=20)
                assert not result.failed, result.model_dump()
                rendered = await asyncio.to_thread(native_details)
                assert len(rendered) == expected_count
                assert len([row for row in rendered if row["row_id"] == target["row_id"]]) == expected_count - 2
                assert "7334749266667006843-L1" not in {row["row_id"] for row in rendered}
                assert await read("select * from source_transactions order by record_key") == originals
            current = (await read("select * from split_rows where row_id=%s", (target["row_id"],)))[0]
            child_id = "manual-" + uuid.uuid4().hex
            insertion = MutationDryRunRequest(operation="insert", entity_type="split_row", entity_id=child_id,
                revision_scope="row", expected_revision=0, client_mutation_id=uuid.uuid4().hex,
                payload={"record_id": target["record_id"], "parent_row_id": target["row_id"],
                    "parent_expected_revision": current["revision"], "level": current["level"] + 1,
                    "sort_order": 19, "split_amount": 11.11, "is_user_modified": 1,
                    "project_name": current["project_name"],
                    "recognized_project_state": current["recognized_project_state"],
                    "recognized_project_id": "project-1", "recognized_project_name": "16970 Cypress Way",
                    "recognized_cost_code": "01-74-0019", "recognized_cost_code_state": "user"})
            await repo.commit_mutation(insertion, user=user, impact=impact.resolve("insert", "split_row"),
                operation_id=insertion.client_mutation_id, diagnostics_id="code-move-insert-child")
            result = await repo.run_queued_compute_jobs(max_jobs=20)
            assert not result.failed, result.model_dump()
            rendered = await asyncio.to_thread(native_details)
            assert {row["row_id"] for row in rendered} == ({row["row_id"] for row in before} - {target["row_id"]}) | {child_id}
            assert sum(float(row["split_amount"]) for row in rendered) == pytest.approx(76.67)
            assert await read("select * from source_transactions order by record_key") == originals
        finally:
            await repo._pool.close()
    _run_async(scenario())
