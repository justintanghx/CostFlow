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
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        await _commit(repository, user, entity, identity, payload={"field_key": field, "new_value": new_name})
        if entity == "project_master":
            await _project_state(repository, identity, revision=1)
        await _commit(repository, user, entity, identity, operation="delete", revision=1)
        if entity == "project_master":
            await _project_state(repository, identity, revision=2)
        history = await repository.edit_history(user=user)
        target = history["undo"][0]["action_id"]
        await _move(repository, user, direction="undo", target=target, revision=history["revision"])
        if entity == "project_master":
            assert not (await _project_state(repository, identity, revision=3))["is_deleted"]
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=target, revision=history["revision"])
        if entity == "project_master":
            assert (await _project_state(repository, identity, revision=4))["is_deleted"]
        other = user.model_copy(update={"user_id": "bob"})
        await _commit(repository, other, entity, "replacement-master", payload={"field_key": field, "new_value": new_name})
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected, match="already"):
            await _move(repository, user, direction="undo", target=target, revision=history["revision"])
        assert await repository.edit_history(user=user) == history
    finally:
        await repository._pool.close()


async def _project_state(repository, identity, *, revision):
    async with repository._pool.connection() as conn:
        row = await (await conn.execute(
            "select project.*,guard.revision as guarded_revision from cloud_project_master project "
            "join business_revisions guard on guard.entity_key='project_master:'||project.project_id "
            "where project.org_id='local' and project.project_id=%s", (identity,),
        )).fetchone()
    assert row["revision"] == row["guarded_revision"] == revision
    return dict(row)


def test_project_creation_history_revives_in_one_physical_and_occ_write(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="alice", role="super_admin")
        identity = "created-project"
        try:
            await _commit(repository, user, "project_master", identity,
                          payload={"field_key": "project_info_project_name", "new_value": "Created project"})
            original = await _project_state(repository, identity, revision=1)
            for revision in range(2, 6):
                direction = "undo" if revision % 2 == 0 else "redo"
                history = await repository.edit_history(user=user)
                await _move(repository, user, direction=direction, target=history[direction][0]["action_id"],
                            revision=history["revision"])
                row = await _project_state(repository, identity, revision=revision)
                assert bool(row["is_deleted"]) is (direction == "undo")
                assert row["project_name"] == original["project_name"]
                assert row["project_number"] == original["project_number"]
                assert row["raw_json"] == original["raw_json"]
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("legacy", [{}, {"parent_id": "__child__"},
                                   {"is_sub_row": True, "parent_id": "parent-project"}])
def test_project_history_restores_only_legacy_child_inputs_in_one_write(postgres_dsn, legacy):
    from psycopg.types.json import Jsonb

    from business_api.postgres_read_models import _project_is_sub_row

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="alice", role="super_admin")
        raw = {**legacy, "imported_note": "[]", "source_fields": {"keep": ["unchanged"]}}
        try:
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_project_master set raw_json=%s,revision=revision+1 "
                                   "where project_id='project-1'", (Jsonb(raw),))
            desired = not _project_is_sub_row({"project_raw_json": raw})
            await _commit(repository, user, "project_master", "project-1", revision=1,
                          payload={"field_key": "project_info_is_sub_row", "new_value": desired,
                                   "restoring_inputs": {"project_name": "Client cannot restore fields",
                                                        "sub_row_inputs": {"imported_note": "overwritten"}}})
            edited = await _project_state(repository, "project-1", revision=2)
            assert edited["project_name"] != "Client cannot restore fields"
            assert edited["raw_json"]["imported_note"] == "[]"
            for revision in range(3, 7):
                direction = "undo" if revision % 2 else "redo"
                history = await repository.edit_history(user=user)
                await _move(repository, user, direction=direction, target=history[direction][0]["action_id"],
                            revision=history["revision"])
                restored = await _project_state(repository, "project-1", revision=revision)
                assert restored["raw_json"] == (raw if direction == "undo" else edited["raw_json"])
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_project_flag_noop_and_other_user_aba_with_production_occ(postgres_dsn):
    from tests.test_project_sub_row_history_postgres import _noops_and_conflict

    _run_async(_noops_and_conflict(postgres_dsn))
