"""Budget sheet history stores cell deltas, with version and source protection."""

import json
from copy import deepcopy

import pytest

from business_api.budget_input_delta import budget_input_delta, restore_budget_inputs
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_budget_tab_history_postgres import _seed_budget
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit
from tests.test_project_budget_workbook import _sample_version
from tests.test_project_input_history_postgres import _state

postgres_dsn = _postgres_dsn


def test_budget_cell_delta_is_small_and_restores_inserted_rows_and_null_presence():
    before = {"snapshot": {"values": [[index, "unchanged"] for index in range(10_000)]},
              "recognized": {"5": {"code": None}}}
    after = deepcopy(before)
    after["snapshot"]["values"][5000][1] = "Edited cell"
    changes = budget_input_delta(before, after)
    assert len(json.dumps(changes)) < 300
    assert restore_budget_inputs(after, changes, side="before") == before
    assert restore_budget_inputs(before, changes, side="after") == after
    after["snapshot"]["values"].insert(7000, ["inserted", "row"])
    after["recognized"] = {"5": {"description": "User note"}}
    changes = budget_input_delta(before, after)
    assert len(json.dumps(changes)) < 1000
    assert restore_budget_inputs(after, changes, side="before") == before
    assert restore_budget_inputs(before, changes, side="after") == after
    modified = deepcopy(after)
    modified["recognized"]["5"]["description"] = "Other user's note"
    with pytest.raises(MutationRejected, match="changed after your edit"):
        restore_budget_inputs(modified, changes, side="before")
    after["snapshot"]["values"].insert(2, ["second", "insertion"])
    del after["snapshot"]["values"][9000:9003]
    after["snapshot"]["values"][9500][1] = "Later edit"
    changes = budget_input_delta(before, after)
    assert len(json.dumps(changes)) < 2000
    assert restore_budget_inputs(after, changes, side="before") == before
    assert restore_budget_inputs(before, changes, side="after") == after


async def _save(repository, user, *, operation="update_current", payload=None):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select revision from business_revisions where entity_key='project_budget_version:project-1'")
            revision = (await cur.fetchone())["revision"]
    return await _commit(repository, user, "project_budget_version", "project-1", revision=revision, operation=operation, payload=payload)


def _edited(amount):
    version = _sample_version()
    version["snapshot"]["values"][1][3] = str(amount - 2000)
    version["snapshot"]["values"][3][3] = str(amount)
    return {"snapshot": version["snapshot"], "recognized": version["recognized"],
            "column_label_map": version["column_label_map"], "summary_row_index": 3,
            "summary_row_manual": True, "header_row_number": 1, "budget_amount": amount}


def test_budget_cell_tab_history_continues_and_equal_sheet_save_keeps_redo(postgres_dsn):
    _run_async(_budget_cycles(postgres_dsn))


async def _budget_cycles(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed_budget(repository, user)
    original = (await _state(repository, "cloud_project_budget_versions"))[0]
    await _save(repository, user, payload=_edited(3500))
    await _save(repository, user, payload=_edited(4000))
    await _save(repository, user, operation="soft_delete")
    await _save(repository, user, operation="restore")
    history = await repository.edit_history(user=user)
    assert len(history["undo"]) == 4
    assert "D2: 1500 → 2000" in history["undo"][2]["description"]["zh"]
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select actions from business_edit_history where user_id='alice'")
            actions = (await cur.fetchone())["actions"]
            edit = actions[0]
            assert "snapshot" not in edit["commands"][0]["payload"]
            assert len(json.dumps(edit["effects"][0]["budget_delta"])) < 1000
    for _ in range(2):
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        current = (await _state(repository, "cloud_project_budget_versions"))[0]
        for field in ("snapshot_json", "recognized_json", "column_label_map_json", "budget_amount", "raw_json", "original_columns_json"):
            assert current[field] == original[field]
        history = await repository.edit_history(user=user)
        # Same-value save may advance OCC but must not clear or strand redo.
        values = {key: json.loads(current[column]) for key, column in (
            ("snapshot", "snapshot_json"), ("recognized", "recognized_json"), ("column_label_map", "column_label_map_json"))}
        values.update({key: current[key] for key in ("budget_amount", "header_row_number", "summary_row_index", "summary_row_manual")})
        await _save(repository, user, payload=values)
        assert await repository.edit_history(user=user) == history
        await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
        current = (await _state(repository, "cloud_project_budget_versions"))[0]
        assert current["budget_amount"] == 4000 and current["raw_json"] == original["raw_json"]
        assert json.loads(current["snapshot_json"])["values"][1][3] == "2000"
        assert not (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
        history = await repository.edit_history(user=user)
    await repository._pool.close()


@pytest.mark.parametrize("change", ["aba", "new_version"])
def test_budget_content_history_rejects_other_writer_or_new_import(postgres_dsn, change):
    _run_async(_budget_conflict(postgres_dsn, change))


async def _budget_conflict(dsn, change):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    other = user.model_copy(update={"user_id": "bob"})
    await _seed_budget(repository, user)
    await _save(repository, user, payload=_edited(3500))
    if change == "aba":
        await _save(repository, other, payload=_edited(4000))
        await _save(repository, other, payload=_edited(3500))
    else:
        await _save(repository, other, operation="upsert", payload={"version": _sample_version("v2", amount=9000)})
    history = await repository.edit_history(user=user)
    before = await _state(repository, "cloud_project_budget_versions")
    with pytest.raises(MutationRejected, match="changed after your edit") as conflict:
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    assert conflict.value.status_code == 409
    assert conflict.value.code == "edit_history_conflict"
    assert await repository.edit_history(user=user) == history
    assert await _state(repository, "cloud_project_budget_versions") == before
    await repository._pool.close()


@pytest.mark.parametrize("tab_batch", [False, True])
def test_net_zero_budget_batch_preserves_related_history(postgres_dsn, tab_batch):
    _run_async(_net_zero_budget(postgres_dsn, tab_batch))


async def _net_zero_budget(dsn, tab_batch):
    import uuid

    from business_api.models import MutationDryRunRequest
    from tests.test_mutation_batch_postgres import _batch

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed_budget(repository, user)
    original = (await _state(repository, "cloud_project_budget_versions"))[0]
    await _save(repository, user, payload=_edited(3500))
    await _save(repository, user, operation="soft_delete")
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    history = await repository.edit_history(user=user)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select revision from business_revisions where entity_key='project_budget_version:project-1'")
            revision = (await cur.fetchone())["revision"]
    pairs = [("soft_delete", {}), ("restore", {})] if tab_batch else [("update_current", _edited(value)) for value in (4500, 3500)]
    commands = [MutationDryRunRequest(operation=operation, entity_type="project_budget_version", entity_id="project-1",
        expected_revision=revision, client_mutation_id=uuid.uuid4().hex, payload=payload) for operation, payload in pairs]
    _, result = await _batch(repository, user, commands)
    assert result["history"] == history
    await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
    assert (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
    assert not (await _state(repository, "cloud_project_budget_tabs"))[0]["is_deleted"]
    assert (await _state(repository, "cloud_project_budget_versions"))[0]["snapshot_json"] == original["snapshot_json"]
    await repository._pool.close()


@pytest.mark.parametrize("change_empty_inputs", [False, True])
def test_budget_history_preserves_legacy_null_blank_and_json_null(postgres_dsn, change_empty_inputs):
    _run_async(_nullable_budget(postgres_dsn, change_empty_inputs))


async def _nullable_budget(dsn, change_empty_inputs):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed_budget(repository, user)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_budget_versions set header_row_number=null,recognized_json=null,"
                              "column_label_map_json='  ',snapshot_json='null',revision=revision+1")
            await cur.execute("update business_revisions set revision=revision+1 where entity_key='project_budget_version:project-1'")
    before = (await _state(repository, "cloud_project_budget_versions"))[0]
    await _save(repository, user, payload=_edited(4500) if change_empty_inputs else {"budget_amount": 4500})
    after = (await _state(repository, "cloud_project_budget_versions"))[0]
    fields = ("budget_amount", "header_row_number", "recognized_json", "column_label_map_json", "snapshot_json", "raw_json")
    for _ in range(2):
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        current = (await _state(repository, "cloud_project_budget_versions"))[0]
        assert {key: current[key] for key in fields} == {key: before[key] for key in fields}
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
        current = (await _state(repository, "cloud_project_budget_versions"))[0]
        assert {key: current[key] for key in fields} == {key: after[key] for key in fields}
    await repository._pool.close()


def test_budget_delta_capacity_stops_before_scanning_remaining_changes(monkeypatch):
    from types import SimpleNamespace

    from business_api import budget_input_delta as delta

    monkeypatch.setattr(delta, "MAX_BUDGET_DELTA_EDITS", 2)
    encoded = []
    class MeasuredEncoder(json.JSONEncoder):
        def iterencode(self, value, *args, **kwargs):
            encoded.append(value)
            return super().iterencode(value, *args, **kwargs)

    monkeypatch.setattr(delta, "json", SimpleNamespace(JSONEncoder=MeasuredEncoder, dumps=json.dumps))
    with pytest.raises(MutationRejected, match="changed-cell count"):
        delta.budget_input_delta({str(index): index for index in range(75_000)}, {})
    assert len(encoded) == 2
    monkeypatch.setattr(delta, "MAX_BUDGET_DELTA_BYTES", 128)
    with pytest.raises(MutationRejected, match="history change size"):
        delta.budget_input_delta(["first"], ["first", "large inserted row" * 1000])


def test_budget_capacity_rejection_rolls_back_inputs_and_keeps_redo(postgres_dsn, monkeypatch):
    _run_async(_capacity_budget(postgres_dsn, monkeypatch))


async def _capacity_budget(dsn, monkeypatch):
    from business_api import budget_input_delta as delta

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed_budget(repository, user)
    await _save(repository, user, payload={"budget_amount": 4500})
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
    history = await repository.edit_history(user=user)
    before = await _state(repository, "cloud_project_budget_versions")
    monkeypatch.setattr(delta, "MAX_BUDGET_DELTA_EDITS", 2)
    with pytest.raises(MutationRejected, match="changed-cell count"):
        await _save(repository, user, payload=_edited(6000))
    assert await repository.edit_history(user=user) == history
    assert await _state(repository, "cloud_project_budget_versions") == before
    await repository._pool.close()
