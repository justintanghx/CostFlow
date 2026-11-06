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


def test_real_multi_sheet_import_waits_for_opposite_tab_history(postgres_dsn, monkeypatch):
    _run_async(_file_import_history(postgres_dsn, monkeypatch))


async def _file_import_history(dsn, monkeypatch):
    import asyncio
    import io

    from business_api import dependency_scopes, file_imports, financial_ledger_accounting
    from business_api.impact import ImpactGraph
    from tests.test_file_import_goldens import _workbook_bytes

    repository = PostgresBusinessRepository(dsn)
    alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1", "project-2"])
    fixture = alice.model_copy(update={"user_id": "fixture"})
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_master set project_name='Project One' where project_id='project-1'")
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Project Two')")
    for project in ("project-1", "project-2"):
        await _commit(repository, fixture, "project_budget_version", project, payload={"version": _sample_version()})
        await _commit(repository, alice, "project_budget_version", project, operation="soft_delete", revision=1)
    history = await repository.edit_history(user=alice)
    source = _workbook_bytes({"Project One": [["Cost Code", "Budget"], ["04-42-0010", 100]],
                              "Project Two": [["Cost Code", "Budget"], ["04-42-0010", 200]]})
    parsed = file_imports.parse_import_file(import_type="project_budget", filename="two-projects.xlsx", stream=io.BytesIO(source))
    assert [row["project_hint"] for row in parsed.rows] == ["Project One", "Project Two"]
    locked, started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids = {}
    original_lock = financial_ledger_accounting.lock_accounting_mutation_scopes
    original_import_lock = dependency_scopes.lock_source_import_inputs

    async def pause_history(cur, bodies, user, **kwargs):
        await cur.execute("select pg_backend_pid() as pid")
        pids["history"] = (await cur.fetchone())["pid"]
        result = await original_lock(cur, bodies, user, **kwargs)
        if not locked.is_set():
            locked.set()
            await release.wait()
        return result

    async def observe_import(cur, **kwargs):
        await cur.execute("select pg_backend_pid() as pid")
        pids["import"] = (await cur.fetchone())["pid"]
        started.set()
        return await original_import_lock(cur, **kwargs)

    monkeypatch.setattr(financial_ledger_accounting, "lock_accounting_mutation_scopes", pause_history)
    monkeypatch.setattr(dependency_scopes, "lock_source_import_inputs", observe_import)
    undo = asyncio.create_task(_move(repository, alice, direction="undo", target=history["undo"][-1]["action_id"],
                                      revision=history["revision"]))
    importing = None
    try:
        async with asyncio.timeout(8):
            await locked.wait()
            importing = asyncio.create_task(file_imports.apply_business_file_import(repository, parsed,
                user=alice.model_copy(update={"user_id": "bob"}), impact=ImpactGraph().resolve("upsert", "project_budget_version"),
                operation_id="real-budget-import", diagnostics_id="test"))
            await started.wait()
            async with repository._pool.connection() as observer:
                async with observer.cursor() as cur:
                    while True:
                        await cur.execute("select pg_blocking_pids(%s) as blockers", (pids["import"],))
                        if pids["history"] in (await cur.fetchone())["blockers"]:
                            break
                        await asyncio.sleep(0.01)
            release.set()
            await undo
            result = await importing
            assert result["ok"] and result["rows_imported"] == 2
    finally:
        release.set()
        tasks = [task for task in (undo, importing) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    tabs = await _state(repository, "cloud_project_budget_tabs")
    versions = await _state(repository, "cloud_project_budget_versions")
    assert len(versions) == 4 and sum(row["is_current"] for row in versions) == 2
    assert all(not row["is_deleted"] for row in tabs)
    assert {row["budget_amount"] for row in versions if row["is_current"]} == {100, 200}
    history = await repository.edit_history(user=alice)
    with pytest.raises(MutationRejected, match="changed after your edit"):
        await _move(repository, alice, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
    assert await _state(repository, "cloud_project_budget_versions") == versions
    await repository._pool.close()
