"""Parent-bound split creation retains the automatic flow's authoritative inputs."""

import uuid

import pytest

from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
from business_api.models import MutationBatchRequest, MutationDryRunRequest
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_deleted_split_projection_postgres import _deleted_tree
from tests.test_edit_history_postgres import _move, _split_history
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


def test_first_child_creation_validates_parent_and_preserves_source_tree(postgres_dsn, monkeypatch):
    async def scenario(repository, user, source, parent, leaves, mutate):
        payload = {"record_id": parent["record_id"], "parent_row_id": parent["row_id"],
                   "parent_expected_revision": 1, "level": parent["level"] + 1, "sort_order": 10,
                   "split_amount": 5, "recognized_project_id": "P1", "recognized_project_name": "Project One"}

        async def insert(values, actor=user):
            row_id = f"manual-{uuid.uuid4().hex}"
            return row_id, await _commit(repository, actor, "split_row", row_id, operation="insert", payload=values)

        for values in ({**payload, "parent_expected_revision": 0},
                       {key: value for key, value in payload.items() if key != "parent_expected_revision"},
                       {**payload, "parent_row_id": leaves[0]["row_id"], "level": 4}):
            with pytest.raises(MutationRejected):
                await insert(values)
        restricted = user.model_copy(update={"role": "editor", "project_ids": ["P2"]})
        with pytest.raises(MutationRejected) as denied:
            await insert({**payload, "recognized_project_id": "P2"}, restricted)
        assert denied.value.status_code == 403
        # Published automatic identities cannot be reused, even with a forged
        # record ID that would hide the collision from a record-scoped lookup.
        for record_id in (parent["record_id"], parent["record_id"] + 1):
            with pytest.raises(MutationRejected) as collision:
                await _commit(repository, user, "split_row", parent["row_id"], operation="insert", payload={
                    **payload, "record_id": record_id, "parent_row_id": "", "level": 0})
            assert collision.value.code == "entity_exists"
        from business_api import split_creation

        with monkeypatch.context() as patch:
            patch.setattr(split_creation, "MAX_SPLIT_SUBTREE_ROWS", 3)
            with pytest.raises(MutationRejected) as capacity:
                await insert(payload)
            assert capacity.value.code == "split_structure_capacity"
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from split_rows")
                assert (await cur.fetchone())["count"] == 0
                await cur.execute("select count(*) as count from business_mutations")
                assert (await cur.fetchone())["count"] == 0
        row_id, result = await insert(payload)
        assert result.queued_jobs and all(job.request_scope["source_records"] == [
            {"source_key": "speed_lark", "record_key": source["record_key"]}] for job in result.queued_jobs)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select row_id,record_key,split_amount,is_user_modified from split_rows")
                stored = {row["row_id"]: row for row in await cur.fetchall()}
                assert len(stored) == 4 and stored[row_id]["record_key"] == source["record_key"]
                assert all(stored[row["row_id"]]["split_amount"] == row["split_amount"]
                           and not stored[row["row_id"]]["is_user_modified"] for row in [parent, *leaves])
                assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=2) == 4
                await cur.execute("select parent_row_id,is_leaf,split_amount from business_flow_projection_leaf_rows where row_id=%s", (row_id,))
                added = await cur.fetchone()
                assert added["parent_row_id"] == parent["row_id"] and added["is_leaf"] and added["split_amount"] == 5
        await mutate(parent, "delete")
        with pytest.raises(MutationRejected) as deleted:
            await insert({**payload, "parent_expected_revision": 2})
        assert deleted.value.code == "split_parent_changed"
        await repository._pool.close()

    _run_async(_deleted_tree(postgres_dsn, "speed_lark", first_delete="creation", scenario=scenario))


def test_net_zero_creation_deletion_preserves_prior_redo(postgres_dsn):
    async def scenario(repository, user, edit, state):
        await edit("split_amount", "150", 1)
        history = await repository.edit_history(user=user)
        undone = await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        row_id = f"manual-{uuid.uuid4().hex}"
        batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
            operation=operation, entity_type="split_row", entity_id=row_id, expected_revision=0,
            client_mutation_id=uuid.uuid4().hex, payload={
                "record_id": 901, "level": 0, "sort_order": 10, "split_amount": 5,
                "recognized_project_id": "project-1", "recognized_project_name": "History project"} if operation == "insert" else {})
            for operation in ("insert", "delete")])
        result = await repository.commit_mutation_batch(batch, user=user, operation_id="create-delete", diagnostics_id="test")
        assert result["history"] == undone["history"]
        await _move(repository, user, direction="redo", target=undone["history"]["redo"][0]["action_id"], revision=undone["history"]["revision"])
        assert (await state())[0]["split_amount"] == 150
        await repository._pool.close()

    _run_async(_split_history(postgres_dsn, scenario=scenario))


def test_assignment_creation_amount_and_parent_delete_form_continuous_history(postgres_dsn):
    async def scenario(repository, user, source, parent, leaves, mutate):
        first = next(row for row in leaves if row["recognized_project_id"] == "P1")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name) values('assigned','local','P1','Assigned contract')")
        await _commit(repository, user, "contract_row_override", first["row_id"], payload={
            "project_id": "P1", "field_key": "contract_ids", "new_value": ["assigned"]})
        row_id = f"manual-{uuid.uuid4().hex}"
        await _commit(repository, user, "split_row", row_id, operation="insert", payload={
            "record_id": parent["record_id"], "parent_row_id": parent["row_id"], "parent_expected_revision": 1,
            "level": parent["level"] + 1, "sort_order": 10, "split_amount": 5,
            "recognized_project_id": "P1", "recognized_project_name": "Project One"})
        await _commit(repository, user, "split_row", row_id, operation="update", revision=1,
                      payload={"field_key": "split_amount", "new_value": 7})
        await mutate(parent, "delete")

        for _ in range(2):
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=2) == 0
            history = await repository.edit_history(user=user)
            assert len(history["undo"]) == 4
            assert "新增拆分行 1 项" in history["undo"][2]["description"]["zh"]
            undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select row_id,is_deleted,split_amount,project_name,cost_code from split_rows")
                    restored = {row["row_id"]: row for row in await cur.fetchall()}
                    assert restored[row_id]["is_deleted"] == 1
                    for original in [parent, *leaves]:
                        row = restored[original["row_id"]]
                        assert row["is_deleted"] == 0
                        assert (row["split_amount"], row["project_name"], row["cost_code"]) == (
                            original["split_amount"], original["project_name"], original["cost_code"])
                    assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=3) == 3
                    await cur.execute("select is_deleted from cloud_contract_row_overrides")
                    assert (await cur.fetchone())["is_deleted"] == 1
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select row_id,is_deleted,split_amount from split_rows")
                    rows = {row["row_id"]: row for row in await cur.fetchall()}
                    assert all(row["is_deleted"] for row in rows.values()) and rows[row_id]["split_amount"] == 7
        await repository._pool.close()

    _run_async(_deleted_tree(postgres_dsn, "speed_lark", first_delete="creation", scenario=scenario))
