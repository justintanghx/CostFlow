"""Personal master edits restore only their permitted inputs and deletion state."""

import uuid

import pytest

from business_api.impact import ImpactGraph
from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move

postgres_dsn = _postgres_dsn


async def _commit(repository, user, entity, identity, *, operation="upsert", revision=0, payload=None):
    body = MutationDryRunRequest(operation=operation, entity_type=entity, entity_id=identity,
                                 expected_revision=revision, client_mutation_id=uuid.uuid4().hex, payload=payload or {})
    return await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve(operation, entity),
                                             operation_id="master-history", diagnostics_id="master-history")


def test_worker_creation_batch_delete_and_precise_restore(postgres_dsn):
    _run_async(_workers(postgres_dsn))


async def _workers(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    for index in range(2):
        await _commit(repository, user, "worker_master", f"worker-{index}", payload={
            "worker_name": f"Worker {index}", "day_rate": 200, "recognized_name": "Acme"})
    batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
        operation="delete", entity_type="worker_master", entity_id=f"worker-{index}",
        expected_revision=1, client_mutation_id=uuid.uuid4().hex,
    ) for index in range(2)])
    result = await repository.commit_mutation_batch(batch, user=user, operation_id="delete-workers", diagnostics_id="test")
    assert len(result["history"]["undo"]) == 3 and result["history"]["undo"][0]["edit_count"] == 2
    deleted = result["history"]["undo"][0]["action_id"]
    await _move(repository, user, direction="undo", target=deleted, revision=3)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select is_deleted,raw_json from cloud_worker_master order by id")
            rows = await cur.fetchall()
            assert all(row["is_deleted"] == 0 and "Acme" in row["raw_json"] for row in rows)
    history = await repository.edit_history(user=user)
    creation = history["undo"][-1]["action_id"]
    await _move(repository, user, direction="undo", target=creation, revision=history["revision"])
    history = await repository.edit_history(user=user)
    assert not history["undo"]
    await _move(repository, user, direction="redo", target=history["redo"][1]["action_id"], revision=history["revision"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select count(*) as count from cloud_worker_master where is_deleted=0")
            assert (await cur.fetchone())["count"] == 2
            await cur.execute("select revision from cloud_worker_master where id='worker-0'")
            displayed_revision = (await cur.fetchone())["revision"]
    # The next ordinary edit uses the roster's displayed revision after redo.
    await _commit(repository, user, "worker_master", "worker-0", revision=displayed_revision,
                  payload={"field_key": "day_rate", "new_value": 210})


def test_full_worker_history_preserves_original_import_fields(postgres_dsn):
    _run_async(_worker_source_fields(postgres_dsn))


async def _worker_source_fields(dsn):
    import json

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_worker_master(id,org_id,worker_name,day_rate,raw_json) "
                              "values('import-worker','local','Imported worker',200,%s)",
                              (json.dumps({"recognized_name": "Acme", "original_invoice": "preserve this source field"}),))
    await _commit(repository, user, "worker_master", "import-worker", revision=1,
                  payload={"worker_name": "Imported worker", "day_rate": 250})
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select raw_json,day_rate from cloud_worker_master where id='import-worker'")
            row = await cur.fetchone()
            assert row["day_rate"] == 200
            assert json.loads(row["raw_json"]) == {"recognized_name": "Acme", "original_invoice": "preserve this source field"}


@pytest.mark.parametrize("entity,identity,field,new_name", [
    ("project_master", "project-1", "project_info_project_name", "History project"),
    ("vendor_master", "vendor-1", "supplier_name", "History supplier"),
])
def test_master_delete_restore_and_reused_name_conflict(postgres_dsn, entity, identity, field, new_name):
    _run_async(_master_delete(postgres_dsn, entity, identity, field, new_name))


async def _master_delete(dsn, entity, identity, field, new_name):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _commit(repository, user, entity, identity, payload={"field_key": field, "new_value": new_name})
    await _commit(repository, user, entity, identity, operation="delete", revision=1)
    history = await repository.edit_history(user=user)
    target = history["undo"][0]["action_id"]
    await _move(repository, user, direction="undo", target=target, revision=history["revision"])
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="redo", target=target, revision=history["revision"])
    other = user.model_copy(update={"user_id": "bob"})
    await _commit(repository, other, entity, "replacement-master", payload={"field_key": field, "new_value": new_name})
    history = await repository.edit_history(user=user)
    with pytest.raises(MutationRejected, match="already"):
        await _move(repository, user, direction="undo", target=target, revision=history["revision"])
    assert await repository.edit_history(user=user) == history
