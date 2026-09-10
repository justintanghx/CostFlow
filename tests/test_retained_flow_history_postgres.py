"""Own flow input history survives removal of its disposable projection."""

import uuid

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_deleted_split_projection_postgres import _deleted_tree
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("entry", ["automatic", "legacy", "batch"])
def test_supplier_remark_assignment_history_survives_whole_projection_removal(postgres_dsn, entry):
    async def scenario(repository, user, source, parent, leaves, mutate):
        from business_api.flow_leaf_projection import rebuild_flow_leaf_projection

        first = next(row for row in leaves if row["recognized_project_id"] == "P1")
        record_id = parent["record_id"]
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','verified','Verified recipient')")
                await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name) values('assigned','local','P1','Assigned contract')")
                if entry == "legacy":
                    from business_api.postgres_mutations import (
                        _materialize_automatic_projection_tree,
                    )

                    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=first["row_id"],
                        expected_revision=1, field_key="split_amount", client_mutation_id="fixture")
                    await _materialize_automatic_projection_tree(cur, body, row_id=first["row_id"])
                    await cur.execute("update split_rows set record_key=''")
        flow_scope = {"operation_scope": "flow", "affected_row_ids": sorted(row["row_id"] for row in leaves)}
        await _commit(repository, user, "vendor_resolution_override", str(record_id), payload={
            "field_key": "recognized_vendor_name", "new_value": "Verified recipient", "project_ids": ["P1", "P2"], **flow_scope})
        await _commit(repository, user, "cell_state", f"{record_id}:remark", payload={
            "record_id": record_id, "column": "remark", "new_value": "Checked by editor", "project_ids": ["P1", "P2"], **flow_scope})
        assignment = {"project_id": "P1", "field_key": "contract_ids", "new_value": ["assigned"]}
        if entry == "batch":
            body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[
                MutationDryRunRequest(operation="upsert", entity_type="contract_row_override", entity_id=first["row_id"],
                    expected_revision=0, client_mutation_id=uuid.uuid4().hex, payload=assignment),
                MutationDryRunRequest(operation="delete", entity_type="split_row", entity_id=parent["row_id"],
                    expected_revision=1, client_mutation_id=uuid.uuid4().hex)])
            await repository.commit_mutation_batch(body, user=user, operation_id="assignment-delete", diagnostics_id="test")
        else:
            assigned_result = await _commit(repository, user, "contract_row_override", first["row_id"], payload=assignment)
            assert assigned_result.queued_jobs and all(job.project_ids == ["P1"] for job in assigned_result.queued_jobs)
            await mutate(parent, "delete")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=2) == 0

        for cycle in range(2):
            history = await repository.edit_history(user=user)
            assert len(history["undo"]) == (3 if entry == "batch" else 4)
            undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            assert not undone["history"]["undo"]
            assert undone["queued_jobs"] and all(job["request_scope"].get("source_records") == [
                {"source_key": "speed_lark", "record_key": source["record_key"]}] for job in undone["queued_jobs"])
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select is_deleted from split_rows")
                    assert all(row["is_deleted"] == 0 for row in await cur.fetchall())
                    await cur.execute("select is_deleted from cell_state")
                    assert all(row["is_deleted"] == 1 for row in await cur.fetchall())
                    await cur.execute("select is_deleted from cloud_contract_row_overrides")
                    assert (await cur.fetchone())["is_deleted"] == 1
            if cycle == 0:
                with pytest.raises(MutationRejected) as forward:
                    await _commit(repository, user, "contract_row_override", first["row_id"], revision=2,
                                  payload={**assignment, "restoring_history": True})
                assert forward.value.status_code == 409
                assert await repository.edit_history(user=user) == undone["history"]
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select is_deleted from split_rows")
                    assert all(row["is_deleted"] == 1 for row in await cur.fetchall())
                    await cur.execute('select "column",value,is_deleted from cell_state')
                    cells = {row["column"]: row for row in await cur.fetchall()}
                    assert cells["remark"]["value"] == "Checked by editor"
                    assert cells["recognized_vendor_name"]["value"] == "Verified recipient"
                    assert all(row["is_deleted"] == 0 for row in cells.values())
                    await cur.execute("select contract_ids_json,is_deleted from cloud_contract_row_overrides")
                    assigned = await cur.fetchone()
                    assert assigned["contract_ids_json"] == '["assigned"]' and assigned["is_deleted"] == 0
        history = await repository.edit_history(user=user)
        restricted = user.model_copy(update={"role": "editor", "project_ids": ["P1"]})
        with pytest.raises(MutationRejected) as denied:
            await _move(repository, restricted, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        assert denied.value.status_code == 403
        assert await repository.edit_history(user=user) == history
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update source_transactions set revision=revision+1")
        with pytest.raises(MutationRejected) as changed:
            await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        assert changed.value.code == "edit_history_conflict"
        assert await repository.edit_history(user=user) == history
        await repository._pool.close()

    _run_async(_deleted_tree(postgres_dsn, "speed_lark", first_delete="history", scenario=scenario))
