"""Real projection boundary for the isolated single-pair maintenance plan.

The planner is applied to copied input dictionaries only. These tests exercise
the actual automatic/manual projection helpers and do not connect to a DB.
"""

from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from business_api import split_edit_inputs
from business_api.flow_leaf_projection import (
    _automatic_projection_rows,
    _deleted_manual_row_ids,
    _manual_projection_rows,
    _merge_manual_projection_rows,
    _pack_manual_projection_rows,
)
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine, SplitRow


@pytest.fixture(autouse=True)
def automatic_amount_mode(monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")


def _fixture():
    source = {
        "source_key": "speed_lark", "record_key": "single-pair-projection",
        "source_batch_id": "original-batch", "sw_project_addr": "Source project",
        "desc_project": "Source project", "sw_cost_code": "01-00-0000 | General Conditions",
        "desc_cost_code": "01-00-0000 | General Conditions", "amount": "100",
        "flow_split_amount": "100", "sw_split_amount": "100",
    }
    old_root = SplitRow("1-L1", 1, None, 1, 0, project_name="Source project",
                        cost_code=source["sw_cost_code"], split_amount=100,
                        split_basis="automatic")
    anchor = SplitRow("1-L3-0", 1, "1-L1", 3, 1, project_name="Source project",
                     cost_code="01-00-0000", split_amount=50, split_basis="automatic",
                     recognized_project_id="source-project", recognized_project_state="confirmed",
                     recognized_project_name="Source project", recognized_cost_code="01-00-0000",
                     recognized_cost_code_state="confirmed", recognized_cost_code_desc="General Conditions")
    previous = [old_root, anchor, replace(anchor, row_id="1-L3-1", sort_order=2,
                                          cost_code="General Conditions")]
    persisted = [dict(asdict(row), org_id="local", record_key=source["record_key"],
                      revision=7, is_deleted=0, deleted_at=None,
                      raw_json={"materialized_from": "flow_projection", "source_key": source["source_key"],
                                "record_key": source["record_key"], "output_revision": 7},
                      has_manual_contract_override=False,
                      leaf_overrides_json={"__amount_origin_v1": "auto"} if row.level == 3 else {})
                 for row in previous]
    for row in persisted[1:]:
        row.update(recognized_project_id="manual-project", recognized_project_state="user",
                   recognized_project_name="Manual project", is_user_modified=1)
    return source, persisted, previous, _automatic_tree(source)


def _automatic_tree(source):
    engine = SplitEngine(ProjectIndex([Project("source-project", "Source project")]),
                         CostCodeIndex([CostCodeEntry("01-00-0000", "General Conditions")]))
    record = Record(record_id=1, excel_row=2, raw=dict(source), effective=dict(source))
    return engine.auto_split(record)


def _apply_plan(persisted, plan):
    after = deepcopy(persisted)
    by_id = {row["row_id"]: row for row in after}
    for item in plan["updates"] + plan["retirements"]:
        row = by_id[item["row_id"]]
        assert row["revision"] == item["revision"]
        row.update(deepcopy(item["changes"]))
        row["revision"] += 1
    return after


def _project(source, persisted, automatic):
    manual = _manual_projection_rows(source, record_id=1, manual_rows=persisted, output_revision=8)
    generated = _automatic_projection_rows(source, automatic, output_revision=8, project_identities={})
    return _merge_manual_projection_rows(generated, manual,
                                          deleted_row_ids=_deleted_manual_row_ids(persisted))


def _promote():
    source, persisted, previous, replacement = _fixture()
    before = deepcopy(persisted)
    plan = split_edit_inputs.source_code_display_repair_plan(persisted, previous, replacement)
    assert persisted == before, "planner must not mutate its supplied before-images"
    return source, before, previous, replacement, plan, _apply_plan(persisted, plan)


def test_promoted_root_stays_amount_bearing_after_both_old_leaves_are_tombstoned():
    source, before, _previous, replacement, _plan, after = _promote()
    result = _project(source, after, replacement)
    assert len(result) == 1
    root = result[0]
    assert (root.row_id, root.level, root.parent_row_id, root.is_leaf) == ("1-L1", 0, None, True)
    assert root.split_amount == 100
    assert root.recognized_cost_code == "01-00-0000"
    assert root.recognized_project_id == "manual-project"
    assert root.recognized_project_state == "user"
    assert root.recognized_project_name == "Manual project"
    assert root.is_user_modified and root.amount_origin == "auto"
    assert all(row["is_deleted"] == 1 and row["parent_row_id"] is None for row in after[1:])
    assert all(after[0]["raw_json"][key] == value for key, value in before[0]["raw_json"].items())
    assert after[0]["raw_json"]["single_pair_repair_v1"] == {
        "project_tokens": ["Source project"],
        "code_tokens": ["01-00-0000", "General Conditions"], "amount_slots": 1}
    assert [row["raw_json"] for row in before[1:]] == [row["raw_json"] for row in after[1:]]
    assert source["amount"] == source["flow_split_amount"] == "100"


def test_future_source_amount_refreshes_promoted_root_but_keeps_manual_project():
    source, _before, _previous, _replacement, _plan, after = _promote()
    updated_source = dict(source, amount="137.25", flow_split_amount="137.25",
                          sw_split_amount="137.25", source_batch_id="next-batch")
    result = _project(updated_source, after, _automatic_tree(updated_source))
    assert len(result) == 1
    root = result[0]
    assert root.is_leaf and root.split_amount == 137.25
    assert (root.recognized_project_id, root.recognized_project_state, root.recognized_project_name) == (
        "manual-project", "user", "Manual project")
    assert root.amount_origin == "auto"
    assert after[0]["split_amount"] == 100, "test must prove an automatic refresh, not rewrite manual inputs"


def test_guarded_inverse_before_images_restore_two_leaves_and_their_parentage():
    source, before, previous, _replacement, plan, after = _promote()
    # Replay the exact inverse of the planned fields only, keeping revisions
    # monotonic. Transaction/OCC/audit behavior belongs to the PG lane.
    restored = deepcopy(after)
    originals = {row["row_id"]: row for row in before}
    by_id = {row["row_id"]: row for row in restored}
    for item in plan["updates"] + plan["retirements"]:
        row = by_id[item["row_id"]]
        for field in item["changes"]:
            row[field] = deepcopy(originals[row["row_id"]][field])
        row["revision"] += 1
    result = _project(source, restored, previous)
    leaves = [row for row in result if row.is_leaf]
    assert [(row.row_id, row.parent_row_id, row.level, row.split_amount) for row in leaves] == [
        ("1-L3-0", "1-L1", 3, 50), ("1-L3-1", "1-L1", 3, 50)]
    assert sum(row.split_amount for row in leaves) == 100
    assert result[0].row_id == "1-L1" and result[0].level == 1 and not result[0].is_leaf
    assert all(row.recognized_project_id == "manual-project" for row in leaves)
    assert all(row["revision"] > originals[row["row_id"]]["revision"] for row in restored)


def test_ordinary_delete_last_children_keeps_group_empty_instead_of_resurrecting_total():
    source, persisted, previous, _replacement = _fixture()
    for row in persisted[1:]:
        row["is_deleted"] = 1
    result = _project(source, persisted, previous)
    assert len(result) == 1
    assert result[0].row_id == "1-L1" and not result[0].is_leaf
    assert sum(row.split_amount for row in result if row.is_leaf) == 0


@pytest.mark.parametrize("amounts", ["60|40", "60|40|25"])
def test_future_multi_entry_source_requires_explicit_review_instead_of_silent_suppression(amounts):
    source, _before, _previous, _replacement, _plan, after = _promote()
    entries = amounts.split("|")
    total = sum(float(value) for value in entries)
    updated_source = dict(source, sw_cost_code="|".join(["01-00-0000"] * len(entries)),
                          flow_split_amount=amounts, amount=str(total), source_batch_id="new-entry-batch")
    automatic = _automatic_tree(updated_source)
    assert len([row for row in automatic if row.level == 3]) == len(entries)
    published = _project(updated_source, after, automatic)
    assert len(published) == 1, "no automatic sibling may mix into the quarantined total"
    root = published[0]
    assert root.is_leaf and root.level == 0 and root.split_amount == total
    assert root.recognized_project_id == "manual-project" and root.recognized_project_state == "user"
    assert root.recognized_cost_code == ""
    assert {"split_amount_mapping_unresolved", "single_pair_source_shape_changed"} <= set(root.warning_flags)


@pytest.mark.parametrize("updates", [
    {"sw_project_addr": "Changed source project"},
    {"sw_cost_code": "02-00-0000 | Site"},
    {"flow_split_amount": ""}, {"flow_split_amount": "NaN"},
    {"flow_split_amount": "100||0"}, {"flow_split_amount": "Infinity"},
])
def test_only_marked_shape_drift_is_quarantined(updates):
    source, _before, _previous, _replacement, _plan, after = _promote()
    updated = dict(source, **updates)
    published = _project(updated, after, _automatic_tree(updated))
    assert len(published) == 1 and published[0].is_leaf
    assert published[0].split_amount == 100
    assert published[0].recognized_cost_code == ""
    assert "single_pair_source_shape_changed" in published[0].warning_flags


def test_historical_unmarked_rows_never_receive_migration_shape_guard():
    source, _before, _previous, _replacement, _plan, after = _promote()
    after[0]["raw_json"].pop("single_pair_repair_v1")
    updated = dict(source, sw_cost_code="01-00-0000|01-00-0000", flow_split_amount="60|40")
    result = _project(updated, after, _automatic_tree(updated))
    assert all("single_pair_source_shape_changed" not in row.warning_flags for row in result)


@pytest.mark.parametrize("manual_field", ["amount", "code", "remark"])
def test_later_explicit_manual_fields_are_not_replaced_by_quarantine(manual_field):
    source, _before, _previous, _replacement, _plan, after = _promote()
    if manual_field == "amount":
        after[0].update(split_amount=73, leaf_overrides_json={"__amount_origin_v1": "manual"})
    elif manual_field == "code":
        after[0].update(recognized_cost_code="02-00-0000", recognized_cost_code_state="manual_override",
                        recognized_cost_code_desc="Manual code")
    else:
        after[0]["leaf_overrides_json"]["remark"] = "Retain manual note"
    original = deepcopy(after)
    updated = dict(source, sw_cost_code="01-00-0000|01-00-0000", flow_split_amount="60|40")
    result = _project(updated, after, _automatic_tree(updated))
    assert after == original
    assert all("single_pair_source_shape_changed" not in row.warning_flags for row in result)
    if manual_field == "amount":
        assert result[0].split_amount == 73
    elif manual_field == "code":
        assert (result[0].recognized_cost_code, result[0].recognized_cost_code_state) == (
            "02-00-0000", "manual_override")


def test_later_manual_child_keeps_its_own_amount_and_topology():
    source, _before, _previous, _replacement, _plan, after = _promote()
    child = dict(after[1], row_id="1-manual-child", parent_row_id="1-L1", level=3,
                 is_deleted=0, split_amount=73, raw_json={}, sort_order=3,
                 leaf_overrides_json={"__amount_origin_v1": "manual"})
    after.append(child)
    original = deepcopy(after)
    updated = dict(source, sw_cost_code="01-00-0000|01-00-0000", flow_split_amount="60|40")
    result = _project(updated, after, _automatic_tree(updated))
    assert after == original
    manual = next(row for row in result if row.row_id == "1-manual-child")
    assert manual.is_leaf and manual.split_amount == 73 and manual.parent_row_id == "1-L1"
    assert all("single_pair_source_shape_changed" not in row.warning_flags for row in result)


def test_manual_project_clear_is_retained_but_automatic_project_is_not_guessed():
    source, _before, _previous, _replacement, _plan, after = _promote()
    updated = dict(source, sw_project_addr="New source project")
    for state in ("user", "confirmed"):
        case = deepcopy(after)
        case[0].update(recognized_project_id="", recognized_project_name="", recognized_project_state=state)
        result = _project(updated, case, _automatic_tree(updated))
        assert result[0].recognized_project_id == ""
        assert result[0].recognized_project_state == ("user" if state == "user" else "ambiguous")
        assert "single_pair_source_shape_changed" in result[0].warning_flags


def test_unavailable_source_total_fails_visibly_without_inventing_an_amount():
    source, _before, _previous, replacement, _plan, after = _promote()
    updated = dict(source, sw_project_addr="New source project", amount="NaN")
    with pytest.raises(ValueError, match="single_pair_repair_source_total_invalid"):
        _project(updated, after, replacement)


def test_worker_packing_preserves_marker_and_later_contract_protection():
    source, _before, _previous, _replacement, _plan, after = _promote()
    updated = dict(source, sw_cost_code="01-00-0000|01-00-0000", flow_split_amount="60|40")
    automatic = _automatic_tree(updated)
    result = _project(updated, _pack_manual_projection_rows(after), automatic)
    assert len(result) == 1 and "single_pair_source_shape_changed" in result[0].warning_flags
    after[0]["has_manual_contract_override"] = True
    protected = _project(updated, _pack_manual_projection_rows(after), automatic)
    assert all("single_pair_source_shape_changed" not in row.warning_flags for row in protected)


def test_disabled_amount_mode_keeps_legacy_manual_money_even_with_stored_auto_tag(monkeypatch):
    source, _before, _previous, _replacement, _plan, after = _promote()
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
    updated = dict(source, sw_cost_code="01-00-0000|01-00-0000", flow_split_amount="75|50", amount="125")
    result = _project(updated, _pack_manual_projection_rows(after), _automatic_tree(updated))
    assert len(result) == 1 and result[0].split_amount == 100
    assert result[0].amount_origin == "legacy_unknown"
    assert "single_pair_source_shape_changed" not in result[0].warning_flags
