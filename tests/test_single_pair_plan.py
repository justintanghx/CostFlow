from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from business_api.repository import MutationRejected
from business_api.split_edit_inputs import source_code_display_repair_plan
from costflow.split_engine import SplitRow


def history():
    root = SplitRow(
        "1-L1",
        1,
        None,
        1,
        0,
        project_name="Source project",
        cost_code="01-00-0000 | General Conditions",
        split_amount=100,
        split_basis="automatic",
    )
    anchor = SplitRow(
        "1-L3-0",
        1,
        root.row_id,
        3,
        1,
        project_name="Source project",
        cost_code="01-00-0000",
        split_amount=50,
        split_basis="automatic",
        recognized_cost_code="01-00-0000",
        recognized_cost_code_state="confirmed",
    )
    other = replace(
        anchor, row_id="1-L3-1", sort_order=2, cost_code="General Conditions"
    )
    previous = [root, anchor, other]
    replacement = [
        replace(
            root,
            level=0,
            split_basis="",
            recognized_cost_code="01-00-0000",
            recognized_cost_code_state="confirmed",
            recognized_cost_code_desc="General Conditions",
        )
    ]
    persisted = [
        dict(
            asdict(row),
            org_id="local",
            record_key="fixture",
            revision=7,
            is_deleted=0,
            deleted_at=None,
            updated_at=1,
            raw_json={
                "materialized_from": "flow_projection",
                "source_key": "speed_lark",
                "record_key": "fixture",
            },
            has_manual_contract_override=False,
            leaf_overrides_json={"__amount_origin_v1": "auto"}
            if row.level == 3
            else {},
        )
        for row in previous
    ]
    for row in persisted[1:]:
        row.update(
            is_user_modified=1,
            recognized_project_id="P",
            recognized_project_name="Manual",
            recognized_project_state="user",
        )
    return persisted, previous, replacement


def materialize(before, plan):
    result = deepcopy(before)
    by_id = {r["row_id"]: r for r in result}
    for entry in plan["updates"] + plan["retirements"]:
        by_id[entry["row_id"]].update(entry["changes"])
    return result


def test_promote_root_preserve_project_and_detach_only_retired_children():
    before, old, new = history()
    original = deepcopy(before)
    plan = source_code_display_repair_plan(before, old, new)
    after = materialize(before, plan)
    assert before == original
    assert [r["row_id"] for r in after if not r["is_deleted"]] == ["1-L1"]
    root = after[0]
    assert root["level"] == 0 and root["split_amount"] == 100
    assert (
        root["recognized_project_id"] == "P"
        and root["recognized_project_state"] == "user"
    )
    assert root["leaf_overrides_json"] == {"__amount_origin_v1": "auto"}
    assert (
        root["is_user_modified"] == 1 and root["recognized_cost_code"] == "01-00-0000"
    )
    assert all(r["parent_row_id"] is None for r in after[1:])
    assert all(
        all(r["raw_json"][k] == v for k, v in original[i]["raw_json"].items())
        for i, r in enumerate(after)
    )
    assert all(
        r["project_name"] == original[i]["project_name"] for i, r in enumerate(after)
    )


@pytest.mark.parametrize(
    "index,field,value",
    [
        (1, "leaf_overrides_json", {}),
        (1, "leaf_overrides_json", {"__amount_origin_v1": "manual"}),
        (1, "leaf_overrides_json", {"__amount_origin_v1": "legacy_unknown"}),
        (1, "leaf_overrides_json", {"__amount_origin_v1": "auto", "remark": ""}),
        (
            1,
            "leaf_overrides_json",
            {"__amount_origin_v1": "auto", "attributed_contract": ""},
        ),
        (
            1,
            "leaf_overrides_json",
            {"__amount_origin_v1": "auto", "include_in_dynamic": False},
        ),
        (0, "leaf_overrides_json", {"remark": ""}),
        (0, "has_manual_contract_override", True),
        (1, "has_manual_contract_override", True),
        (1, "has_manual_contract_override", None),
        (1, "has_manual_contract_override", 0),
        (0, "recognized_project_state", "user"),
        (0, "recognized_cost_code_state", "manual_override"),
        (1, "recognized_cost_code_state", "user"),
        (1, "recognized_cost_code_state", "manual_override"),
        (2, "recognized_project_id", "different"),
        (2, "recognized_project_state", "confirmed"),
        (1, "split_amount", 60),
        (1, "parent_row_id", "other"),
        (1, "sort_order", 9),
        (1, "is_deleted", 1),
        (1, "revision", True),
        (1, "revision", -1),
        (0, "revision", None),
        (1, "raw_json", {"materialized_from": "manual"}),
        (
            2,
            "raw_json",
            {
                "materialized_from": "flow_projection",
                "source_key": "other",
                "record_key": "fixture",
            },
        ),
        (1, "remark", "protected"),
    ],
)
def test_protected_inputs_block(index, field, value):
    before, old, new = history()
    before[index][field] = value
    original = deepcopy(before)
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(before, old, new)
    assert before == original


def test_unknown_user_modified_state_blocked():
    before, old, new = history()
    for r in before[1:]:
        r["recognized_project_state"] = "confirmed"
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(before, old, new)


@pytest.mark.parametrize(
    "shape",
    ["extra", "missing", "duplicate", "new_unknown_code", "nonfinite", "total_changed"],
)
def test_unproved_shape_or_money_blocked(shape):
    before, old, new = history()
    if shape == "extra":
        before.append(dict(before[1], row_id="1-L3-extra"))
    elif shape == "missing":
        before.pop()
    elif shape == "duplicate":
        before[2]["row_id"] = before[1]["row_id"]
    elif shape == "new_unknown_code":
        new = [replace(new[0], recognized_cost_code="")]
    elif shape == "nonfinite":
        new = [replace(new[0], split_amount=float("nan"))]
    else:
        new = [replace(new[0], split_amount=101)]
    with pytest.raises(MutationRejected):
        source_code_display_repair_plan(before, old, new)
