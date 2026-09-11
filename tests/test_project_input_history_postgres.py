"""Project input history preserves unset values and current shared identities."""

import uuid

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


async def _state(repository, table, clause="true"):
    # Identifiers are literal test-owned inputs, never fixture/user data.
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            if table == "cloud_project_profile":
                await cur.execute("select p.*,coalesce(r.revision,p.revision) as revision from cloud_project_profile p "
                                  "left join business_revisions r on r.entity_key='project_profile:'||p.project_id "
                                  f"where {clause} order by p.revision")
            elif table == "cloud_custom_cell_values":
                await cur.execute("select c.*,coalesce(r.revision,c.revision) as revision from cloud_custom_cell_values c "
                                  "left join business_revisions r on r.entity_key='custom_cell_value:'||c.view_key||':'||c.row_key||':'||c.column_key "
                                  f"where {clause} order by c.revision")
            else:
                await cur.execute(f"select * from {table} where {clause} order by revision")
            return [dict(row) for row in await cur.fetchall()]


def test_project_profile_history_restores_null_and_creation_through_repeated_moves(postgres_dsn):
    _run_async(_profile_cycles(postgres_dsn))


async def _profile_cycles(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        for revision, (field, value) in enumerate((("plot_area", "1250.25"), ("cost_owner", "Alice"),
                                                  ("area_type", "living_area"), ("plot_area", None))):
            await _commit(repository, user, "project_profile", "project-1", revision=revision,
                          payload={"field_key": field, "new_value": value})
        history = await repository.edit_history(user=user)
        assert len(history["undo"]) == 4
        assert "地块面积" in history["undo"][0]["description"]["zh"]
        assert "Lot size" in history["undo"][0]["description"]["en"]
        for _ in range(2):
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                        revision=history["revision"])
            assert str((await _state(repository, "cloud_project_profile"))[0]["plot_area"]) == "1250.25"
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"],
                        revision=history["revision"])
            assert (await _state(repository, "cloud_project_profile"))[0]["is_deleted"] == 1
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"],
                        revision=history["revision"])
            row = (await _state(repository, "cloud_project_profile"))[0]
            assert row["plot_area"] is None and row["cost_owner"] == "Alice"
            assert row["area_type"] == "living_area" and row["floor_count"] is None and not row["is_deleted"]
            history = await repository.edit_history(user=user)
    finally:
        await repository._pool.close()


def test_profile_creation_undo_preserves_another_users_other_field(postgres_dsn):
    _run_async(_profile_conflict(postgres_dsn))


def test_profile_equal_numeric_save_preserves_redo(postgres_dsn):
    _run_async(_profile_noop(postgres_dsn))


def test_initial_empty_profile_and_cell_saves_do_not_clear_redo_or_revive_old_inputs(postgres_dsn):
    _run_async(_empty_inputs(postgres_dsn))


async def _empty_inputs(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        await _column(repository, user)
        await _cell(repository, user, "25", metrics=True)
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                    revision=history["revision"])
        history = await repository.edit_history(user=user)
        await _commit(repository, user, "project_profile", "project-1",
                      payload={"field_key": "plot_area", "new_value": None})
        await _cell(repository, user, "")
        assert await repository.edit_history(user=user) == history
        profile = (await _state(repository, "cloud_project_profile"))[0]
        cell = (await _state(repository, "cloud_custom_cell_values", "view_key='project_info'"))[0]
        assert profile["revision"] == 1 and profile["is_deleted"] == 1
        assert cell["revision"] == 1 and cell["is_deleted"] == 1
        await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"],
                    revision=history["revision"])
        await _commit(repository, user, "project_profile", "project-1", revision=profile["revision"],
                      payload={"field_key": "plot_area", "new_value": 100})
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                    revision=history["revision"])
        history = await repository.edit_history(user=user)
        profile = (await _state(repository, "cloud_project_profile"))[0]
        await _commit(repository, user, "project_profile", "project-1", revision=profile["revision"],
                      payload={"field_key": "cost_owner", "new_value": ""})
        assert await repository.edit_history(user=user) == history
        profile = (await _state(repository, "cloud_project_profile"))[0]
        await _commit(repository, user, "project_profile", "project-1", revision=profile["revision"],
                      payload={"field_key": "cost_owner", "new_value": "Alice"})
        profile = (await _state(repository, "cloud_project_profile"))[0]
        assert profile["cost_owner"] == "Alice" and profile["plot_area"] is None and not profile["is_deleted"]
        assert not (await repository.edit_history(user=user))["redo"]
    finally:
        await repository._pool.close()


async def _profile_noop(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="editor", project_ids=["project-1"])
        for revision, value in enumerate(("100", "200")):
            await _commit(repository, user, "project_profile", "project-1", revision=revision,
                          payload={"field_key": "plot_area", "new_value": value})
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                    revision=history["revision"])
        history = await repository.edit_history(user=user)
        row = (await _state(repository, "cloud_project_profile"))[0]
        await _commit(repository, user, "project_profile", "project-1", revision=row["revision"],
                      payload={"field_key": "plot_area", "new_value": "100.00"})
        assert await repository.edit_history(user=user) == history
        await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"],
                    revision=history["revision"])
        assert (await _state(repository, "cloud_project_profile"))[0]["plot_area"] == 200
    finally:
        await repository._pool.close()


async def _profile_conflict(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        await _commit(repository, user, "project_profile", "project-1",
                      payload={"field_key": "plot_area", "new_value": 100})
        other = user.model_copy(update={"user_id": "bob"})
        await _commit(repository, other, "project_profile", "project-1", revision=1,
                      payload={"field_key": "cost_owner", "new_value": "Bob"})
        before = await _state(repository, "cloud_project_profile")
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected, match="changed after your edit"):
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                        revision=history["revision"])
        assert await repository.edit_history(user=user) == history
        assert await _state(repository, "cloud_project_profile") == before
        assert len((await repository.edit_history(user=other))["undo"]) == 1
    finally:
        await repository._pool.close()


async def _column(repository, user, *, revision=0, **fields):
    return await _commit(repository, user, "custom_column", "project_info:custom_note", revision=revision,
                         payload={"view_key": "project_info", "column_key": "custom_note",
                                  "label": "现场说明", **fields})


async def _cell(repository, user, value, *, revision=0, metrics=False):
    view, row, column = (("metrics", "code-01-00-0000", "mx_benchmark") if metrics
                         else ("project_info", "project-1", "custom_note"))
    return await _commit(repository, user, "custom_cell_value", f"{view}:{row}:{column}", revision=revision,
                         payload={"view_key": view, "row_key": row, "column_key": column,
                                  "new_value": value, **({} if metrics else {"project_id": row})})


def test_custom_cells_share_history_across_views_and_keep_only_ten_steps(postgres_dsn):
    _run_async(_cell_cycles(postgres_dsn))


async def _cell_cycles(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        await _column(repository, user)
        await _cell(repository, user, "Check framing")
        await _cell(repository, user, "25.50", metrics=True)
        history = await repository.edit_history(user=user)
        assert len(history["undo"]) == 3  # Column creation and the two cell edits.
        assert "现场说明" in history["undo"][-1]["description"]["zh"]
        assert "Benchmark" in history["undo"][0]["description"]["en"]
        for _ in range(2):
            await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"],
                        revision=history["revision"])
            assert all(row["is_deleted"] for row in await _state(repository, "cloud_custom_cell_values"))
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"],
                        revision=history["revision"])
            assert {row["value"] for row in await _state(repository, "cloud_custom_cell_values")} == {"Check framing", "25.50"}
            history = await repository.edit_history(user=user)
        for value in range(10):
            row = (await _state(repository, "cloud_custom_cell_values", "view_key='project_info'"))[0]
            await _cell(repository, user, str(value), revision=row["revision"])
        history = await repository.edit_history(user=user)
        assert len(history["undo"]) == 10 and not history["redo"]
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"],
                    revision=history["revision"])
        assert (await _state(repository, "cloud_custom_cell_values", "view_key='project_info'"))[0]["value"] == "Check framing"
        history = await repository.edit_history(user=user)
        assert not history["undo"] and len(history["redo"]) == 10
    finally:
        await repository._pool.close()


@pytest.mark.parametrize("change", ["cell_aba", "column_aba", "column_deleted"])
def test_custom_cell_undo_rejects_changed_values_and_column_identity(postgres_dsn, change):
    _run_async(_cell_conflict(postgres_dsn, change))


async def _cell_conflict(dsn, change):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        other = user.model_copy(update={"user_id": "bob"})
        await _column(repository, other)
        await _cell(repository, user, "Shared note")
        if change == "cell_aba":
            await _cell(repository, other, "Changed", revision=1)
            await _cell(repository, other, "Shared note", revision=2)
        else:
            await _column(repository, other, revision=1, is_deleted=True)
            if change == "column_aba":
                await _column(repository, other, revision=2)
        before = await _state(repository, "cloud_custom_cell_values")
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected, match="changed after your edit"):
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                        revision=history["revision"])
        assert await repository.edit_history(user=user) == history
        assert await _state(repository, "cloud_custom_cell_values") == before
    finally:
        await repository._pool.close()


def test_profile_and_custom_cell_batch_uses_canonical_project_and_current_permission(postgres_dsn):
    _run_async(_project_batch(postgres_dsn))


async def _project_batch(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="editor", project_ids=["project-1"])
        await _column(repository, user.model_copy(update={"role": "super_admin", "user_id": "fixture"}))
        profile = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id="project-1",
                                       expected_revision=0, client_mutation_id=uuid.uuid4().hex,
                                       payload={"field_key": "floor_count", "new_value": 2})
        # Omitting the optional project claim must still bind permissions, jobs and
        # history to the project encoded in the canonical cell identity.
        cell = MutationDryRunRequest(operation="upsert", entity_type="custom_cell_value",
                                    entity_id="project_info:project-1:custom_note", expected_revision=0,
                                    client_mutation_id=uuid.uuid4().hex,
                                    payload={"new_value": "Checked"})
        result = await repository.commit_mutation_batch(
            MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[profile, cell]),
            user=user, operation_id="project-input-batch", diagnostics_id="test")
        history = result["history"]
        assert len(history["undo"]) == 1 and history["undo"][0]["edit_count"] == 2
        assert history["undo"][0]["project_ids"] == ["project-1"]
        denied = user.model_copy(update={"role": "guest"})
        with pytest.raises(MutationRejected):
            await _move(repository, denied, direction="undo", target=history["undo"][0]["action_id"],
                        revision=history["revision"])
        assert await repository.edit_history(user=user) == history
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                    revision=history["revision"])
        assert (await _state(repository, "cloud_project_profile"))[0]["is_deleted"] == 1
        assert (await _state(repository, "cloud_custom_cell_values"))[0]["is_deleted"] == 1
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected, match="project must match its row"):
            await _commit(repository, user, "custom_cell_value", "project_info:project-2:custom_note",
                          payload={"project_id": "project-1", "new_value": "Wrong project"})
        assert await repository.edit_history(user=user) == history
        assert len(await _state(repository, "cloud_custom_cell_values")) == 1
    finally:
        await repository._pool.close()
