"""Migrated row aliases never erase independent manual topology or overrides."""

import copy
import json

import pytest

from business_api.source_identity import record_id_for_key
from business_api.split_edit_inputs import retired_automatic_alias, superseded_legacy_automatic_rows


def _trees():
    source = {"source_key": "ramp", "record_key": "ramp:txn:current"}
    record_id = record_id_for_key(source["record_key"])
    old = []
    current = []
    for suffix, parent, level, order in (("L1", "", 1, 0), ("L3-0", "L1", 3, 1), ("L3-1", "L1", 3, 2)):
        row = {"row_id": "123-" + suffix, "record_id": record_id, "record_key": source["record_key"],
            "parent_row_id": "123-" + parent if parent else None, "level": level, "sort_order": order,
            "project_name": "Source Project", "cost_code": "01-00-0010 Original", "split_amount": 32.78,
            "is_user_modified": 0, "is_deleted": 0, "raw_json": None,
            "recognized_project_state": "confirmed", "recognized_cost_code_state": "confirmed"}
        old.append(row)
        current.append({**row, "row_id": f"{record_id}-" + suffix,
            "parent_row_id": f"{record_id}-" + parent if parent else None,
            "raw_json": json.dumps({"materialized_from": "flow_projection", **source, "output_revision": 11})})
    current[1].update(is_user_modified=1, recognized_cost_code_state="user", recognized_cost_code="01-00-0020")
    return source, old, current


def test_proven_legacy_component_is_superseded_without_mutating_inputs():
    source, old, current = _trees()
    rows = old + current
    before = copy.deepcopy(rows)
    assert superseded_legacy_automatic_rows(rows, [source]) == {row["row_id"] for row in old}
    assert rows == before


@pytest.mark.parametrize("change", [
    {"is_user_modified": 1}, {"is_deleted": 1}, {"recognized_project_state": "user"},
    {"recognized_cost_code_state": "user"}, {"raw_json": '{"custom":true}'},
    {"leaf_overrides_json": '{"remark":""}'}, {"leaf_overrides_json": '{"include_in_dynamic":"no"}'},
    {"leaf_overrides_json": "invalid"}, {"has_manual_contract_override": True},
    {"row_id": "123-L3-deadbeef"}, {"cost_code": "Different raw source"}, {"project_name": "Different source"},
    {"level": 2}, {"sort_order": 22},
])
def test_a_protected_legacy_child_preserves_its_entire_topology(change):
    source, old, current = _trees()
    old[2].update(change)
    assert superseded_legacy_automatic_rows(old + current, [source]) == set()


@pytest.mark.parametrize("change", [
    {"raw_json": None}, {"raw_json": '{"materialized_from":"flow_projection","record_key":"other"}'},
    {"parent_row_id": None}, {"record_id": 99}, {"record_key": "other"},
])
def test_incomplete_or_foreign_materialization_cannot_supersede_old_inputs(change):
    source, old, current = _trees()
    current[2].update(change)
    assert superseded_legacy_automatic_rows(old + current, [source]) == set()


def test_missing_counterpart_or_extra_manual_child_keeps_legacy_component():
    source, old, current = _trees()
    assert superseded_legacy_automatic_rows(old + current[:-1], [source]) == set()
    extra = {**old[2], "row_id": "manual-row", "is_user_modified": 1}
    assert superseded_legacy_automatic_rows(old + current + [extra], [source]) == set()


def test_different_sources_and_same_amount_siblings_are_never_coalesced():
    source, old, current = _trees()
    other = {**old[2], "row_id": "other-record-L1", "record_id": 44, "record_key": "other-source", "parent_row_id": None}
    assert superseded_legacy_automatic_rows(old + current + [other], [source]) == {row["row_id"] for row in old}
    assert superseded_legacy_automatic_rows(old, [source]) == set()


def test_deleting_materialized_counterpart_never_revives_its_old_alias():
    source, old, current = _trees()
    current[1]["is_deleted"] = 1
    assert superseded_legacy_automatic_rows(old + current, [source]) == {row["row_id"] for row in old}


def test_new_current_manual_child_is_preserved_when_old_component_is_retired():
    source, old, current = _trees()
    extra = {**current[2], "row_id": "manual-new-child", "is_user_modified": 1, "raw_json": None}
    assert superseded_legacy_automatic_rows(old + current + [extra], [source]) == {row["row_id"] for row in old}


@pytest.mark.parametrize("change", [{}, {"record_key": "other"}, {"row_id": "other"},
    {"output_revision": 0}, {"materialized_from": "other"}, {"source_key": ""}])
def test_only_bound_system_retirement_is_distinguished_from_user_deletion(change):
    source, old, current = _trees()
    marker = {**json.loads(current[1]["raw_json"]), "row_id": current[1]["row_id"]}
    row = {**old[1], "is_deleted": 1, "raw_json": json.dumps({"superseded_by_projection": {**marker, **change}})}
    assert retired_automatic_alias(row) is (not change)
    assert not retired_automatic_alias({**row, "is_user_modified": 1})
    assert not retired_automatic_alias({**row, "raw_json": '{"superseded_by_projection":{}}'})
    assert not retired_automatic_alias({**row, "leaf_overrides_json": '{"remark":""}'})
