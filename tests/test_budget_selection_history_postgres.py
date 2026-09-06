"""Current-version choice joins content/tab history without replacing sheets."""

import json
import uuid

import pytest

from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_budget_input_history_postgres import _save
from tests.test_budget_tab_history_postgres import _seed_budget
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_mutation_batch_postgres import _batch
from tests.test_project_budget_workbook import _sample_version
from tests.test_project_input_history_postgres import _state

postgres_dsn = _postgres_dsn


async def _seed_two(repository, user):
    await _seed_budget(repository, user)
    await _save(repository, user, operation="upsert", payload={"version": _sample_version("v2", amount=4500)})


@pytest.mark.parametrize("no_op", ["same", "batch", "mixed_batch"])
def test_current_version_content_and_tab_history_repeats_without_sheet_copies(postgres_dsn, no_op):
    _run_async(_selection_cycles(postgres_dsn, no_op))


async def _selection_cycles(dsn, no_op):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed_two(repository, user)
    original = {row["version_id"]: row for row in await _state(repository, "cloud_project_budget_versions")}
    await _save(repository, user, payload={"budget_amount": 5000})
    await _save(repository, user, operation="set_current", payload={"version_id": "v1"})
    await _save(repository, user, payload={"budget_amount": 3500})
    await _save(repository, user, operation="soft_delete")
    await _save(repository, user, operation="restore")
    await _save(repository, user, operation="set_current", payload={"version_id": "v2"})
    history = await repository.edit_history(user=user)
    assert len(history["undo"]) == 6
    assert "切换当前版本" in history["undo"][0]["description"]["zh"]
    assert "Change current version" in history["undo"][0]["description"]["en"]
    for _ in range(2):
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        current = {row["version_id"]: row for row in await _state(repository, "cloud_project_budget_versions")}
        for version in original:
            for field in ("budget_amount", "is_current", "snapshot_json", "recognized_json", "raw_json"):
                assert current[version][field] == original[version][field]
        assert not (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
        history = await repository.edit_history(user=user)
        if no_op == "same":
            await _save(repository, user, operation="set_current", payload={"version_id": "v2"})
        else:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select revision from business_revisions where entity_key='project_budget_version:project-1'")
                    revision = (await cur.fetchone())["revision"]
            commands = [MutationDryRunRequest(operation="set_current", entity_type="project_budget_version", entity_id="project-1",
                payload={"version_id": version}, expected_revision=revision, client_mutation_id=uuid.uuid4().hex) for version in ("v1", "v2")]
            if no_op == "mixed_batch":
                commands.extend(MutationDryRunRequest(operation=operation, entity_type="project_budget_version", entity_id="project-1",
                    expected_revision=revision, client_mutation_id=uuid.uuid4().hex) for operation in ("soft_delete", "restore"))
            _, result = await _batch(repository, user, commands)
            assert result["history"] == history
        assert await repository.edit_history(user=user) == history
        await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
        current = {row["version_id"]: row for row in await _state(repository, "cloud_project_budget_versions")}
        assert current["v1"]["budget_amount"] == 3500 and current["v2"]["budget_amount"] == 5000
        assert current["v2"]["is_current"] and not current["v1"]["is_current"]
        for version in original:
            for field in ("snapshot_json", "recognized_json", "raw_json"):
                assert current[version][field] == original[version][field]
        history = await repository.edit_history(user=user)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select actions from business_edit_history where user_id='alice'")
            actions = (await cur.fetchone())["actions"]
            selection = next(action for action in actions if action["commands"][0]["operation"] == "set_current")
            assert "snapshot_json" not in json.dumps(selection) and "budget_delta" not in json.dumps(selection)
    await repository._pool.close()


@pytest.mark.parametrize("change", ["aba", "import"])
def test_budget_selection_rejects_other_user_or_new_version_without_partial_undo(postgres_dsn, change):
    _run_async(_selection_conflict(postgres_dsn, change))


async def _selection_conflict(dsn, change):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    other = user.model_copy(update={"user_id": "bob"})
    await _seed_two(repository, user)
    await _save(repository, user, operation="set_current", payload={"version_id": "v1"})
    if change == "aba":
        for version in ("v2", "v1"):
            await _save(repository, other, operation="set_current", payload={"version_id": version})
    else:
        await _save(repository, other, operation="upsert", payload={"version": _sample_version("v3", amount=8000)})
    history = await repository.edit_history(user=user)
    before = await _state(repository, "cloud_project_budget_versions")
    with pytest.raises(MutationRejected, match="changed after your edit"):
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    assert await repository.edit_history(user=user) == history
    assert await _state(repository, "cloud_project_budget_versions") == before
    await repository._pool.close()
