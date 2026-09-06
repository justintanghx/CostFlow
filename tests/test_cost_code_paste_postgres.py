"""Excel-shaped code batches use dictionary identity and one personal undo."""

import uuid

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move, _split_history

postgres_dsn = _postgres_dsn


def test_pasted_codes_are_exact_atomic_and_personally_undoable(postgres_dsn):
    async def scenario(repository, user, edit, state):
        async with repository._pool.connection() as conn:
            await conn.execute("update cloud_cost_code_dict set desc_zh='场地' where code='02-00-0000'")

        async def batch(values, revision):
            commands = [MutationDryRunRequest(
                operation="update", entity_type="split_row", entity_id=f"history-split-{index}",
                expected_revision=revision, field_key="recognized_cost_code", client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": f"history-split-{index}", "project_id": "project-1",
                         "field_key": "recognized_cost_code", "new_value": value},
            ) for index, value in enumerate(values)]
            return await repository.commit_mutation_batch(MutationBatchRequest(
                idempotency_key=uuid.uuid4().hex, commands=commands), user=user,
                operation_id="code-paste", diagnostics_id="code-paste")

        result = await batch(["０２－００－００００", "02-00-0000 场地"], 1)
        history = result["history"]
        assert len(history["undo"]) == 1 and history["undo"][0]["edit_count"] == 2
        row, _ = await state()
        assert row["recognized_cost_code"] == "02-00-0000" and row["cost_code"] == "Raw code"
        moved = await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        before, _ = await state()
        assert before["recognized_cost_code"] == "01-00-0000"
        for invalid in ("02-00-9999", "02-00-0000 incorrect label"):
            with pytest.raises(MutationRejected, match="authoritative"):
                await batch(["02-00-0000", invalid], before["revision"])
            assert (await state())[0] == before
            assert await repository.edit_history(user=user) == moved["history"]
        assert not (await repository.edit_history(user=user.model_copy(update={"user_id": "bob"})))["undo"]
        await repository._pool.close()

    _run_async(_split_history(postgres_dsn, scenario=scenario))


def test_supplier_recode_mixed_flow_and_off_process_cost_is_atomic(postgres_dsn):
    async def scenario(repository, user, edit, state):
        from tests.test_edit_history_postgres import _seed

        await _seed(repository, user)
        async def batch(code):
            return await repository.commit_mutation_batch(MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[
                MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="history-split-0",
                    expected_revision=1, field_key="recognized_cost_code", client_mutation_id=uuid.uuid4().hex,
                    payload={"project_id": "project-1", "field_key": "recognized_cost_code", "new_value": "02-00-0000"}),
                MutationDryRunRequest(operation="upsert", entity_type="off_process_cost", entity_id="history-cost",
                    expected_revision=1, field_key="recognized_cost_code", client_mutation_id=uuid.uuid4().hex,
                    payload={"project_id": "project-1", "field_key": "cost_code", "new_value": code}),
            ]), user=user, operation_id="supplier-recode", diagnostics_id="supplier-recode")
        with pytest.raises(MutationRejected, match="authoritative"):
            await batch("02-00-9999")
        assert not (await repository.edit_history(user=user))["undo"]
        result = await batch("02-00-0000")
        async with repository._pool.connection() as conn:
            row = await (await conn.execute("select cost_code from cloud_off_process_cost where id='history-cost'")).fetchone()
            assert row["cost_code"] == "02-00-0000"
        history = result["history"]
        assert len(history["undo"]) == 1 and history["undo"][0]["edit_count"] == 2
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        assert (await state())[0]["recognized_cost_code"] == "01-00-0000"
        async with repository._pool.connection() as conn:
            row = await (await conn.execute("select cost_code from cloud_off_process_cost where id='history-cost'")).fetchone()
            assert not row["cost_code"]
        await repository._pool.close()

    _run_async(_split_history(postgres_dsn, scenario=scenario))
