from copy import deepcopy

import pytest

from business_api.edit_history import EditHistory
from business_api.repository import MutationRejected


def _edit(identity, before, after, revision):
    return {"action_id": identity, "description": {"zh": f"金额 {before} → {after}"},
            "project_ids": ["p1"], "created_at": "2026-09-06", "edit_count": 1,
            "effects": [{"target": ["cost", "row-1", "amount"], "before": before,
                         "after": after, "before_revision": revision - 1,
                         "after_revision": revision, "guard_revision": revision}]}


def test_twelve_edits_keep_ten_without_refilling_older_audit_entries():
    history = EditHistory()
    for i in range(12):
        history.append(_edit(str(i), i, i + 1, i + 1))
    assert [item["action_id"] for item in history.public()["undo"]] == [str(i) for i in range(11, 1, -1)]
    selected = history.selected(direction="undo", target_action_id="2", expected_revision=12)
    history.finish_move(selected, direction="undo")
    assert not history.public()["undo"]
    assert len(history.public()["redo"]) == 10
    with pytest.raises(MutationRejected, match="outside"):
        history.selected(direction="undo", target_action_id="1", expected_revision=13)


def test_menu_selects_cumulative_range_and_new_success_replaces_only_redo_branch():
    history = EditHistory()
    for i in range(4):
        history.append(_edit(str(i), i, i + 1, i + 1))
    indices = history.selected(direction="undo", target_action_id="2", expected_revision=4)
    assert indices == (3, 2)
    history.finish_move(indices, direction="undo")
    before_noop = deepcopy(history.public())
    assert not history.append({"effects": []})
    assert history.public() == before_noop
    assert history.selected(direction="redo", target_action_id="3", expected_revision=5) == (2, 3)
    history.append(_edit("new", 2, 9, 7))
    assert not history.public()["redo"]
    assert [item["action_id"] for item in history.public()["undo"]] == ["new", "1", "0"]


def test_guard_rebase_bridges_own_restoration_but_never_equal_value_aba():
    history = EditHistory()
    history.append(_edit("first", "A", "B", 1))
    history.append(_edit("second", "B", "C", 2))
    # Undoing C restores the exact B boundary, with a new monotonically
    # increasing physical revision. The earlier action can now be undone.
    history.rebase_guard(target=["cost", "row-1", "amount"], previous_revision=1,
                         revision=3, state="B")
    assert history.actions[0]["effects"][0]["guard_revision"] == 3
    # Another writer changed B -> D -> B at revisions 4 and 5. Even though the
    # value equals B, it cannot advance our guard through that writer's history.
    history.rebase_guard(target=["cost", "row-1", "amount"], previous_revision=5,
                         revision=6, state="B")
    assert history.actions[0]["effects"][0]["guard_revision"] == 3


def test_other_device_cannot_select_an_old_index_after_history_changes():
    history = EditHistory()
    history.append(_edit("first", "A", "B", 1))
    history.append(_edit("second", "B", "C", 2))
    with pytest.raises(MutationRejected) as error:
        history.selected(direction="undo", target_action_id="first", expected_revision=1)
    assert error.value.code == "edit_history_stale"
    snapshot = EditHistory.from_record({"revision": history.revision, "cursor": history.cursor,
                                        "actions": history.actions})
    snapshot.actions.clear()
    assert len(history.actions) == 2


def test_oversized_action_is_rejected_before_copy_or_redo_discard(monkeypatch):
    from business_api import edit_history

    history = EditHistory()
    history.append(_edit("first", "A", "B", 1))
    history.cursor = 0
    before = history.public()

    def forbidden_copy(_):
        raise AssertionError("oversized action must be rejected before copying")

    with monkeypatch.context() as patch:
        patch.setattr(edit_history, "MAX_ACTION_BYTES", 128)
        patch.setattr(edit_history, "deepcopy", forbidden_copy)
        with pytest.raises(MutationRejected) as error:
            history.append(_edit("large", "A", "中" * 128, 2))
        assert error.value.code == "edit_history_capacity"
    assert history.public() == before


@pytest.mark.parametrize("capacity", ["effects", "bytes"])
def test_pending_batch_capacity_accumulates_without_retaining_rejected_action(monkeypatch, capacity):
    from business_api import edit_history

    action = _edit("first", "A", "B", 1)
    size = edit_history.action_size(action)[1]
    if capacity == "effects":
        monkeypatch.setattr(edit_history, "MAX_ACTION_EFFECTS", 1)
    else:
        monkeypatch.setattr(edit_history, "MAX_ACTION_BYTES", size * 2 - 1)
    pending = edit_history.PendingActions()
    pending.append(action)
    with pytest.raises(MutationRejected) as error:
        pending.append(action)
    assert error.value.code == "edit_history_capacity"
    assert pending == [action] and pending.effects_used == 1 and pending.bytes_used == size


def _budget_history_target(version_id):
    from business_api.budget_edit_history import budget_update_target
    from business_api.models import MutationDryRunRequest

    target = budget_update_target(MutationDryRunRequest(
        operation="update_current", entity_type="project_budget_version", entity_id="project-1",
        client_mutation_id="budget-history", payload={"project_id": "project-1"},
    ))
    target["keys"]["version_id"] = version_id
    return target


@pytest.mark.parametrize(("current_version", "recorded_version"), [("v2", "v1"), ("v1", "v2")])
def test_budget_history_version_drift_is_rejected_as_external_conflict(current_version, recorded_version):
    from business_api.edit_history_effects import recorded_effect_targets

    expected = [_budget_history_target(current_version)]
    assert recorded_effect_targets(expected, [{"target": deepcopy(expected[0])}]) == expected
    effects = [{"target": _budget_history_target(recorded_version)}]
    original = deepcopy((expected, effects))
    with pytest.raises(MutationRejected, match="changed after your edit") as conflict:
        recorded_effect_targets(expected, effects)
    assert conflict.value.status_code == 409
    assert conflict.value.code == "edit_history_conflict"
    assert (expected, effects) == original


@pytest.mark.parametrize("change", [
    "project", "table", "fields", "value_field", "missing_version", "extra_key", "missing_project",
    "extra_descriptor", "empty_version", "nonstring_version", "nonmapping_keys", "nonmapping_target",
    "extra_target",
])
def test_budget_history_version_drift_never_accepts_foreign_or_malformed_targets(change):
    from business_api.edit_history_effects import recorded_effect_targets

    target = _budget_history_target("v1")
    if change == "project":
        target["keys"]["project_id"] = "foreign"
    elif change == "table":
        target["table"] = "cloud_project_master"
    elif change == "fields":
        target["fields"] = ["budget_amount"]
    elif change == "value_field":
        target["value_field"] = "snapshot_json"
    elif change == "missing_version":
        del target["keys"]["version_id"]
    elif change == "extra_key":
        target["keys"]["org_id"] = "foreign"
    elif change == "missing_project":
        del target["keys"]["project_id"]
    elif change == "extra_descriptor":
        target["allocation_input_guard"] = True
    elif change == "empty_version":
        target["keys"]["version_id"] = ""
    elif change == "nonstring_version":
        target["keys"]["version_id"] = 1
    elif change == "nonmapping_keys":
        target["keys"] = []
    elif change == "nonmapping_target":
        target = None
    effects = [{"target": target}]
    if change == "extra_target":
        effects.append(deepcopy(effects[0]))
    with pytest.raises(MutationRejected) as rejected:
        recorded_effect_targets([_budget_history_target("v2")], effects)
    assert rejected.value.status_code == 409
    assert rejected.value.code == "edit_history_rules_changed"
