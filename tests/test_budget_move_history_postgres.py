import uuid

import pytest

from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_budget_input_history_postgres import _save
from tests.test_budget_tab_history_postgres import _seed_budget
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_project_budget_workbook import _sample_version
from tests.test_project_input_history_postgres import _state

postgres_dsn = _postgres_dsn


async def _command(repository, user, project, *, operation="update_current", payload=None):
    payload = payload or {}
    projects = [project, *([payload["new_project_id"]] if operation == "rename" else [])]
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select entity_key,revision from business_revisions where entity_key=any(%s::text[])",
                              ([f"project_budget_version:{item}" for item in projects],))
            versions = {row["entity_key"]: row["revision"] for row in await cur.fetchall()}
    body = MutationDryRunRequest(operation=operation, entity_type="project_budget_version", entity_id=project,
        expected_revision=versions.get(f"project_budget_version:{project}", 0), client_mutation_id=uuid.uuid4().hex,
        guard_revisions={f"project_budget_version:{item}": versions.get(f"project_budget_version:{item}", 0) for item in projects[1:]},
        payload=payload)
    return await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve(operation, body.entity_type),
                                            operation_id="budget-move-history", diagnostics_id="test")


@pytest.mark.parametrize("alias", [None, " Original alias "])
def test_budget_move_and_content_history_repeats_across_projects(postgres_dsn, alias):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1", "project-2"])
        await _seed_budget(repository, user)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Second') on conflict do nothing")
                await cur.execute("update cloud_project_budget_tabs set tab_alias=%s where project_id='project-1'", (alias,))
                await cur.execute("insert into cloud_budget_rows(id,org_id,project_id,scope_cost_code,budget_amount) values('budget-detail','local','project-1','01-01-0010','3000')")
        original = (await _state(repository, "cloud_project_budget_versions"))[0]
        await _save(repository, user, payload={"budget_amount": 3500})
        await _command(repository, user, "project-1", operation="rename", payload={"new_project_id": "project-2", "new_alias": "Second alias"})
        await _command(repository, user, "project-2", payload={"budget_amount": 4000})
        history = await repository.edit_history(user=user)
        assert len(history["undo"]) == 3 and "重挂项目" in history["undo"][1]["description"]["zh"]
        location = history["undo"][1]["location"]
        assert location["project_id"] == "__org__" and location["version_id"] == original["version_id"]
        for _ in range(2):
            undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            assert undone["history"]["redo"][1]["location"] == location
            restored = (await _state(repository, "cloud_project_budget_versions"))[0]
            assert restored["project_id"] == "project-1" and restored["budget_amount"] == original["budget_amount"]
            assert restored["raw_json"] == original["raw_json"] and restored["snapshot_json"] == original["snapshot_json"]
            assert (await _state(repository, "cloud_project_budget_tabs"))[0]["tab_alias"] == alias
            assert (await _state(repository, "cloud_budget_rows"))[0]["project_id"] == "project-1"
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
            moved = (await _state(repository, "cloud_project_budget_versions"))[0]
            assert moved["project_id"] == "project-2" and moved["budget_amount"] == 4000
            assert moved["raw_json"] == original["raw_json"] and moved["snapshot_json"] == original["snapshot_json"]
            assert (await _state(repository, "cloud_budget_rows"))[0]["project_id"] == "project-2"
            history = await repository.edit_history(user=user)
        await repository._pool.close()

    _run_async(scenario())


def test_budget_move_rejects_missing_source_without_creating_history(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="alice", role="super_admin")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Second') on conflict do nothing")
        with pytest.raises(MutationRejected) as missing:
            await _command(repository, user, "project-1", operation="rename", payload={"new_project_id": "project-2"})
        assert missing.value.code == "entity_not_found"
        assert not (await repository.edit_history(user=user))["undo"]
        assert not await _state(repository, "business_mutations")
        await repository._pool.close()

    _run_async(scenario())


def test_budget_selection_then_move_can_undo_and_redo_continuously(postgres_dsn):
    async def scenario():
        from tests.test_budget_selection_history_postgres import _seed_two

        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1", "project-2"])
        await _seed_two(repository, user)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Second') on conflict do nothing")
        await _save(repository, user, operation="set_current", payload={"version_id": "v1"})
        await _command(repository, user, "project-1", operation="rename", payload={"new_project_id": "project-2"})
        await _command(repository, user, "project-2", operation="set_current", payload={"version_id": "v2"})
        for _ in range(2):
            history = await repository.edit_history(user=user)
            undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            versions = await _state(repository, "cloud_project_budget_versions")
            assert {row["project_id"] for row in versions} == {"project-1"}
            assert [row["version_id"] for row in versions if row["is_current"]] == ["v2"]
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
            versions = await _state(repository, "cloud_project_budget_versions")
            assert {row["project_id"] for row in versions} == {"project-2"}
            assert [row["version_id"] for row in versions if row["is_current"]] == ["v2"]
        await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("change", ["empty_project_aba", "content_aba", "permission"])
def test_budget_move_history_rejects_other_user_changes_without_partial_restoration(postgres_dsn, change):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1", "project-2"])
        bob = user.model_copy(update={"user_id": "bob"})
        await _seed_budget(repository, user)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Second') on conflict do nothing")
        await _command(repository, user, "project-1", operation="rename", payload={"new_project_id": "project-2"})
        history = await repository.edit_history(user=user)
        actor = user
        if change == "empty_project_aba":
            await _command(repository, bob, "project-1", operation="upsert", payload={"version": _sample_version("replacement")})
            await _command(repository, bob, "project-1", operation="hard_delete")
        elif change == "content_aba":
            original_amount = (await _state(repository, "cloud_project_budget_versions"))[0]["budget_amount"]
            await _command(repository, bob, "project-2", payload={"budget_amount": 4000})
            await _command(repository, bob, "project-2", payload={"budget_amount": original_amount})
        else:
            actor = user.model_copy(update={"role": "editor", "project_ids": ["project-2"]})
        tables = ("cloud_project_budget_versions", "cloud_project_budget_tabs", "business_mutations")
        before = [await _state(repository, table) for table in tables]
        with pytest.raises(MutationRejected) as blocked:
            await _move(repository, actor, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        assert blocked.value.status_code == (403 if change == "permission" else 409)
        assert [await _state(repository, table) for table in tables] == before
        assert await repository.edit_history(user=user) == history
        await repository._pool.close()

    _run_async(scenario())
