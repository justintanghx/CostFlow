"""Record-local structural revisions protect personal split input history."""

import pytest

from business_api.repository import MutationRejected
from business_api.split_structure import split_history_relations
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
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
