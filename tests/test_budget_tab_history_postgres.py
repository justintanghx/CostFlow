"""Budget tab history preserves workbook versions and refuses later edits."""

import pytest

from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit
from tests.test_project_budget_workbook import _sample_version
from tests.test_project_input_history_postgres import _state

postgres_dsn = _postgres_dsn


async def _seed_budget(repository, user):
    await _commit(repository, user, "project_budget_version", "project-1",
                  payload={"project_id": "project-1", "version": _sample_version()})
    assert not (await repository.edit_history(user=user))["undo"]  # Import has its own lifecycle.


def test_budget_tab_delete_restore_repeated_history_does_not_copy_or_modify_workbook(postgres_dsn):
    _run_async(_tab_cycles(postgres_dsn))


async def _tab_cycles(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed_budget(repository, user)
    versions = await _state(repository, "cloud_project_budget_versions")
    await _commit(repository, user, "project_budget_version", "project-1", operation="soft_delete", revision=1)
    await _commit(repository, user, "project_budget_version", "project-1", operation="restore", revision=2)
    history = await repository.edit_history(user=user)
    assert len(history["undo"]) == 2
    assert "预算工作表" in history["undo"][0]["description"]["zh"]
    assert "Delete" in history["undo"][-1]["description"]["en"]
    for _ in range(2):
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        assert (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        assert not (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
        assert not (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
        assert await _state(repository, "cloud_project_budget_versions") == versions
        history = await repository.edit_history(user=user)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select actions from business_edit_history where user_id='alice'")
            actions = str((await cur.fetchone())["actions"])
            assert "snapshot_json" not in actions and "recognized_json" not in actions
    await repository._pool.close()


@pytest.mark.parametrize("change", ["edit", "import"])
def test_budget_tab_history_rejects_later_budget_changes(postgres_dsn, change):
    _run_async(_tab_conflict(postgres_dsn, change))


async def _tab_conflict(dsn, change):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    other = user.model_copy(update={"user_id": "bob"})
    await _seed_budget(repository, user)
    await _commit(repository, user, "project_budget_version", "project-1", operation="soft_delete", revision=1)
    await _commit(repository, other, "project_budget_version", "project-1", revision=2,
        operation="update_current" if change == "edit" else "upsert",
        payload={"budget_amount": 3200} if change == "edit" else {"version": _sample_version("v2", amount=4500)})
    history = await repository.edit_history(user=user)
    tabs = await _state(repository, "cloud_project_budget_tabs")
    versions = await _state(repository, "cloud_project_budget_versions")
    with pytest.raises(MutationRejected, match="changed after your edit"):
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    assert await _state(repository, "cloud_project_budget_tabs") == tabs
    assert await _state(repository, "cloud_project_budget_versions") == versions
    await repository._pool.close()
