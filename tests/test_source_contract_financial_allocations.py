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


def test_legacy_leaves_share_remaining_balance_after_billable_fixed_choices():
    from business_api.analysis_projections import _p1_ledger_contracts
    from costflow.services.contract_matching import LeafKey, match_contracts

    inputs, _ = allocation_inputs()
    contracts = _p1_ledger_contracts([{**row, "physical_lines": [row]} for row in inputs.contract_rows],
        project_rows=[{"project_id": "project-1", "project_name": "Project"}])
    first, second = sorted(c.contract_id for c in contracts)
    base = LeafKey("a", CODE, amount=80, project_id="project-1", vendor_id="supplier-1")
    leaves = [base, replace(base, row_id="b"), replace(base, row_id="z", amount=10),
              replace(base, row_id="excluded", amount=90, participates_in_cost=False)]
    choices = {"z": [first], "excluded": [first]}
    for order in (leaves, tuple(reversed(leaves))):
        result = match_contracts(order, contracts, choices, cost_code_dictionary={CODE})
        expected = {"a": [(first, 8000)], "b": [(first, 1000), (second, 7000)]}
        for key, rows in expected.items():
            assert [(a.contract_id, a.amount_minor) for a in result.allocations_by_row[key]] == rows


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
    from tests.source_contract_financial_fixtures import cross_project_contract_rows

    contracts = [{**row, "award_status": "已中标"} for row in cross_project_contract_rows()]
    inputs = asyncio.run(load_project_financial_inputs(
        _FinancialCursor(contracts=contracts), ("P1",)))
    inputs = replace(inputs, cost_code_rows=[{"code": "06-11-0030", "level": 3}])
    assert compute_project_financial_facts(inputs)[0]["P1"].incurred == 30
    incomplete = replace(inputs, contract_rows=contracts[:1])
    assert compute_project_financial_facts(incomplete)[0]["P1"].incurred == 0


@pytest.mark.parametrize("damage", ["missing", "extra", "duplicate", "amount", "header", "slice", "slice_duplicate"])
def test_complete_source_contract_validation_does_not_excuse_incomplete_or_drifted_slice(damage):
    from costflow.services.contract_source_records import cost_eligible_contract_rows
    from tests.source_contract_financial_fixtures import cross_project_contract_rows

    physical = cross_project_contract_rows()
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


@pytest.mark.parametrize("manual", ["none", "code", "contract", "clear"])
def test_normal_attribution_entry_saves_automatic_code_contract_and_amount_together(monkeypatch, manual):
    from business_api.analysis_projections import _p1_ledger_contracts
    from business_api.authority_jobs import _synchronize_automatic_leaf_allocations
    from costflow.services.contract_matching import LeafKey, match_contracts

    inputs, _ = allocation_inputs()
    contracts = _p1_ledger_contracts([{**inputs.contract_rows[0], "physical_lines": [inputs.contract_rows[0]]}],
        project_rows=[{"project_id": "project-1", "project_name": "Project"}])
    leaf = LeafKey("persisted", "02-00-0000", amount=37,
        project_id="project-1", vendor_id="supplier-1")
    saved = deepcopy(leaf)
    overrides = ({"persisted": [contracts[0].contract_id]} if manual == "contract" else
                 {"persisted": []} if manual == "clear" else {})

    class Cursor:
        def __init__(self):
            self.writes = []

        async def executemany(self, sql, params):
            assert "update business_flow_projection_leaf_rows" in sql
            assert "recognized_cost_code=%s" in sql and "contract_allocation=%s::jsonb" in sql
            self.writes.extend(params)

    async def publish(cur, writes, **kwargs):
        await cur.executemany("update business_flow_projection_leaf_rows recognized_cost_code=%s contract_allocation=%s::jsonb", writes)

    monkeypatch.setattr("business_api.authority_jobs._publish_automatic_leaf_allocations", publish)
    cur = Cursor()
    leaves = asyncio.run(_synchronize_automatic_leaf_allocations(cur, [leaf], contracts, overrides,
        {CODE, "02-00-0000"}, protected_row_ids={"persisted"} if manual == "code" else set()))
    assert leaf == saved
    if manual != "none":
        assert leaves == [leaf] and not cur.writes
        return
    assert len(cur.writes) == 1
    persisted = json.loads(cur.writes[0][2])
    assert leaves[0].code == CODE == cur.writes[0][0] == persisted["code"]
    assert persisted["contract_id"] == contracts[0].contract_id
    assert persisted["amount_minor"] == 3700 and leaves[0].amount == 37
    matching = match_contracts(leaves, contracts, cost_code_dictionary={CODE, "02-00-0000"})
    assert matching.contracts_by_row["persisted"]["contract_id"] == contracts[0].contract_id
    assert not matching.ambiguous_row_ids
    # A subsequent read does not keep rewriting the same authoritative result.
    assert asyncio.run(_synchronize_automatic_leaf_allocations(cur, leaves, contracts, {},
        {CODE}, protected_row_ids=set())) == leaves
    assert len(cur.writes) == 1


@pytest.mark.parametrize("warning", ["manual_source_item_mapping_required",
    "historical_contract_reset_source_mapping_required", "historical_contract_reset_protected_flow_conflict"])
def test_preserved_manual_scope_can_match_without_rewriting_its_fields(warning):
    from business_api.analysis_projections import _p1_ledger_contracts
    from costflow.services.contract_matching import LeafKey, match_contracts

    inputs, _ = allocation_inputs()
    contracts = _p1_ledger_contracts([{**inputs.contract_rows[0], "physical_lines": [inputs.contract_rows[0]]}],
        project_rows=[{"project_id": "project-1", "project_name": "Project"}])
    leaf = LeafKey("manual", CODE, amount=150, project_id="project-1", vendor_id="supplier-1",
                   warning_flags=(warning,))
    original = deepcopy(leaf)
    result = match_contracts([leaf], contracts, cost_code_dictionary={CODE})
    assert leaf == original and result.contracts_by_row["manual"]["contract_id"] == contracts[0].contract_id
    assert result.allocations_by_row["manual"][0].amount_minor == 15000
    assert not match_contracts([leaf], contracts, {"manual": []}, cost_code_dictionary={CODE}).contracts_by_row


@pytest.mark.parametrize("same_record", [True, False])
def test_automatic_allocation_publication_advances_flow_generation_under_guard(monkeypatch, same_record):
    from types import SimpleNamespace

    from business_api import (
        dependency_scopes,
        flow_financial_changes,
        flow_projection_jobs,
        vendor_supplier_jobs,
    )
    from business_api.authority_jobs import _publish_automatic_leaf_allocations
    from business_api.dependency_scopes import DependencyScope, ScopeGuard

    events = []
    baseline_value = SimpleNamespace(missing_leaf_count=0)
    guard = ScopeGuard(DependencyScope(source_records=(("speed", "r1"), ("payment", "r2")), project_ids=("project-1",)), (), 1, 1)
    job = {"_dependency_guard": guard}

    async def validate(cur, actual):
        assert actual is guard
        events.append("guard")

    async def baseline(cur, **kwargs):
        assert kwargs["source_records"] == ((("speed", "r1"),) if same_record else (("payment", "r2"), ("speed", "r1")))
        events.append("before")
        return baseline_value

    async def next_revision(cur):
        events.append("reserve")
        return 9

    async def publish(cur, **kwargs):
        assert kwargs["output_revision"] == 9 and kwargs["leaf_rows"] == 2
        assert kwargs["detail_rows"] == kwargs["rollup_rows"] == (1 if same_record else 2)
        events.append("manifest")

    async def financial(cur, **kwargs):
        assert kwargs["before"] is baseline_value
        events.append("financial")
        return "difference"

    async def rebind(cur, **kwargs):
        assert kwargs["before"]["output_revision"] == 8 and kwargs["output_revision"] == 9
        events.append("vendor")

    class Cursor:
        async def execute(self, sql, params):
            assert "output_revision=%s" in sql and "returning row_id" in sql
            assert params[3] == 9 and params[-1] == 8
            events.append("write")

        async def fetchone(self):
            return {"row_id": "leaf"}

    monkeypatch.setattr(vendor_supplier_jobs, "advance_scalar_leaf_vendor_binding", rebind)
    monkeypatch.setattr(dependency_scopes, "validate_projection_scope", validate)
    monkeypatch.setattr(flow_financial_changes, "read_financial_leaf_baseline", baseline)
    monkeypatch.setattr(flow_financial_changes, "publish_financial_leaf_baseline", financial)
    monkeypatch.setattr(flow_projection_jobs, "_next_flow_revision", next_revision)
    monkeypatch.setattr(flow_projection_jobs, "_publish_flow_output", publish)
    rows = [{"row_id": "leaf", "source_key": "speed", "record_key": "r1", "recognized_project_id": "project-1", "org_id": "local", "output_revision": 8}]
    rows.append({**rows[0], "row_id": "sibling",
                 **({} if same_record else {"source_key": "payment", "record_key": "r2"})})
    writes = [(CODE, CODE, "{}", "local", row["row_id"]) for row in rows]
    asyncio.run(_publish_automatic_leaf_allocations(Cursor(), writes, leaf_rows=rows, job=job))
    assert events == ["guard", "before", "reserve", "write", "vendor", "write", "vendor", "guard", "manifest", "financial"]
    assert job["_financial_leaf_input_difference"] == "difference"
    for invalid_job, invalid_rows in [({}, rows), (job, [{**rows[0], "record_key": "other"}])]:
        with pytest.raises(ValueError, match="guard"):
            asyncio.run(_publish_automatic_leaf_allocations(Cursor(), writes, leaf_rows=invalid_rows, job=invalid_job))
    assert len(events) == 10
    baseline_value.missing_leaf_count = 1
    with pytest.raises(ValueError, match="complete financial leaf baselines"):
        asyncio.run(_publish_automatic_leaf_allocations(Cursor(), writes, leaf_rows=rows, job=job))
    assert events[10:] == ["guard", "before"]


@pytest.mark.parametrize("project_id,state,name,expected", [
    ("project-1", "confirmed", "345 Morse", "project-1"),
    ("project-1", "ignored", "345 Morse", None),
    ("project-1", "unmatched", "345 Morse", None),
    ("project-1", "stale", "345 Morse", None),
    ("", "unmatched", "345 Morse", "raw:345 Morse"),
    ("", "user", "345 Morse", "raw:345 Morse"),
    ("", "ignored", "345 Morse", None),
])
def test_attribution_project_predicate_preserves_standard_states_and_raw_names(project_id, state, name, expected):
    import sqlite3

    from business_api.authority_jobs import _rebuild_contract_attributions
    from business_api.project_grouping import project_group_sql
    from tests.test_additional_compute_jobs import _Cursor

    cur = _Cursor(fetchalls=[[], [], [], [], []])
    asyncio.run(_rebuild_contract_attributions(cur, project_ids=(), output_revision=1))
    query = next(sql for sql, _ in cur.calls if "select leaf.row_id,leaf.source_key" in sql)
    # Evaluate the actual generated eligibility expression, not a duplicate
    # Python policy; its scalar expressions have identical SQLite semantics.
    start = query.index("and (leaf.recognized_project_state in") + 4
    end = query.index("and (cardinality", start)
    predicate = query[start:end].strip()
    with sqlite3.connect(":memory:") as db:
        db.create_function("btrim", 1, lambda value: value.strip() if value is not None else None)
        row = db.execute("with leaf(recognized_project_id,recognized_project_state,project_name,recognized_project_name) as (values(?,?,?,?)) "
            f"select {project_group_sql()} from leaf where {predicate}", (project_id, state, name, name)).fetchone()
    assert (row[0] if row else None) == expected


def test_resolved_financial_baseline_follows_saved_contract_attribution(monkeypatch):
    from business_api import flow_financial_changes
    from business_api.authority_jobs import _rebuild_contract_attributions
    from tests.test_additional_compute_jobs import _Cursor

    cur = _Cursor(fetchalls=[
        [{"row_id": "leaf", "recognized_project_id": "P1", "project_name": "Project",
          "cost_code": CODE, "split_amount": 25, "vendor_name": "Vendor"}],
        [{"project_id": "P1", "project_name": "Project"}],
        [],  # No source resubmission witnesses in this fixture.
        [{"id": "contract", "project_id": "P1", "contract_name": "Contract",
          "vendor_name": "Vendor", "contract_amount": 100, "scope_cost_code": CODE, "split_amount": 100,
          "award_status": "Awarded"}],
        [], [],
    ])
    job = {"_automatic_allocation_source_records": (("speed", "r1"),)}

    async def resolved(cursor, **kwargs):
        writes = [params for sql, params in cursor.calls if "insert into business_contract_attribution_rows" in sql]
        assert writes and writes[0][3] == '["contract"]'
        assert kwargs["source_records"] == (("speed", "r1"),)
        return "resolved-after-attribution"

    monkeypatch.setattr(flow_financial_changes, "publish_resolved_financial_leaf_outputs", resolved)
    asyncio.run(_rebuild_contract_attributions(cur, project_ids=("P1",), output_revision=10, job=job))
    assert job["_resolved_financial_leaf_difference"] == "resolved-after-attribution"



@pytest.mark.parametrize("same_code", [False, True])
@pytest.mark.parametrize("manual", ["none", "code", "contract", "clear"])
def test_normal_sync_recognizes_change_in_real_contract_detail(monkeypatch, manual, same_code):
    from business_api.authority_jobs import _synchronize_automatic_leaf_allocations
    from costflow.services.contract_matching import LeafKey, match_contracts
    from tests.source_contract_financial_fixtures import included_change_contract

    source, ledger = included_change_contract(same_code=same_code)
    leaf = LeafKey("included-change", source.codes[1], amount=10, project_id="P1", vendor_id="V1",
        detail="Framing\nExtra window\nCO Contract Amount: $10.00")
    saved = deepcopy(leaf)
    writes = []

    async def publish(_cur, rows, **_kwargs):
        writes.extend(rows)

    monkeypatch.setattr("business_api.authority_jobs._publish_automatic_leaf_allocations", publish)
    overrides = ({leaf.row_id: [source.contract_id]} if manual == "contract" else
                 {leaf.row_id: []} if manual == "clear" else {})
    output = asyncio.run(_synchronize_automatic_leaf_allocations(None, [leaf], [ledger], overrides,
        frozenset(source.codes), protected_row_ids={leaf.row_id} if manual == "code" else set()))
    assert leaf == saved
    if manual != "none":
        assert output == [leaf] and not writes
        return
    assert len(writes) == 1
    persisted = json.loads(writes[0][2])
    assert persisted["contract_id"] == source.contract_id
    assert persisted["contract_line_ids"] == ["change"]
    assert persisted["code"] == source.codes[1] and persisted["amount_minor"] == 1000
    matched = match_contracts(output, [ledger], cost_code_dictionary=frozenset(source.codes))
    assert matched.contracts_by_row[leaf.row_id]["contract_id"] == source.contract_id
    assert not matched.uncontracted_by_code


def test_normal_automatic_sync_does_not_erase_unbound_separately_priced_change():
    from business_api.analysis_projections import _p1_ledger_contracts
    from business_api.authority_jobs import _synchronize_automatic_leaf_allocations
    from costflow.services.contract_matching import LeafKey, match_contracts

    inputs, _ = allocation_inputs()
    contracts = _p1_ledger_contracts([{**inputs.contract_rows[0], "physical_lines": [inputs.contract_rows[0]]}],
        project_rows=[{"project_id": "project-1", "project_name": "Project"}])
    leaf = LeafKey("change", CODE, amount=10, project_id="project-1", vendor_id="supplier-1",
        detail="Roofing Works\nChange Order: Downspout Damage Repair\nCO Contract Amount: $10.00")
    original = deepcopy(leaf)
    # No cursor: the actual normal-entry helper must not attempt any write.
    output = asyncio.run(_synchronize_automatic_leaf_allocations(None, [leaf], contracts, {},
        {CODE}, protected_row_ids=set()))
    assert output == [original] and leaf == original
    matched = match_contracts(output, contracts, cost_code_dictionary={CODE})
    assert not matched.contracts_by_row and matched.uncontracted_by_code == {CODE: 10}
    assert matched.allocations_by_row["change"][0].basis == "source_contract_change_order_conflict"


@pytest.mark.parametrize("explicit_scope", [False, True])
def test_project_only_contract_job_derives_record_guard_without_writing_sibling_projects(monkeypatch, explicit_scope):
    from business_api import dependency_scopes
    from business_api.dependency_scopes import DependencyScope, ScopeGuard

    request = ({"scope_version": 2, "scope_kind": "projects", "global_reason": None,
                "write_project_ids": ["P1"], "comparison_project_ids": ["P1"]} if explicit_scope else {})
    job = {"job_type": "recalculate_contract_rollups", "project_ids": ["P1"], "request_scope": request}
    original = deepcopy(job)
    membership_reads = []

    class Cursor:
        async def execute(self, sql, params):
            assert "select distinct leaf.source_key,leaf.record_key" in sql
            assert "leaf.is_leaf=true" in sql and "raw:" in sql
            assert params == (["P1"],)
            membership_reads.append(params)

        async def fetchall(self):
            return [{"source_key": "speed", "record_key": "shared"}]

    async def expand(cur, **kwargs):
        assert kwargs["projects"] == ("P1",)
        assert kwargs["records"] == (("speed", "shared"),)
        assert not kwargs["global_write"]
        # The source's second leaf belongs to P2. It is a read dependency,
        # not authorization to update or republish that leaf's project.
        return DependencyScope(project_ids=("P1", "P2"), source_records=kwargs["records"])

    async def acquire(cur, scope, *, write):
        assert write and not scope.global_write
        assert scope.source_records == (("speed", "shared"),)
        assert scope.write_project_ids == ("P1",)
        assert "project:P2" in scope.keys and "project:P2" not in scope.write_keys
        assert "comparison:P2" not in scope.write_keys
        return ScopeGuard(scope, (), 1, 1)

    monkeypatch.setattr(dependency_scopes, "_expand_scope", expand)
    monkeypatch.setattr(dependency_scopes, "acquire_scope", acquire)
    guard = asyncio.run(dependency_scopes.lock_projection_scope(Cursor(), job))
    assert guard.scope.source_records == (("speed", "shared"),)
    assert len(membership_reads) == 2  # Before locks and the existing recheck.
    assert job["project_ids"] == original["project_ids"]
    assert job["request_scope"] == original["request_scope"]


def test_project_contract_record_membership_change_fails_existing_lock_recheck(monkeypatch):
    from business_api import dependency_scopes
    from business_api.dependency_scopes import DependencyScope, ScopeGuard
    from business_api.repository import MutationRejected

    class Cursor:
        reads = 0

        async def execute(self, sql, params):
            self.reads += 1

        async def fetchall(self):
            return [{"source_key": "speed", "record_key": "before" if self.reads == 1 else "moved"}]

    async def expand(cur, **kwargs):
        return DependencyScope(project_ids=("P1",), source_records=kwargs["records"])

    async def acquire(cur, scope, *, write):
        assert write
        return ScopeGuard(scope, (), 1, 1)

    monkeypatch.setattr(dependency_scopes, "_expand_scope", expand)
    monkeypatch.setattr(dependency_scopes, "acquire_scope", acquire)
    with pytest.raises(MutationRejected, match="Project ownership changed"):
        asyncio.run(dependency_scopes.lock_projection_scope(Cursor(), {
            "job_type": "recalculate_contract_rollups", "project_ids": ["P1"], "request_scope": {}}))


@pytest.mark.parametrize("clear", [False, True])
def test_supplier_rebind_refreshes_saved_contract_without_repricing_manual_code(monkeypatch, clear):
    from business_api.analysis_projections import _p1_ledger_contracts
    from business_api.authority_jobs import _synchronize_automatic_leaf_allocations
    from costflow.services.contract_matching import LeafKey, match_contracts
    from costflow.services.contract_source_allocation import effective_supplier_key

    inputs, _ = allocation_inputs()
    contracts = _p1_ledger_contracts(
        [{**inputs.contract_rows[0], "physical_lines": [inputs.contract_rows[0]]}],
        project_rows=[{"project_id": "project-1", "project_name": "Project"}],
    )
    old = {"source_item_id": "item", "project_id": "project-1", "supplier_key": "stale",
           "contract_id": "old", "contract_line_ids": ["old-line"], "code": CODE,
           "amount_minor": 3700, "source_work": {"source_item_id": "item", "description": ""}}
    current = {"recognized_vendor_state": "user" if clear else "confirmed",
               "recognized_vendor_id": "" if clear else "supplier-1"}
    item = {**old, "source_work": {**old["source_work"], "item_supplier": True}}
    assert effective_supplier_key(current, item) == ("" if clear else "stale")
    leaf = LeafKey("row", CODE, amount=37, project_id="project-1", contract_allocation=old,
                   vendor_id=effective_supplier_key(current, old), vendor_is_manual=clear)
    writes = []

    async def publish(_cur, rows, **_kwargs):
        writes.extend(rows)

    monkeypatch.setattr("business_api.authority_jobs._publish_automatic_leaf_allocations", publish)
    updated = asyncio.run(_synchronize_automatic_leaf_allocations(
        None, [leaf], contracts, {}, {CODE}, protected_row_ids={"row"},
        leaf_rows=[{"row_id": "row", "contract_is_manual": False}],
    ))
    assert len(writes) == 1
    saved = json.loads(writes[0][2])
    assert saved["supplier_key"] == current["recognized_vendor_id"]
    assert saved["contract_id"] == ("" if clear else contracts[0].contract_id)
    assert (saved["amount_minor"], saved["code"]) == (3700, CODE)
    matched = match_contracts(updated, contracts, cost_code_dictionary={CODE})
    assert ("row" in matched.contracts_by_row) is not clear
    assert matched.uncontracted_by_code == ({CODE: 37} if clear else {})
