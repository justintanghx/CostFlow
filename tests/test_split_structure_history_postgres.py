"""Record-local structural revisions protect personal split input history."""

import uuid

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest
from business_api.repository import MutationRejected
from business_api.split_structure import split_history_relations
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_deleted_split_projection_postgres import _deleted_tree
from tests.test_edit_history_postgres import _move, _split_history
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


def test_other_user_structure_aba_blocks_unchanged_row_history(postgres_dsn):
    async def scenario(repository, alice, edit, state):
        bob = alice.model_copy(update={"user_id": "bob"})
        await edit("split_amount", "150", 1)

        async def relations():
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await split_history_relations(cur, "history-split-0", org_id="local")

        before = await relations()
        row_before, _ = await state()
        await _commit(repository, bob, "split_row", "manual-bob-child", operation="insert", payload={
            "record_id": 901, "level": 0, "sort_order": 10, "split_amount": 0,
            "recognized_project_id": "project-1", "recognized_project_name": "History project"})
        await _commit(repository, bob, "split_row", "manual-bob-child", operation="delete", revision=1)
        after = await relations()
        assert before[0]["split_structure"]["topology"] == after[0]["split_structure"]["topology"]
        assert after[0]["split_structure"]["revision"] == before[0]["split_structure"]["revision"] + 2
        assert after[1:] == before[1:]
        history = await repository.edit_history(user=alice)
        with pytest.raises(MutationRejected) as changed:
            await _move(repository, alice, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        assert changed.value.code == "edit_history_conflict"
        row_after, _ = await state()
        assert row_after == row_before
        assert (await repository.edit_history(user=alice))["revision"] == history["revision"]
        await repository._pool.close()

    _run_async(_split_history(postgres_dsn, scenario=scenario))


def test_own_field_subtree_delete_and_exact_restore_history_is_continuous(postgres_dsn):
    async def scenario(repository, user, source, parent, leaves, mutate):
        from business_api.flow_leaf_projection import rebuild_flow_leaf_projection

        first, second = leaves
        await mutate(first, "update", {"field_key": "split_amount", "new_value": 65})
        await mutate(first, "delete")
        await mutate(parent, "delete")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                assert await rebuild_flow_leaf_projection(cur, source_key="speed_lark", output_revision=2) == 0
        await mutate(parent, "restore")
        await mutate(second, "restore")
        history = await repository.edit_history(user=user)
        assert len(history["undo"]) == 5
        assert "删除拆分行 2 项" in history["undo"][2]["description"]["zh"]

        async def rows():
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select row_id,is_deleted,split_amount,project_name,cost_code,is_user_modified from split_rows order by row_id")
                    return {row["row_id"]: dict(row) for row in await cur.fetchall()}

        final = await rows()
        assert final[first["row_id"]]["is_deleted"] == 1
        assert final[second["row_id"]]["is_deleted"] == 0
        for cycle in range(2):
            history = await repository.edit_history(user=user)
            undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            restored = await rows()
            assert all(row["is_deleted"] == 0 for row in restored.values())
            assert restored[first["row_id"]]["split_amount"] == first["split_amount"]
            assert restored[first["row_id"]]["is_user_modified"] == 0
            assert (restored[parent["row_id"]]["project_name"], restored[parent["row_id"]]["cost_code"]) == (parent["project_name"], parent["cost_code"])
            assert not undone["history"]["undo"]
            if cycle == 0:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select revision from business_revisions where entity_key=%s", (f"split_row:{first['row_id']}",))
                        revision = (await cur.fetchone())["revision"]
                batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
                    operation=operation, entity_type="split_row", entity_id=first["row_id"], expected_revision=revision,
                    client_mutation_id=uuid.uuid4().hex) for operation in ("delete", "restore")])
                result = await repository.commit_mutation_batch(batch, user=user, operation_id="net-zero-split", diagnostics_id="test")
                assert result["history"] == undone["history"]
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
            assert await rows() == final
        await repository._pool.close()

    _run_async(_deleted_tree(postgres_dsn, "speed_lark", first_delete="history", scenario=scenario))


@pytest.mark.parametrize("field_last", [True, False])
def test_mixed_net_zero_split_batch_preserves_existing_history(postgres_dsn, field_last, monkeypatch):
    async def scenario(repository, user, edit, state):
        await edit("split_amount", "150", 1)
        history = await repository.edit_history(user=user)
        changes = [("update", 151), ("delete", None), ("restore", None), ("update", 150)] if field_last else [
            ("update", 151), ("update", 150), ("delete", None), ("restore", None)]
        batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
            operation=operation, entity_type="split_row", entity_id="history-split-0", expected_revision=2,
            client_mutation_id=uuid.uuid4().hex,
            payload={"field_key": "split_amount", "new_value": value} if value is not None else {})
            for operation, value in changes])
        from business_api import edit_history_effects, mutation_batches

        reads = []
        update_reads = []
        original_read = mutation_batches.read_effects

        async def count_reads(*args, **kwargs):
            current = await original_read(*args, **kwargs)
            reads.append((args[1].entity_id, args[1].operation, current))
            return current

        async def observe_child(*args, **kwargs):
            current = await original_read(*args, **kwargs)
            if args[1].operation == "update" and kwargs.get("before_forward"):
                update_reads.append(current)
            return current

        monkeypatch.setattr(mutation_batches, "read_effects", count_reads)
        monkeypatch.setattr(edit_history_effects, "read_effects", observe_child)
        result = await repository.commit_mutation_batch(batch, user=user, operation_id="mixed-net-zero", diagnostics_id="test")
        # Net-zero rebasing shares a single structural read. Both field edits
        # lock and check their own allocation inputs before they are applied.
        assert [(row_id, operation) for row_id, operation, _ in reads] == [("history-split-0", "delete")]
        structural = reads[0][2]
        assert len(update_reads) == 2
        for current in (structural, *update_reads):
            assert [(row["target"]["table"], row["target"]["keys"]) for row in current] == [
                ("split_rows", {"row_id": "history-split-0"}),
                ("cloud_contract_row_overrides", {"row_id": "history-split-0"}),
            ]
            assert current[1]["state"] is None and current[1]["revision"] == 0
        assert structural[0]["target"]["split_structure"] is True
        assignment_guard = {
            "table": "cloud_contract_row_overrides", "keys": {"row_id": "history-split-0"},
            "fields": ["contract_ids_json", "is_deleted"], "value_field": "contract_ids_json",
            "split_assignment_guard": True,
        }
        assert structural[1]["target"] == assignment_guard
        for field in update_reads:
            assert field[0]["target"]["value_field"] == "split_amount"
            assert field[1]["target"] == {
                **assignment_guard, "fields": ["contract_ids_json", "raw_json", "is_deleted"],
                "allocation_input_guard": True,
            }
        assert result["history"] == history
        undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        assert (await state())[0]["split_amount"] == 100
        await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
        assert (await state())[0]["split_amount"] == 150
        await repository._pool.close()

    _run_async(_split_history(postgres_dsn, scenario=scenario))
