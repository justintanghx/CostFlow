"""Persisted multi-contract amounts reach the same financial and scalar terminal."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from business_api.financial_authority import FinancialAuthorityError
from business_api.financial_edit import compute_financial_patch, derive_edit_impact
from business_api.project_rollup_jobs import (
    compute_project_financial_facts,
    load_project_financial_inputs,
)
from tests.test_contract_financial_rollup import CODE, _FinancialCursor, _flow, _source_contract


@pytest.mark.parametrize(("field", "before", "after"), [
    ("split_amount", "150", "160"), ("recognized_cost_code", CODE, "02-00-0000"),
    ("recognized_project_name", "project-1", "project-2")])
def test_changed_manual_multi_allocation_retains_provenance_and_becomes_pending(field, before, after):
    from business_api.contract_allocation_edits import invalidated_manual_allocation
    from costflow.services.contract_override_state import (
        contract_restore_warning_flags,
        pending_contract_restore,
    )

    assignment = {"contract_ids_json": '["a", "b"]', "raw_json": '{"allocation_line_id":"original"}'}
    original = deepcopy(assignment)
    raw = invalidated_manual_allocation(assignment, field=field, before=before, after=after)
    assert pending_contract_restore(raw)["changed_field"] == field
    assert raw["allocation_line_id"] == "original" and assignment == original
    assert contract_restore_warning_flags((), raw)[0].startswith("manual_contract_pending_restore:manual_allocation_")
    assert invalidated_manual_allocation(assignment, field=field, before=before, after=before) is None
    for ids in ("[]", '["a"]'):
        assert invalidated_manual_allocation({**assignment, "contract_ids_json": ids},
            field=field, before=before, after=after) is None
    assert invalidated_manual_allocation({**assignment, "raw_json": raw},
        field=field, before=before, after=after) is None


def test_multi_contract_scalar_fallback_does_not_restrict_notes_or_manual_vendor_choice():
    from business_api.contract_allocation_edits import requires_contract_reattribution

    before = {"contract_ids_json": '["a", "b"]', "split_amount": "150", "cost_code": CODE,
              "project_name": "Project", "supplier_name": "Supplier"}
    assert requires_contract_reattribution(before, "split_amount", "160")
    assert not requires_contract_reattribution(before, "split_amount", "150.00")
    assert requires_contract_reattribution(before, "recognized_cost_code", "")
    assert requires_contract_reattribution(before, "recognized_project_name", "Other")
    assert requires_contract_reattribution(before, "recognized_vendor_name", "Other")
    assert not requires_contract_reattribution({**before, "has_manual_contract_override": True},
        "recognized_vendor_name", "Other")
    for field in ("remark", "include_in_dynamic", "attributed_contract"):
        assert not requires_contract_reattribution(before, field, "changed")
    assert not requires_contract_reattribution({**before, "contract_ids_json": "[]"}, "split_amount", "160")


@pytest.mark.parametrize("ids", [[], ["native-contract"]])
@pytest.mark.parametrize(("field", "unchanged", "changed"), [
    ("split_amount", "75.00", "160"),
    ("recognized_cost_code", CODE, "02-00-0000"),
    ("recognized_project_name", "Project", "Other project")])
def test_native_single_leaf_allocation_inputs_use_bounded_reattribution(ids, field, unchanged, changed):
    from business_api.contract_allocation_edits import requires_contract_reattribution

    before = {"contract_ids_json": json.dumps(ids), "split_amount": "75", "cost_code": CODE,
              "project_name": "Project", "contract_allocation": {
                  "source_item_id": "ramp:allocation-payment:0", "project_id": "project-1",
                  "code": CODE, "amount_minor": 7500, "contract_id": ids[0] if ids else ""}}
    original = deepcopy(before)
    assert requires_contract_reattribution(before, field, changed)
    assert not requires_contract_reattribution(before, field, unchanged)
    # Ordinary scalar leaves and non-allocation fields retain their existing path.
    assert not requires_contract_reattribution({**before, "contract_allocation": {}}, field, changed)
    for other in ("remark", "include_in_dynamic", "attributed_contract"):
        assert not requires_contract_reattribution(before, other, "changed")
    assert before == original


@pytest.mark.parametrize("field", ["split_amount", "recognized_cost_code"])
def test_native_leaf_edit_leaves_scalar_before_materialization(monkeypatch, field):
    from business_api import financial_edit
    from business_api.models import MutationDryRunRequest, UserContext

    async def read_leaf(_cur, *, org_id, row_id):
        assert org_id == "local" and row_id == "native-leaf"
        return {"contract_ids_json": '["native-contract"]', "split_amount": "75", "cost_code": CODE,
                "contract_allocation": {"source_item_id": "ramp:allocation-payment:0"}}

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
    monkeypatch.setattr(financial_edit, "read_financial_edit_leaf", read_leaf)
    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="native-leaf",
        client_mutation_id="native-edit", payload={"field_key": field,
            "new_value": "160" if field == "split_amount" else "02-00-0000"})
    # No cursor is supplied: the established job path must be selected before
    # scalar snapshot/row publication or any sibling materialization can occur.
    assert asyncio.run(financial_edit.prepare_scalar_edit(None, body,
        UserContext(user_id="test", role="super_admin"), operation_id="native-edit")) is None


@pytest.mark.parametrize("field", ["split_amount", "recognized_cost_code"])
def test_native_leaf_fallback_jobs_keep_persisted_record_and_project_scope(field):
    from business_api.dependency_scopes import projection_global_write
    from business_api.flow_leaf_projection import source_record_scope
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_repository import _derive_mutation_job_scope

    class Cursor:
        async def execute(self, _sql, params):
            assert params == ("native-leaf", -1, "native-leaf", -1)

        async def fetchall(self):
            return [{"source_key": "ramp", "record_key": "allocation-source", "project_id": "project-1"}]

    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="native-leaf",
        client_mutation_id="native-edit", payload={"project_id": "untrusted-client-project", "field_key": field})
    projects, scope = asyncio.run(_derive_mutation_job_scope(Cursor(), body=body, authoritative={}))
    assert projects == ["project-1"]
    assert scope == {"source_records": [{"source_key": "ramp", "record_key": "allocation-source"}]}
    jobs = ImpactGraph().resolve(body.operation, body.entity_type).compute_jobs
    assert "rebuild_split_rows" in jobs and "recalculate_contract_rollups" in jobs
    for kind in jobs:
        job = {"job_type": kind, "project_ids": projects, "request_scope": scope}
        assert source_record_scope(job) == (("ramp", "allocation-source"),)
        assert not projection_global_write(job)


def test_allocation_history_companion_guards_exact_choices_and_preserves_legacy_targets():
    from business_api.edit_history_effects import recorded_effect_targets, targets_for
    from business_api.models import MutationDryRunRequest
    from business_api.repository import MutationRejected

    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="manual-leaf",
        client_mutation_id="allocation-history", payload={"field_key": "split_amount", "new_value": "160"})
    expected = targets_for(body)
    assert expected[1]["allocation_input_guard"]
    assert "raw_json" in expected[1]["fields"]
    assert recorded_effect_targets(expected, [{"target": row} for row in expected]) == expected
    assert recorded_effect_targets(expected, [{"target": expected[0]}]) == expected[:1]
    with pytest.raises(MutationRejected):
        recorded_effect_targets(expected, [{"target": {**expected[1], "keys": {"row_id": "foreign"}}}])


@pytest.mark.parametrize("field", ["recognized_project_name", "split_amount", "remark"])
def test_history_project_move_scope_keeps_both_authorized_owners_without_expanding_other_edits(monkeypatch, field):
    from business_api import dependency_scopes, financial_ledger_accounting
    from business_api.models import MutationDryRunRequest, UserContext

    class Cursor:
        async def execute(self, *_args):
            pass

        async def fetchall(self):
            return []

    async def projects(*_args):
        return {"current-project"}

    async def expand(_cur, **kwargs):
        return dependency_scopes.DependencyScope(project_ids=tuple(sorted(kwargs["projects"])))

    async def writes(*_args):
        return () if field == "remark" else ("current-project",)

    monkeypatch.setattr(financial_ledger_accounting, "accounting_mutation_projects", projects)
    monkeypatch.setattr(dependency_scopes, "_expand_scope", expand)
    monkeypatch.setattr(dependency_scopes, "_leaf_value_write_projects", writes)
    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="leaf",
        client_mutation_id="scope-test", payload={"field_key": field, "new_value": "original-name"})
    scope = asyncio.run(dependency_scopes.mutation_scope(Cursor(), (body,), UserContext(user_id="test"),
        extra_project_ids=("original-project",)))
    assert scope.write_project_ids == (() if field == "remark" else
        ("current-project", "original-project") if field == "recognized_project_name" else ("current-project",))


def allocation_inputs(*, shares=(12000, 3000), amount=150):
    contracts = [_source_contract("allocation-a", 100),
                 _source_contract("allocation-b", 100, date="2026-02-01")]
    ids = [row["contract_id"] for row in contracts]
    allocations = [{"source_item_id": "manual-leaf", "project_id": "project-1", "code": CODE,
        "amount_minor": share, "contract_id": row["contract_id"],
        "contract_line_ids": [row["line_id"]], "basis": "manual_source_allocation",
        "assumed_average": False} for row, share in zip(contracts, shares, strict=True)]
    flow = {**_flow(amount), "contract_ids_json": json.dumps(ids),
            "contract_allocation_leaves": [{"row_id": "manual-leaf", "split_amount": amount,
                                             "allocations": allocations}]}
    inputs = asyncio.run(load_project_financial_inputs(
        _FinancialCursor(contracts=contracts, flows=[flow]), ("project-1",)))
    leaf = {"org_id": "local", "source_key": "speed", "record_key": "r1", "row_id": "manual-leaf",
            "project_id": "project-1", "cost_code": CODE, "contract_ids_json": json.dumps(ids),
            "contract_allocations_json": allocations, "include_in_dynamic": "yes", "split_amount": amount}
    return inputs, leaf


@pytest.mark.parametrize("code", ["02-00-0000", "01-00-0000", ""])
def test_final_leaf_match_does_not_reclassify_retained_code_through_source_fallback(code):
    from business_api.analysis_projections import _p1_ledger_contracts
    from costflow.services.contract_matching import LeafKey, match_contracts

    inputs, _ = allocation_inputs()
    contracts = _p1_ledger_contracts([{**row, "physical_lines": [row]} for row in inputs.contract_rows],
        project_rows=[{"project_id": "project-1", "project_name": "Project"}])
    matched = match_contracts([LeafKey("manual-leaf", code, amount=150,
        project_id="project-1", vendor_id="supplier-1")], contracts,
        cost_code_dictionary={CODE, "02-00-0000", "01-00-0000"})
    assert "manual-leaf" not in matched.contracts_by_row
    assert "manual-leaf" in matched.ambiguous_row_ids
    amounts = matched.allocations_by_row["manual-leaf"]
    assert len(amounts) == 1 and amounts[0].contract_id == "" and amounts[0].code == code
    assert amounts[0].amount_minor == 15000


def test_real_persisted_shares_are_not_averaged_or_counted_twice():
    inputs, _ = allocation_inputs()
    original = deepcopy(inputs)
    facts = compute_project_financial_facts(inputs)[0]["project-1"]
    assert facts.paid == Decimal("150")
    assert facts.incurred == Decimal("220")  # max(100,120) + max(100,30)
    assert inputs == original


def test_authoritative_assumed_average_is_consumed_without_recomputing_shares():
    inputs, _ = allocation_inputs(shares=(7500, 7500))
    for allocation in inputs.flow_rows[0]["contract_allocation_leaves"][0]["allocations"]:
        allocation["assumed_average"] = True
    assert compute_project_financial_facts(inputs)[0]["project-1"].incurred == 200


def test_aggregated_multi_contract_leaves_keep_separate_conservation_and_scalar_identity():
    inputs, first = allocation_inputs()
    flow = inputs.flow_rows[0]
    second = deepcopy(flow["contract_allocation_leaves"][0])
    second["row_id"] = "second-leaf"
    for allocation in second["allocations"]:
        allocation["source_item_id"] = "second-leaf"
    flow["contract_allocation_leaves"].append(second)
    flow.update(paid_amount=300, row_count=2)
    assert compute_project_financial_facts(inputs)[0]["project-1"].incurred == 340
    patch = compute_financial_patch(inputs, derive_edit_impact(first,
        {**first, "include_in_dynamic": "no"}, "include_in_dynamic"))
    assert patch.result[0]["project-1"].paid == 150
    assert patch.result[0]["project-1"].incurred == 220
    assert patch.inputs.flow_rows[0]["contract_allocation_leaves"] == [second]


@pytest.mark.parametrize("change", ["missing", "total", "identity", "duplicate", "foreign_project",
                                    "foreign_code", "foreign_line", "non_integer", "wrong_ids"])
def test_multi_contract_financial_evidence_fails_closed(change):
    inputs, _ = allocation_inputs()
    leaves = inputs.flow_rows[0]["contract_allocation_leaves"]
    first = leaves[0]["allocations"][0]
    if change == "missing":
        leaves.clear()
    elif change == "total":
        first["amount_minor"] += 1
    elif change == "identity":
        leaves[0]["row_id"] = ""
    elif change == "duplicate":
        leaves.append(deepcopy(leaves[0]))
    elif change == "foreign_project":
        first["project_id"] = "project-2"
    elif change == "foreign_code":
        first["code"] = "01-10-0020"
    elif change == "foreign_line":
        first["contract_line_ids"] = ["unknown"]
    elif change == "non_integer":
        first["amount_minor"] = "12000"
    else:
        first["contract_id"] = "unknown"
    with pytest.raises(FinancialAuthorityError):
        compute_project_financial_facts(inputs)


@pytest.mark.parametrize("ids", [[], ["first"]])
def test_effective_manual_clear_or_single_choice_ignores_old_multi_evidence(ids):
    inputs, _ = allocation_inputs()
    selected = [inputs.contract_rows[0]["contract_id"]] if ids else []
    inputs.flow_rows[0]["contract_ids_json"] = json.dumps(selected)
    inputs.flow_rows[0]["contract_allocation_leaves"] = "obsolete malformed evidence"
    facts = compute_project_financial_facts(inputs)[0]["project-1"]
    assert facts.paid == 150
    assert facts.incurred == (250 if selected else 350)


def test_scalar_patch_keeps_multi_contract_peer_evidence():
    inputs, _ = allocation_inputs()
    inputs = replace(inputs, flow_rows=[*inputs.flow_rows, _flow(10)])
    leaf = {"org_id": "local", "source_key": "speed", "record_key": "peer", "row_id": "peer",
            "project_id": "project-1", "cost_code": CODE, "contract_ids_json": "[]",
            "include_in_dynamic": "yes", "split_amount": 10}
    patch = compute_financial_patch(inputs, derive_edit_impact(leaf, {**leaf, "split_amount": 20}, "split_amount"))
    assert patch.result[0]["project-1"].incurred == 240
    assert compute_project_financial_facts(patch.inputs) == patch.result


@pytest.mark.parametrize("change", ["exclude", "clear", "single", "shares"])
def test_scalar_replacement_preserves_explicit_allocations_and_manual_precedence(change):
    inputs, before = allocation_inputs()
    after = deepcopy(before)
    if change == "exclude":
        after["include_in_dynamic"] = "no"
        expected = 200
    elif change == "clear":
        after["contract_ids_json"] = "[]"
        expected = 350
    elif change == "single":
        after["contract_ids_json"] = json.dumps([inputs.contract_rows[0]["contract_id"]])
        expected = 250
    else:
        after["contract_allocations_json"][0]["amount_minor"] = 3000
        after["contract_allocations_json"][1]["amount_minor"] = 12000
        expected = 220
    patch = compute_financial_patch(inputs, derive_edit_impact(before, after, "attributed_contract"))
    assert patch.result[0]["project-1"].incurred == expected
    assert compute_project_financial_facts(patch.inputs) == patch.result


def test_financial_contract_requires_complete_cross_project_physical_rows():
    from tests.test_source_contract_multi_project_entries import rows

    contracts = [{**row, "award_status": "已中标"} for row in rows()]
    inputs = asyncio.run(load_project_financial_inputs(
        _FinancialCursor(contracts=contracts), ("P1",)))
    inputs = replace(inputs, cost_code_rows=[{"code": "06-11-0030", "level": 3}])
    assert compute_project_financial_facts(inputs)[0]["P1"].incurred == 30
    incomplete = replace(inputs, contract_rows=contracts[:1])
    assert compute_project_financial_facts(incomplete)[0]["P1"].incurred == 0


@pytest.mark.parametrize("damage", ["missing", "extra", "duplicate", "amount", "header", "slice", "slice_duplicate"])
def test_complete_source_contract_validation_does_not_excuse_incomplete_or_drifted_slice(damage):
    from costflow.services.contract_source_records import cost_eligible_contract_rows
    from tests.test_source_contract_multi_project_entries import rows

    physical = rows()
    selected = deepcopy(physical[:1])
    assert cost_eligible_contract_rows(selected, {"06-11-0030"}, complete_contract_rows=physical) == selected
    if damage == "missing":
        physical.pop()
    elif damage == "extra":
        physical.append({**physical[0], "line_id": "unexpected"})
    elif damage == "duplicate":
        physical.append(deepcopy(physical[0]))
    elif damage == "amount":
        physical[1]["split_amount"] += 1
    elif damage == "header":
        physical[1]["contract_project_id"] = "P2"
    elif damage == "slice":
        selected[0]["split_amount"] += 1
    else:
        selected.append(deepcopy(selected[0]))
    assert cost_eligible_contract_rows(selected, {"06-11-0030"}, complete_contract_rows=physical) == []
