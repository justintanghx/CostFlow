"""Shared custom-column history preserves other users' later cell edits."""

import pytest

from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_project_input_history_postgres import _cell, _column, _state

postgres_dsn = _postgres_dsn


def test_column_creation_cell_rename_delete_restore_share_continuous_history(postgres_dsn):
    _run_async(_column_cycles(postgres_dsn))


async def _column_cycles(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _column(repository, user)
    await _cell(repository, user, "Shared note")
    await _column(repository, user, revision=1, label="Renamed", order_index=5)
    await _column(repository, user, revision=2, is_deleted=True)
    await _column(repository, user, revision=3, label="Renamed", order_index=5)
    history = await repository.edit_history(user=user)
    assert len(history["undo"]) == 5
    assert "恢复" in history["undo"][0]["description"]["zh"]
    assert "Delete" in history["undo"][1]["description"]["en"]
    assert "新增" in history["undo"][-1]["description"]["zh"]
    for _ in range(2):
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        assert (await _state(repository, "cloud_custom_columns"))[0]["is_deleted"]
        assert (await _state(repository, "cloud_custom_cell_values"))[0]["is_deleted"]
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
        column = (await _state(repository, "cloud_custom_columns"))[0]
        cell = (await _state(repository, "cloud_custom_cell_values"))[0]
        assert not column["is_deleted"] and column["label"] == "Renamed" and column["order_index"] == 5
        assert not cell["is_deleted"] and cell["value"] == "Shared note"
        history = await repository.edit_history(user=user)
    await repository._pool.close()


@pytest.mark.parametrize("change", ["new_cell", "cell_aba", "empty_cell"])
def test_undo_new_column_cannot_hide_another_users_cell_changes(postgres_dsn, change):
    _run_async(_column_conflict(postgres_dsn, change))


async def _column_conflict(dsn, change):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    other = user.model_copy(update={"user_id": "bob"})
    await _column(repository, user)
    await _cell(repository, other, "Bob's note")
    if change != "new_cell":
        await _cell(repository, other, "", revision=1)
    if change == "cell_aba":
        await _cell(repository, other, "Bob's note", revision=2)
    history = await repository.edit_history(user=user)
    before = await _state(repository, "cloud_custom_columns")
    cells = await _state(repository, "cloud_custom_cell_values")
    with pytest.raises(MutationRejected, match="changed after your edit"):
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    assert await _state(repository, "cloud_custom_columns") == before
    assert await _state(repository, "cloud_custom_cell_values") == cells
    await repository._pool.close()


def test_equal_column_and_cell_saves_keep_redo_across_own_related_revisions(postgres_dsn):
    _run_async(_column_noop(postgres_dsn))


async def _column_noop(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _column(repository, user)
    await _cell(repository, user, "First")
    await _cell(repository, user, "Second", revision=1)
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    history = await repository.edit_history(user=user)
    await _column(repository, user, revision=1)
    await _cell(repository, user, "First", revision=3)
    assert await repository.edit_history(user=user) == history
    denied = user.model_copy(update={"role": "guest"})
    with pytest.raises(MutationRejected):
        await _move(repository, denied, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
    await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
    assert (await _state(repository, "cloud_custom_cell_values"))[0]["value"] == "Second"
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
    assert (await _state(repository, "cloud_custom_columns"))[0]["is_deleted"]
    await repository._pool.close()


def test_later_column_conflict_rolls_back_earlier_cell_undo(postgres_dsn):
    _run_async(_atomic_column_conflict(postgres_dsn))


async def _atomic_column_conflict(dsn):
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _column(repository, user)
    await _cell(repository, user, "Alice's note")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Other project')")
    await _commit(repository, user.model_copy(update={"user_id": "bob"}), "custom_cell_value",
        "project_info:project-2:custom_note", payload={"new_value": "Bob's note"})
    history = await repository.edit_history(user=user)
    before = await _state(repository, "cloud_custom_cell_values")
    columns = await _state(repository, "cloud_custom_columns")
    with pytest.raises(MutationRejected, match="changed after your edit"):
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    assert await _state(repository, "cloud_custom_cell_values") == before
    assert await _state(repository, "cloud_custom_columns") == columns
    await repository._pool.close()
