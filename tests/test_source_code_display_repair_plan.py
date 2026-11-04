"""Safety contract for the narrowly scoped code/display-token history repair."""

from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from business_api.repository import MutationRejected
from business_api.split_edit_inputs import source_code_display_repair_plan
from costflow.split_engine import SplitRow


def history(*, repeated_code=False):
    codes = ["01-00-0000", "01-00-0000" if repeated_code else "02-00-0000"]
    descriptions = ["General Conditions", "General Conditions" if repeated_code else "Site"]
    root = SplitRow("1-L1", 1, None, 1, 0, split_amount=100, split_basis="automatic")
    previous, replacement = [root], [replace(root)]
    for position, (code, description, amount) in enumerate(zip(codes, descriptions, (40, 60), strict=True)):
        anchor = SplitRow(f"1-L3-{position * 2}", 1, root.row_id, 3, position * 2,
                          project_name="Source project", cost_code=code, split_amount=25,
                          split_basis="automatic", recognized_cost_code=code,
                          recognized_cost_code_state="confirmed")
        previous.extend([anchor, replace(anchor, row_id=f"1-L3-{position * 2 + 1}",
                                         sort_order=position * 2 + 1, cost_code=description)])
        replacement.append(replace(anchor, cost_code=f"{code} | {description}", split_amount=amount))
    persisted = [dict(asdict(row), revision=7, is_deleted=0,
                      raw_json={"materialized_from": "flow_projection"},
                      has_manual_contract_override=False,
                      leaf_overrides_json={"__amount_origin_v1": "auto"} if row.level == 3 else {})
                 for row in previous]
    return persisted, previous, replacement


@pytest.mark.parametrize("value", [None, True, 0, "false"])
def test_repair_requires_boolean_absence_of_contract_assignment(value):
    persisted, previous, replacement = history()
    persisted[2]["has_manual_contract_override"] = value
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(persisted, previous, replacement)


def test_repair_rejects_missing_contract_assignment_probe():
    persisted, previous, replacement = history()
    del persisted[2]["has_manual_contract_override"]
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(persisted, previous, replacement)


@pytest.mark.parametrize("revision", [True, -1, None])
def test_repair_requires_valid_root_revision(revision):
    persisted, previous, replacement = history()
    persisted[0]["revision"] = revision
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(persisted, previous, replacement)


@pytest.mark.parametrize("overrides", [
    {}, {"__amount_origin_v1": "manual"}, {"__amount_origin_v1": "legacy_unknown"},
    {"__amount_origin_v1": "auto", "remark": ""},
    {"__amount_origin_v1": "auto", "include_in_dynamic": False},
    {"__amount_origin_v1": "auto", "recognized_vendor_name": "Vendor"},
])
def test_repair_preserves_unknown_amount_and_every_explicit_leaf_override(overrides):
    persisted, previous, replacement = history()
    persisted[2]["leaf_overrides_json"] = overrides
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(persisted, previous, replacement)


@pytest.mark.parametrize("state", ["user", "manual_override"])
def test_repair_preserves_explicit_cost_code_override(state):
    persisted, previous, replacement = history()
    persisted[2]["recognized_cost_code_state"] = state
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(persisted, previous, replacement)


def test_repair_keeps_legitimate_repeated_codes_and_manual_project():
    persisted, previous, replacement = history(repeated_code=True)
    for row in persisted[1:]:
        row.update(recognized_project_id="manual-project", recognized_project_name="Manual project",
                   recognized_project_state="user", is_user_modified=1)
    before = deepcopy(persisted)
    plan = source_code_display_repair_plan(persisted, previous, replacement)
    assert [entry["row_id"] for entry in plan["updates"]] == ["1-L3-0", "1-L3-2"]
    assert [entry["changes"]["split_amount"] for entry in plan["updates"]] == [40, 60]
    assert [entry["changes"]["recognized_cost_code"] for entry in plan["updates"]] == ["01-00-0000"] * 2
    assert all(not key.startswith("recognized_project")
               for entry in plan["updates"] for key in entry["changes"])
    assert persisted == before


@pytest.mark.parametrize("state", ["user", "manual_override"])
@pytest.mark.parametrize("manual_code", ["02-00-0000", ""])
def test_history_reprojection_keeps_both_manual_code_states_and_explicit_clear(state, manual_code):
    from business_api.flow_leaf_projection import (
        FlowLeafProjectionRow,
        _merge_manual_projection_rows,
    )

    automatic = FlowLeafProjectionRow(
        org_id="local", source_key="speed_lark", record_key="fixture", record_id=1,
        row_id="1-L3-0", parent_row_id=None, level=3, sort_order=0, is_leaf=True,
        project_name="Project", cost_code="01-00-0000", recognized_project_id="project",
        recognized_project_state="confirmed", recognized_project_name="Project",
        recognized_cost_code="01-00-0000", recognized_cost_code_state="confirmed",
        recognized_cost_code_desc="Automatic description", split_amount=40,
        split_basis="source", warning_flags=(), is_user_modified=False,
        source_batch_id="fixture", output_revision=1, amount_origin="auto",
    )
    manual = replace(automatic, is_user_modified=True, recognized_cost_code=manual_code,
                     recognized_cost_code_state=state, recognized_cost_code_desc="Manual description")
    result = _merge_manual_projection_rows([automatic], [manual])
    assert len(result) == 1
    assert result[0].recognized_cost_code == manual_code
    assert result[0].recognized_cost_code_state == state
    assert result[0].recognized_cost_code_desc == "Manual description"
    assert result[0].split_amount == 40
