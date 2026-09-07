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
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


async def _commit(repository, user, entity, identity, *, operation="upsert", revision=0, payload=None):
    body = MutationDryRunRequest(operation=operation, entity_type=entity, entity_id=identity,
                                 expected_revision=revision, client_mutation_id=uuid.uuid4().hex, payload=payload or {})
    return await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve(operation, entity),
                                             operation_id="master-history", diagnostics_id="master-history")


def test_supplier_creation_batch_delete_and_precise_restore(postgres_dsn):
    _run_async(_suppliers(postgres_dsn))


async def _suppliers(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    try:
        for index in range(2):
            await _commit(repository, user, "vendor_master", f"new-{index}",
                          payload={"field_key": "supplier_name", "new_value": f"New supplier {index}"})
        batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
            operation="delete", entity_type="vendor_master", entity_id=f"new-{index}",
            expected_revision=1, client_mutation_id=uuid.uuid4().hex,
        ) for index in range(2)])
        result = await repository.commit_mutation_batch(batch, user=user, operation_id="delete-suppliers", diagnostics_id="test")
        assert len(result["history"]["undo"]) == 3 and result["history"]["undo"][0]["edit_count"] == 2
        await _move(repository, user, direction="undo", target=result["history"]["undo"][0]["action_id"], revision=3)
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        history = await repository.edit_history(user=user)
        assert not history["undo"]
        await _move(repository, user, direction="redo", target=history["redo"][1]["action_id"], revision=history["revision"])
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select vendor_id,vendor_name,revision from cloud_vendor_master where vendor_id like 'new-%' and is_deleted=0")
                rows = await cur.fetchall()
                assert len(rows) == 2 and {row["vendor_name"] for row in rows} == {"New supplier 0", "New supplier 1"}
        import asyncio

        from business_api.postgres_read_models import PostgresReadModelProvider

        provider = PostgresReadModelProvider(dsn)
        try:
            visible = await asyncio.to_thread(provider.vendor_master)
            revision = next(row["revision"] for row in visible if row["vendor_uid"] == "new-0")
        finally:
            provider.close()
        await _commit(repository, user, "vendor_master", "new-0", revision=revision,
                      payload={"field_key": "supplier_name", "new_value": "Renamed supplier"})
    finally:
        await repository._pool.close()


def test_supplier_history_preserves_original_import_fields(postgres_dsn):
    _run_async(_supplier_source_fields(postgres_dsn))


async def _supplier_source_fields(dsn):
    import json

    from psycopg.types.json import Jsonb

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    raw = {"original_invoice": "preserve this source field"}
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_vendor_master set raw_json=%s,revision=revision+1 where vendor_id='vendor-1'", (json.dumps(raw),))
        await _commit(repository, user, "vendor_master", "vendor-1", revision=1,
                      payload={"field_key": "supplier_name", "new_value": "Changed"})
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select raw_json,vendor_name from cloud_vendor_master where vendor_id='vendor-1'")
                row = await cur.fetchone()
                assert row["vendor_name"] == "Acme" and row["raw_json"] == raw
                # Historical commands survive retirement but cannot write the archived table.
                await cur.execute("select actions from business_edit_history where user_id='alice'")
                actions = (await cur.fetchone())["actions"]
                actions[0]["commands"][0]["entity_type"] = "worker_master"
                await cur.execute("update business_edit_history set actions=%s where user_id='alice'", (Jsonb(actions),))
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected) as rejected:
            await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
        assert rejected.value.code == "edit_history_feature_retired"
        assert (await repository.edit_history(user=user))["revision"] == history["revision"]
    finally:
        await repository._pool.close()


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
