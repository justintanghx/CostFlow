"""Native contract displays consume the same validated leaf shares as finance."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from business_api.analysis_projections import _contract_display_allocations
from business_api.project_rollup_jobs import compute_project_financial_facts
from costflow.services.contract_source_records import (
    cost_eligible_contract_rows,
    source_contract_paused_payment_lines,
)
from costflow.services.project_fact_views import (
    build_contract_displays,
    normalize_project_flow_input,
)
from costflow.services.project_facts import (
    ReadModelUnavailable,
    _unpack_project_scope,
    pack_project_facts,
)
from tests.test_source_contract_financial_allocations import CODE, allocation_inputs


def display_inputs():
    inputs, leaf = allocation_inputs()
    rows = [{**row, "physical_lines": [row]} for row in inputs.contract_rows]
    allocations = _contract_display_allocations(rows, cost_code_rows=inputs.cost_code_rows, project_ids=("project-1",))
    flow = normalize_project_flow_input({**leaf, "include_in_dynamic": "yes"},
        entries={CODE: {"description": "Scope", "level": 3}}, contract_entries={}, ledger_annotations={})
    return inputs, rows, allocations, flow


def test_native_display_and_packed_context_preserve_actual_multi_contract_overrun():
    from tests.test_project_fact_views import _canonical_financial_fixture

    inputs, rows, allocations, flow = display_inputs()
    displayed = build_contract_displays(allocations, flow_rows=[flow], contract_rows=rows)
    assert sorted(item["paid"] for item in displayed[CODE]["entries"]) == [30, 120]
    assert displayed[CODE]["commitment"] == 200
    scope, old, _ = _canonical_financial_fixture()
    scope.update(flows=[flow], contract_rows=rows, contract_display_inputs=allocations,
                 contract_displays=displayed, cost_code_rows=inputs.cost_code_rows)
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
                               component_revisions=old["component_revisions"], canonical_financial_values=True)
    assert all("physical_lines" not in row and "contract_raw_json" not in row for row in packet["scope"]["contract_rows"])
    assert _unpack_project_scope(packet, "project-1")["contract_displays"] == displayed


def test_downgraded_source_preserves_manual_payment_shares_in_finance_and_display():
    from tests.test_project_fact_views import _canonical_financial_fixture

    inputs, leaf = allocation_inputs(shares=(2000, 3000), amount=50)
    active, paused = inputs.contract_rows
    paused = {**paused, "award_status": "未中标"}
    physical = [active, paused]
    rows = [{**row, "physical_lines": [row]} for row in physical]
    eligible = cost_eligible_contract_rows(rows, {CODE}, complete_contract_rows=physical)
    paused_payment_lines = source_contract_paused_payment_lines(
        rows, {CODE}, complete_contract_rows=physical,
    )
    allocations = _contract_display_allocations(
        eligible, cost_code_rows=inputs.cost_code_rows, project_ids=("project-1",),
    )
    flow = normalize_project_flow_input(
        leaf, entries={CODE: {"level": 3}}, contract_entries={}, ledger_annotations={},
    )
    displayed = build_contract_displays(
        allocations, flow_rows=[flow], contract_rows=eligible, paused_payment_lines=paused_payment_lines,
    )
    assert displayed[CODE]["count"] == 1
    assert displayed[CODE]["commitment"] == 100
    assert displayed[CODE]["entries"][0]["paid"] == 20
    facts = compute_project_financial_facts(replace(inputs, contract_rows=physical))[0]["project-1"]
    assert (facts.incurred, facts.paid) == (Decimal("130"), Decimal("50"))
    scope, old, _ = _canonical_financial_fixture()
    scope.update(flows=[flow], contract_rows=eligible, contract_display_inputs=allocations,
                 contract_displays=displayed, cost_code_rows=inputs.cost_code_rows,
                 paused_payment_lines=paused_payment_lines)
    packet = pack_project_facts(scope, org_id="local", project_id="project-1", revision=old["revision"],
                               component_revisions=old["component_revisions"], canonical_financial_values=True)
    restored = _unpack_project_scope(packet, "project-1")
    assert restored["contract_displays"] == displayed
    assert restored["flows"][0]["contract_allocations_json"] == leaf["contract_allocations_json"]
    assert [row["contract_id"] for row in restored["contract_rows"]] == [active["contract_id"]]
    assert packet["scope"]["paused_payment_lines"] == [{
        "contract_id": paused["contract_id"], "line_id": paused["line_id"],
        "line_project_id": "project-1", "scope_cost_code": CODE,
    }]
    for field, value in (("line_project_id", "foreign-project"), ("line_id", "foreign-line"),
                         ("contract_raw_json", paused["contract_raw_json"])):
        tampered = deepcopy(packet)
        tampered["scope"]["paused_payment_lines"][0][field] = value
        with pytest.raises(ReadModelUnavailable):
            _unpack_project_scope(tampered, "project-1")


@pytest.mark.parametrize("damage", ["amount", "scope", "line", "duplicate", "missing", "ids", "physical_duplicate"])
def test_native_display_uses_financial_evidence_guards(damage):
    _inputs, rows, allocations, flow = display_inputs()
    shares = flow["contract_allocations_json"]
    if damage == "amount":
        shares[0]["amount_minor"] += 1
    elif damage == "scope":
        shares[0]["code"] = "02-00-0000"
    elif damage == "line":
        shares[0]["contract_line_ids"] = ["foreign"]
    elif damage == "duplicate":
        shares.append(deepcopy(shares[0]))
    elif damage == "missing":
        flow.pop("contract_allocations_json")
    elif damage == "ids":
        flow["contract_ids"] = [flow["contract_ids"][0], "foreign"]
    else:
        rows.append(deepcopy(rows[0]))
    with pytest.raises(ReadModelUnavailable):
        build_contract_displays(allocations, flow_rows=[flow], contract_rows=rows)


@pytest.mark.parametrize("ids", [[], ["first"]])
def test_native_manual_effective_clear_or_single_choice_ignores_old_shares(ids):
    _inputs, rows, allocations, flow = display_inputs()
    flow["contract_ids"] = [allocations[0]["contract_id"]] if ids else []
    flow["contract_allocations_json"] = "malformed stale automatic evidence"
    displayed = build_contract_displays(allocations, flow_rows=[flow], contract_rows=rows)
    assert sorted(item["paid"] for item in displayed[CODE]["entries"]) == ([0, 150] if ids else [0, 0])
