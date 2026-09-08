"""Real contract assignment uses the line project and applicable child scope."""

import pytest

from business_api.models import MutationDryRunRequest
from business_api.postgres_mutations import apply_contract_row_override_mutation
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_contract_edit_history_postgres import _fixture
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


def test_contract_assignment_uses_line_project_child_scope_and_preserves_siblings(postgres_dsn):
    _run_async(_scenario(postgres_dsn))


async def _scenario(dsn):
    repository, user = await _fixture(dsn)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "update cloud_contract_ledger set project_id='project-2',revision=revision+1 where id='contract-1'"
            )
            await cur.execute(
                "update cloud_contract_ledger_lines set scope_cost_code='01-11-0000',revision=revision+1 where id='line-1'"
            )
            await cur.execute(
                "insert into source_transactions(source_key,record_key,request_no,payee,amount) "
                "values('speed','contract-child-flow','TEST-CONTRACT','Recipient',200)"
            )
            for row_id, code in (
                ("contract-child-a", "01-11-0010"),
                ("contract-child-b", "26-01-0010"),
            ):
                await cur.execute(
                    """insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    recognized_project_id,recognized_cost_code,split_amount,output_revision)
                    values('local','speed','contract-child-flow',910,%s,0,0,true,'project-1',%s,100,1)""",
                    (row_id, code),
                )
    await _commit(
        repository,
        user,
        "contract_row_override",
        "contract-child-a",
        revision=0,
        payload={
            "project_id": "project-1",
            "field_key": "contract_ids",
            "new_value": ["contract-1"],
        },
    )
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "select row_id,contract_ids_json from cloud_contract_row_overrides where row_id like 'contract-child-%'"
            )
            assert [dict(row) for row in await cur.fetchall()] == [
                {"row_id": "contract-child-a", "contract_ids_json": '["contract-1"]'}
            ]
            multiple = MutationDryRunRequest(
                operation="upsert", entity_type="contract_row_override", entity_id="contract-child-a",
                client_mutation_id="contract-child-multiple",
                payload={"project_id": "project-1", "field_key": "contract_ids",
                         "new_value": ["contract-1", "contract-2"]},
            )
            with pytest.raises(MutationRejected, match="one contract"):
                await apply_contract_row_override_mutation(cur, multiple, user)
            body = MutationDryRunRequest(
                operation="upsert",
                entity_type="contract_row_override",
                entity_id="contract-child-b",
                client_mutation_id="contract-child-wrong-scope",
                payload={
                    "project_id": "project-1",
                    "field_key": "contract_ids",
                    "new_value": ["contract-1"],
                },
            )
            with pytest.raises(MutationRejected, match="cost-code scope"):
                await apply_contract_row_override_mutation(cur, body, user)
            await cur.execute(
                "select count(*) as n from cloud_contract_row_overrides where row_id='contract-child-b'"
            )
            assert (await cur.fetchone())["n"] == 0
            # Undo/redo may run before the retained split has been republished.
            # Its current subject still determines whether this contract fits.
            await cur.execute(
                """insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                recognized_project_id,recognized_cost_code,cost_code)
                values('local','contract-child-a',910,'contract-child-flow',0,0,
                       'project-1','01-11-0010','Raw source code')"""
            )
            await cur.execute(
                "delete from business_flow_projection_leaf_rows where row_id='contract-child-a'"
            )
            restored = body.model_copy(
                update={
                    "entity_id": "contract-child-a",
                    "client_mutation_id": "contract-child-retained-restore",
                }
            )
            await apply_contract_row_override_mutation(cur, restored, user, restoring_history=True)
            await cur.execute(
                "select contract_ids_json from cloud_contract_row_overrides where row_id='contract-child-a'"
            )
            assert (await cur.fetchone())["contract_ids_json"] == '["contract-1"]'
