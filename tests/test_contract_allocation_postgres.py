"""Real transactional allocation assignment and precise leaf-input undo."""

import json

import pytest

from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("line_code,recognized", [("01-01-0000", "01-01-0000"), ("unknown", "")])
@pytest.mark.parametrize("resume", ["redo", "new_edit"])
def test_contract_allocation_changes_one_leaf_atomically_and_undo_restores_inputs(postgres_dsn, line_code, recognized, resume):
    _run_async(_scenario(postgres_dsn, line_code, recognized, resume))


async def _scenario(dsn, line_code, recognized, resume):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="allocation-editor", role="super_admin")
    try:
        await _seed(repository)
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,contract_amount)"
                                  " values('local','allocation-contract','project-1','Work',10000)")
                await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,scope_cost_code,split_amount)"
                                  " values('local','allocation-line','allocation-contract','project-1',%s,8000)", (line_code,))
                await cur.execute("insert into business_revisions(entity_key,revision) values('split_row:published-1-0',1)")
                await cur.execute("select cost_code,recognized_cost_code,split_amount from business_flow_projection_leaf_rows"
                                  " where row_id='published-1-0'")
                before = dict(await cur.fetchone())
        payload = {"project_id": "project-1", "field_key": "attributed_contract", "new_value": "allocation-line",
                   "expected_assignment_revision": 0, "expected_allocation_revision": 999}
        with pytest.raises(MutationRejected) as rejected:
            await _commit(repository, user, "split_row", "published-1-0", operation="update", revision=1, payload=payload)
        assert rejected.value.code == "contract_allocation_changed"
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("select row_id from split_rows where row_id='published-1-0'")
                assert await cur.fetchone() is None  # Even first-edit materialization rolled back.
        payload["expected_allocation_revision"] = 1
        await _commit(repository, user, "split_row", "published-1-0", operation="update", revision=1, payload=payload)
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("select cost_code,recognized_cost_code,split_amount,leaf_overrides_json from split_rows"
                                  " where row_id='published-1-0'")
                selected = dict(await cur.fetchone())
                assert selected["cost_code"] == before["cost_code"]
                assert selected["split_amount"] == before["split_amount"]
                assert selected["recognized_cost_code"] == recognized
                assert json.loads(selected["leaf_overrides_json"])["attributed_contract"] == "allocation-line"
                await cur.execute("select row_id,contract_ids_json from cloud_contract_row_overrides")
                assert [dict(row) for row in await cur.fetchall()] == [
                    {"row_id": "published-1-0", "contract_ids_json": '["allocation-contract"]'}]
        history = await repository.edit_history(user=user)
        undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("select recognized_cost_code,leaf_overrides_json from split_rows where row_id='published-1-0'")
                restored = dict(await cur.fetchone())
                assert restored["recognized_cost_code"] == before["recognized_cost_code"]
                assert restored["leaf_overrides_json"] == "{}"
                await cur.execute("select is_deleted from cloud_contract_row_overrides where row_id='published-1-0'")
                assert (await cur.fetchone())["is_deleted"] == 1
        if resume == "redo":
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
        else:
            await _commit(repository, user, "split_row", "published-1-0", operation="update", revision=3, payload=payload)
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                await cur.execute("select recognized_cost_code,leaf_overrides_json from split_rows where row_id='published-1-0'")
                resumed = dict(await cur.fetchone())
                assert resumed["recognized_cost_code"] == recognized
                assert json.loads(resumed["leaf_overrides_json"])["attributed_contract"] == "allocation-line"
    finally:
        await repository._pool.close()
