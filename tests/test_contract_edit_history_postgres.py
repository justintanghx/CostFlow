"""Real contract OCC triggers, cascade restoration and individual ownership."""

import asyncio
import uuid

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected, RevisionConflict
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


async def _fixture(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_master set project_name='History project' where project_id='project-1'")
            await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_no,contract_name,contract_amount,raw_json) "
                              "values('contract-1','local','project-1','C001','Demolition',51000,'{\"source\":\"retained\"}')")
            await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,split_amount,is_deleted) "
                              "values('line-1','local','contract-1','project-1',30000,0),"
                              "('line-2','local','contract-1','project-1',21000,1)")
    return repository, user


async def _state(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select id,is_deleted,revision from cloud_contract_ledger_lines order by id")
            return [dict(row) for row in await cur.fetchall()]


def test_contract_delete_restores_prior_line_tombstones_and_continues_undo(postgres_dsn):
    _run_async(_cascade(postgres_dsn))


async def _cascade(dsn):
    repository, user = await _fixture(dsn)
    await _commit(repository, user, "contract_ledger_line", "line-1", revision=1,
                  payload={"project_id": "project-1", "field_key": "split_amount", "new_value": 31000})
    await _commit(repository, user, "contract_ledger", "contract-1", operation="delete", revision=1,
                  payload={"project_id": "project-1"})
    history = await repository.edit_history(user=user)
    target = history["undo"][0]["action_id"]
    assert "C001" in history["undo"][0]["description"]["zh"]
    for _ in range(2):
        await _move(repository, user, direction="undo", target=target, revision=history["revision"])
        assert [row["is_deleted"] for row in await _state(repository)] == [0, 1]
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=target, revision=history["revision"])
        assert [row["is_deleted"] for row in await _state(repository)] == [1, 1]
        history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select split_amount from cloud_contract_ledger_lines where id='line-1'")
            assert (await cur.fetchone())["split_amount"] == 30000
    assert [row["is_deleted"] for row in await _state(repository)] == [0, 1]
    provider = PostgresReadModelProvider(dsn)
    try:
        surface = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
    finally:
        provider.close()
    line = next(row for row in surface["lines"] if row["id"] == "line-1")
    with pytest.raises(RevisionConflict):
        await _commit(repository, user, "contract_ledger_line", "line-1", revision=2,
                      payload={"project_id": "project-1", "field_key": "split_amount", "new_value": 31001})
    await _commit(repository, user, "contract_ledger_line", "line-1", revision=line["revision"],
                  payload={"project_id": "project-1", "field_key": "split_amount", "new_value": 31001})


def test_contract_cascade_conflicts_with_a_later_child_edit(postgres_dsn):
    _run_async(_conflict(postgres_dsn))


async def _conflict(dsn):
    repository, user = await _fixture(dsn)
    await _commit(repository, user, "contract_ledger", "contract-1", operation="delete", revision=1,
                  payload={"project_id": "project-1"})
    # A server import or another writer changes a retained child while deleted.
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_contract_ledger_lines set split_amount=32000,revision=revision+1 where id='line-1'")
    history = await repository.edit_history(user=user)
    with pytest.raises(MutationRejected, match="changed"):
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    assert all(row["is_deleted"] for row in await _state(repository))


def test_contract_and_line_creation_are_one_replayable_batch(postgres_dsn):
    _run_async(_creation(postgres_dsn))


async def _creation(dsn):
    repository, user = await _fixture(dsn)
    batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[
        MutationDryRunRequest(operation="upsert", entity_type="contract_ledger", entity_id="new-contract", expected_revision=0,
                              client_mutation_id=uuid.uuid4().hex, payload={"project_id": "project-1", "contract_name": "Build",
                                                                          "contract_no": "C002", "raw_json": {"source": "manual"}}),
        MutationDryRunRequest(operation="upsert", entity_type="contract_ledger_line", entity_id="new-line", expected_revision=0,
                              client_mutation_id=uuid.uuid4().hex, payload={"project_id": "project-1", "contract_id": "new-contract",
                                                                          "split_amount": 2000}),
    ])
    result = await repository.commit_mutation_batch(batch, user=user, operation_id="create-contract", diagnostics_id="test")
    history = result["history"]
    target = history["undo"][0]["action_id"]
    assert len(history["undo"]) == 1 and history["undo"][0]["edit_count"] == 2
    for _ in range(2):
        await _move(repository, user, direction="undo", target=target, revision=history["revision"])
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=target, revision=history["revision"])
        history = await repository.edit_history(user=user)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select is_deleted,raw_json from cloud_contract_ledger where id='new-contract'")
                row = await cur.fetchone()
                assert row["is_deleted"] == 0 and "manual" in row["raw_json"]
                await cur.execute("select is_deleted,split_amount from cloud_contract_ledger_lines where id='new-line'")
                assert dict(await cur.fetchone()) == {"is_deleted": 0, "split_amount": 2000}


def test_sibling_splits_have_independent_contracts_and_atomic_history(postgres_dsn):
    _run_async(_assignments(postgres_dsn))


async def _assignments(dsn):
    repository, user = await _fixture(dsn)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_no,contract_name) "
                              "values('contract-2','local','project-1','C002','Electrical')")
            await cur.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount) "
                              "values('speed','contract-flow','F001','Recipient',200)")
            for index in range(2):
                await cur.execute("""insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    recognized_project_id,split_amount,output_revision)
                    values('local','speed','contract-flow',910,%s,0,%s,true,'project-1',100,1)""",
                                  (f"assignment-{index}", index))
    commands = [MutationDryRunRequest(operation="upsert", entity_type="contract_row_override", entity_id=f"assignment-{index}",
        expected_revision=0, client_mutation_id=uuid.uuid4().hex,
        payload={"project_id": "project-1", "field_key": "contract_ids", "new_value": [f"contract-{index + 1}"]})
        for index in range(2)]
    result = await repository.commit_mutation_batch(MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands),
                                                    user=user, operation_id="assign-contracts", diagnostics_id="test")
    history = result["history"]
    target = history["undo"][0]["action_id"]
    assert "Demolition" in history["undo"][0]["description"]["en"]
    assert "Electrical" in history["undo"][0]["description"]["en"]
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select contract_ids_json from cloud_contract_row_overrides order by row_id")
            assert [row["contract_ids_json"] for row in await cur.fetchall()] == ['["contract-1"]', '["contract-2"]']
    await _move(repository, user, direction="undo", target=target, revision=history["revision"])
    history = await repository.edit_history(user=user)
    await _commit(repository, user.model_copy(update={"user_id": "bob"}), "contract_ledger", "contract-2",
                  operation="delete", revision=1, payload={"project_id": "project-1"})
    with pytest.raises(MutationRejected, match="active contracts"):
        await _move(repository, user, direction="redo", target=target, revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select is_deleted from cloud_contract_row_overrides")
            assert all(row["is_deleted"] for row in await cur.fetchall())


def test_contract_project_change_recomputes_and_notifies_both_projects(postgres_dsn):
    _run_async(_project_change(postgres_dsn))


async def _project_change(dsn):
    repository, user = await _fixture(dsn)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','New project')")
    result = await _commit(repository, user, "contract_ledger_line", "line-1", revision=1,
                           payload={"project_id": "project-1", "field_key": "project_id", "new_value": "New project"})
    assert all(set(job.project_ids) == {"project-1", "project-2"} for job in result.queued_jobs)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select scope_key,authoritative_result from business_change_events where audit_id=%s order by scope_key", (result.audit_id,))
            events = await cur.fetchall()
            assert [event["scope_key"] for event in events] == ["project-1", "project-2"]
            assert all(set(event["authoritative_result"]) == {"id", "revision", "is_deleted"} for event in events)
    history = await repository.edit_history(user=user)
    assert history["undo"][0]["project_ids"] == ["project-1", "project-2"]
    await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select project_id from cloud_contract_ledger_lines where id='line-1'")
            assert (await cur.fetchone())["project_id"] == "project-1"
