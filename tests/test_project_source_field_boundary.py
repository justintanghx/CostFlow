"""Source/leaf boundaries remain lossless when original source cells are blank."""

from copy import deepcopy

import pytest

from costflow.services.project_fact_views import normalize_project_flow_input
from costflow.services.project_facts import (
    ReadModelUnavailable,
    pack_project_facts,
    project_facts_content_hash,
    split_project_flow_values,
    unpack_project_facts,
)


def normalized(rows):
    return [normalize_project_flow_input(row, entries={"09-29-0010": {"description": "Drywall"}},
        contract_entries={}, ledger_annotations={}) for row in rows]


def raw_leaves(blank=""):
    common = {"source_key": "payment_lark", "record_key": "same-original-source", "record_id": 1,
        "project_id": "P1", "recognized_project_id": "P1", "flow_amount": "100",
        "flow_cost_code": blank, "flow_details": "Original source details", "contract_ids_json": "[]"}
    return [{**common, "row_id": "source-item-a", "split_amount": 40, "cost_code": "09-29-0010",
             "recognized_cost_code": "09-29-0010"},
            {**common, "row_id": "source-item-b", "split_amount": 60, "cost_code": "",
             "recognized_cost_code": ""}]


@pytest.mark.parametrize("blank", ["", None])
def test_explicit_blank_source_code_never_borrows_a_split_code(blank):
    raw = raw_leaves(blank)
    before = deepcopy(raw)
    rows = normalized(raw)
    assert raw == before
    assert split_project_flow_values(rows[0])[0] == split_project_flow_values(rows[1])[0]
    assert all(row["flow_cost_code"] == row["flow_cost_code_description"] == "" for row in rows)
    assert all(row["flow_cost_code_all_matched"] is False for row in rows)
    assert [row["recognized_cost_code"] for row in rows] == ["09-29-0010", ""]
    payload = pack_project_facts({"project_ids": ("P1",), "flows": rows}, org_id="local",
        project_id="P1", revision=1, component_revisions={})
    assert len(payload["source_records"]) == 1 and len(payload["leaves"]) == 2
    assert "flow_cost_code" in payload["source_records"][0]
    assert all("flow_cost_code" not in leaf for leaf in payload["leaves"])
    scope = unpack_project_facts(payload, expected_hash=project_facts_content_hash(payload),
        expected_org_id="local", expected_project_id="P1")
    assert scope["flows"] == rows
    assert sum(row["split_amount"] for row in scope["flows"]) == 100


@pytest.mark.parametrize("field,wrong", [("record_id", 2), ("flow_amount", "200"),
    ("flow_details", "Different source"), ("flow_cost_code", "09-29-0010")])
def test_source_disagreement_guard_remains_strict(field, wrong):
    rows = normalized(raw_leaves())
    rows[-1][field] = wrong
    with pytest.raises(ReadModelUnavailable, match="source fields disagree"):
        pack_project_facts({"project_ids": ("P1",), "flows": rows}, org_id="local",
            project_id="P1", revision=1, component_revisions={})


def test_missing_legacy_source_code_uses_compatibility_fallback_only():
    row = raw_leaves()[0]
    del row["flow_cost_code"]
    assert normalized([row])[0]["flow_cost_code"] == "09-29-0010"
    row["is_off_process"] = True
    assert normalized([row])[0]["flow_cost_code"] == ""
