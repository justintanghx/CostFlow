"""Project child flag history retains legacy inputs and unrelated source JSON."""

import json

import pytest

from business_api.models import UserContext
from business_api.postgres_read_models import _project_is_sub_row
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


async def _row(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select * from cloud_project_master where project_id='project-1'")
            return dict(await cur.fetchone())


async def _flag(repository, user, value):
    row = await _row(repository)
    return await _commit(repository, user, "project_master", "project-1", revision=row["revision"],
                         payload={"field_key": "project_info_is_sub_row", "new_value": value})


@pytest.mark.parametrize("legacy", [{}, {"parent_id": "__child__"},
                                   {"is_sub_row": True, "parent_id": "parent-project"}])
def test_sub_row_and_name_share_continuous_history_with_precise_legacy_restore(postgres_dsn, legacy):
    _run_async(_cycles(postgres_dsn, legacy))


async def _cycles(dsn, legacy):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    raw = {**legacy, "imported_note": "Source text remains untouched", "project_number": "Original source number"}
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_master set raw_json=%s,project_name='Original project' where project_id='project-1'",
                              (json.dumps(raw),))
    original = await _row(repository)
    previous = _project_is_sub_row({"project_raw_json": raw})
    await _flag(repository, user, not previous)
    await _commit(repository, user, "project_master", "project-1", revision=1,
                  payload={"field_key": "project_info_project_name", "new_value": "Edited project"})
    history = await repository.edit_history(user=user)
    assert len(history["undo"]) == 2
    assert "是否为子行" in history["undo"][-1]["description"]["zh"]
    assert "Is sub-row" in history["undo"][-1]["description"]["en"]
    for _ in range(2):
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        restored = await _row(repository)
        assert restored["raw_json"] == raw
        assert restored["project_name"] == original["project_name"] and not restored["is_deleted"]
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
        restored = await _row(repository)
        updated_raw = restored["raw_json"]
        assert restored["project_name"] == "Edited project"
        assert _project_is_sub_row({"project_raw_json": updated_raw}) is not previous
        assert updated_raw["imported_note"] == raw["imported_note"]
        assert updated_raw["project_number"] == raw["project_number"]
        history = await repository.edit_history(user=user)
    await repository._pool.close()


def test_equal_child_flag_keeps_redo_but_other_user_aba_conflicts(postgres_dsn):
    _run_async(_noops_and_conflict(postgres_dsn))


async def _noops_and_conflict(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    await _flag(repository, user, True)
    await _flag(repository, user, False)
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select project.revision as physical,guard.revision as guarded "
                              "from cloud_project_master project join business_revisions guard "
                              "on guard.entity_key='project_master:'||project.project_id where project.project_id='project-1'")
            revisions = await cur.fetchone()
            assert revisions["physical"] == revisions["guarded"] == 3
    history = await repository.edit_history(user=user)
    await _flag(repository, user, "子行")
    assert await repository.edit_history(user=user) == history
    await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
    other = user.model_copy(update={"user_id": "bob"})
    await _flag(repository, other, True)
    await _flag(repository, other, False)
    history = await repository.edit_history(user=user)
    before = await _row(repository)
    with pytest.raises(MutationRejected, match="changed after your edit"):
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    assert await _row(repository) == before
    assert len((await repository.edit_history(user=other))["undo"]) == 2
    await repository._pool.close()
