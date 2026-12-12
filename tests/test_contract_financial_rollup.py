"""Regression for contract-scoped incurred cost at the authoritative loader."""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from business_api.project_rollup_jobs import (
    _load_p1_project_financial_facts,
    compute_project_financial_facts,
    load_project_financial_inputs,
)

CODE = "01-10-0010"


class _FinancialCursor:
    def __init__(self, *, flows=(), off_process=(), contracts=(), overrides=()):
        self.batches = [
            [], list(flows), list(off_process),
            [{"code": code, "level": level, "description": "Scope"}
             for code, level in (("01-00-0000", 1), ("01-10-0000", 2), (CODE, 3),
                                 ("01-10-0020", 3))],
            list(contracts), list(overrides),
            [{"project_id": "project-1", "scope_cost_code": CODE,
              "budget_amount": 2000, "budget_value_count": 1}],
        ]
        self.sql = []

    async def execute(self, sql, params=()):
        self.sql.append(sql)

    async def fetchall(self):
        return self.batches.pop(0)


def _contract(identity, amount, *, code=CODE, project="project-1", status="已中标"):
    return {"contract_id": identity, "contract_name": identity,
            "contract_project_id": project, "line_project_id": project,
            "contract_amount": amount, "award_status": status,
            "line_id": identity + code, "scope_cost_code": code, "split_amount": amount}


def _flow(amount, contract="", *, code=CODE):
    return {"project_id": "project-1", "cost_code": code, "paid_amount": amount,
            "contract_ids_json": json.dumps([contract] if contract else []), "row_count": 1}


def _off_process(amount, contract="", *, paid=0, code=CODE):
    return {"project_id": "project-1", "cost_code": code, "incurred_amount": amount,
            "paid_amount": paid, "contract_ids_json": json.dumps([contract] if contract else []),
            "row_count": 1}


def _load(**kwargs):
    cursor = _FinancialCursor(**kwargs)
    facts, _, _, _ = asyncio.run(_load_p1_project_financial_facts(cursor, ("project-1",)))
    assert not cursor.batches
    return facts["project-1"]


def test_captured_inputs_recompute_contract_crossings_without_io_or_input_mutation():
    cursor = _FinancialCursor(contracts=[_contract("a", 100)], flows=[_flow(90, "a")])
    inputs = asyncio.run(load_project_financial_inputs(cursor, ("project-1",)))
    captured = deepcopy(inputs)
    query_count = len(cursor.sql)
    assert not cursor.batches
    for amount, expected in ((90, 100), (110, 110), (80, 100)):
        edited = replace(inputs, flow_rows=[_flow(amount, "a")])
        before = deepcopy(edited)
        first = compute_project_financial_facts(edited)
        assert first[0]["project-1"].incurred == Decimal(expected)
        assert first == compute_project_financial_facts(edited)
        assert edited == before
    assert inputs == captured
    assert len(cursor.sql) == query_count


def test_financial_edit_patch_reuses_contract_rules_and_rejects_stale_inputs(monkeypatch):
    from business_api.financial_edit import compute_financial_patch, derive_edit_impact

    inputs = asyncio.run(load_project_financial_inputs(
        _FinancialCursor(contracts=[_contract("a", 100)], flows=[_flow(90, "a")]), ("project-1",)))
    leaf = {"org_id": "local", "source_key": "speed", "record_key": "r1", "row_id": "leaf",
            "project_id": "project-1", "cost_code": CODE, "contract_ids_json": '["a"]',
            "include_in_dynamic": "yes", "split_amount": 90}
    original = deepcopy(inputs)
    import business_api.project_rollup_jobs as rollups

    calls = []
    budget_reader = rollups._budget_rows_by_project
    def measured_budget(*args, **kwargs):
        calls.append(1)
        return budget_reader(*args, **kwargs)
    monkeypatch.setattr(rollups, "_budget_rows_by_project", measured_budget)
    for amount, expected in ((110, 110), (80, 100)):
        after = {**leaf, "split_amount": amount}
        count = len(calls)
        patch = compute_financial_patch(inputs, derive_edit_impact(leaf, after, "split_amount"))
        assert len(calls) - count == 1
        assert patch.result[0]["project-1"].incurred == Decimal(expected)
        assert patch.changed_project_ids == ("project-1",)
        inputs, leaf = patch.inputs, after
    assert original.flow_rows == [_flow(90, "a")]
    note = compute_financial_patch(inputs, derive_edit_impact(leaf, {**leaf, "remark": "note"}, "remark"))
    assert note.result is None and note.inputs is inputs and not note.changed_project_ids
    empty = replace(inputs, project_ids=(), flow_rows=[])
    assert compute_financial_patch(empty, derive_edit_impact(leaf, leaf, "remark")).inputs is empty
    with pytest.raises(ValueError, match="old leaf contribution"):
        compute_financial_patch(inputs, derive_edit_impact({**leaf, "split_amount": 999},
                                                         {**leaf, "split_amount": 12}, "split_amount"))
    with pytest.raises(ValueError, match="identity"):
        derive_edit_impact(leaf, {**leaf, "row_id": "other"}, "split_amount")
    with pytest.raises(ValueError, match="another organization"):
        compute_financial_patch(replace(inputs, org_id="foreign"), derive_edit_impact(leaf, leaf, "remark"))


@pytest.mark.parametrize("field,changes", [
    ("recognized_project_name", {"project_id": "peer", "contract_ids_json": "[]"}),
    ("recognized_cost_code", {"cost_code": "01-10-0020"}),
    ("include_in_dynamic", {"include_in_dynamic": "no"}),
])
def test_leaf_patch_matches_fresh_inputs_for_group_and_membership_changes(field, changes):
    from business_api.financial_edit import compute_financial_patch, derive_edit_impact

    peer = {**_flow(6000), "project_id": "peer"}
    inputs = asyncio.run(load_project_financial_inputs(_FinancialCursor(
        contracts=[_contract("a", 100)], flows=[_flow(90, "a"), peer]), ("project-1", "peer")))
    before = {"org_id": "local", "source_key": "speed", "record_key": "r1", "row_id": "leaf",
              "project_id": "project-1", "cost_code": CODE, "contract_ids_json": '["a"]',
              "include_in_dynamic": "yes", "split_amount": 90}
    after = {**before, **changes}
    original = deepcopy(inputs)
    patch = compute_financial_patch(inputs, derive_edit_impact(before, after, field))
    rows = [peer]
    if after["include_in_dynamic"] == "yes":
        rows.append({"project_id": after["project_id"], "cost_code": after["cost_code"],
                     "contract_ids_json": after["contract_ids_json"], "paid_amount": 90, "row_count": 1})
    assert patch.result == compute_project_financial_facts(replace(inputs, flow_rows=rows))
    assert inputs == original
    assert patch.changed_project_ids == (("peer", "project-1") if field == "recognized_project_name" else ("project-1",))


def test_unassigned_flow_does_not_disappear_under_contract_commitment():
    facts = _load(contracts=[_contract("a", 1000)],
                  flows=[_flow(200, "a"), _flow(300)])
    assert facts.incurred == Decimal("1300")
    assert facts.pending == Decimal("700")
    assert facts.dynamic == Decimal("2000")


@pytest.mark.parametrize("line_id,code,amount", [(None, "", None), ("placeholder", "", None)])
def test_unallocated_header_and_empty_placeholder_do_not_contribute(line_id, code, amount):
    contract = _contract("unallocated", 10000)
    contract.update(line_id=line_id, scope_cost_code=code, split_amount=amount)
    assert _load(contracts=[contract]).incurred == 0


@pytest.mark.parametrize("amount", [8000, 12000])
def test_contract_uses_explicit_allocation_without_filling_or_capping(amount):
    contract = _contract("allocated", amount)
    contract["contract_amount"] = 10000
    assert _load(contracts=[contract]).incurred == Decimal(amount)


def test_unknown_contract_code_does_not_fall_back_to_known_parent_or_name():
    contract = _contract("Scope", 575, code="01-10-9999")
    facts = _load(contracts=[contract])
    unknown = next(row for row in facts.cost_codes if row["cost_code"] == "(unrecognized)")
    assert unknown["own_contract_amount"] == 575
    assert facts.incurred == 575


@pytest.mark.parametrize("automatic", [3000, 7000])
def test_mixed_manual_and_automatic_allocations_are_never_rebalanced(automatic):
    manual = _contract("same", 5000)
    other = _contract("same", automatic, code="01-10-0020")
    manual["contract_amount"] = other["contract_amount"] = 10000
    manual["line_raw_json"] = {"user_edited": True}
    assert _load(contracts=[manual, other]).incurred == Decimal(5000 + automatic)


@pytest.mark.parametrize("value", ["0", "-25", "75", "150"])
def test_new_manual_incurred_lock_preserves_automatic_and_paid_values(value):
    facts = _load(flows=[_flow(100)], overrides=[{
        "project_id": "project-1", "cost_code": CODE, "field_key": "incurred_manual",
        "override_value": value, "revision": 1,
    }])
    by_code = {row["cost_code"]: row for row in facts.cost_codes}
    assert facts.incurred == Decimal(value)
    assert facts.paid == 100
    assert by_code[CODE]["automatic_incurred_amount"] == 100
    assert by_code[CODE]["incurred_manual_active"] is True
    assert by_code[CODE]["incurred_amount"] == float(value)
    assert by_code["01-00-0000"]["incurred_amount"] == float(value)
    assert sum(row["footer_incurred_amount"] for row in facts.cost_codes) == float(value)


def test_locked_parent_keeps_its_value_while_children_remain_independent():
    facts = _load(flows=[_flow(100)], overrides=[
        {"project_id": "project-1", "cost_code": CODE, "field_key": "incurred_manual",
         "override_value": "200", "revision": 1},
        {"project_id": "project-1", "cost_code": "01-10-0000", "field_key": "incurred_manual",
         "override_value": "50", "revision": 1},
    ])
    by_code = {row["cost_code"]: row for row in facts.cost_codes}
    assert by_code[CODE]["incurred_amount"] == 200
    assert by_code["01-10-0000"]["incurred_amount"] == 50
    assert by_code["01-00-0000"]["incurred_amount"] == 50
    assert facts.incurred == 50


def test_historical_incurred_override_remains_inactive():
    facts = _load(flows=[_flow(100)], overrides=[{
        "project_id": "project-1", "cost_code": CODE, "field_key": "incurred",
        "override_value": "999", "revision": 1,
    }])
    assert facts.incurred == 100


def test_manual_incurred_without_flows_uses_effective_footer_contributions():
    from costflow.services.project_fact_views import _build_empty_flow_cost_code_rows

    facts = _load(overrides=[{
        "project_id": "project-1", "cost_code": CODE, "field_key": "incurred_manual",
        "override_value": "75", "revision": 1,
    }])
    rows = _build_empty_flow_cost_code_rows({"facts": {row["cost_code"]: row for row in facts.cost_codes}})
    assert facts.incurred == 75
    assert sum(row["values"]["footer_own"]["subject_incurred_dynamic_cost"] for row in rows) == 75


def test_unknown_leaf_is_unclassified_before_ancestor_rollup():
    facts = _load(flows=[_flow("4636.23"), _flow("3093.41", code="01-10-9999")])
    by_code = {row["cost_code"]: row for row in facts.cost_codes}
    assert by_code["(unrecognized)"]["own_incurred_amount"] == 3093.41
    assert by_code["01-10-0000"]["incurred_amount"] == 4636.23
    assert by_code["01-00-0000"]["incurred_amount"] == 4636.23
    assert "01-10-9999" not in by_code
    assert facts.incurred == Decimal("7729.64")


def test_each_contract_keeps_its_own_overrun_and_unpaid_commitment():
    facts = _load(contracts=[_contract("a", 500), _contract("b", 500)],
                  flows=[_flow(700, "a"), _flow(200, "b")])
    assert facts.incurred == Decimal("1200")
    assert facts.paid == Decimal("900")


@pytest.mark.parametrize("off_amount,expected", [(300, 1000), (700, 1300)])
def test_linked_off_process_cost_is_inside_contract_max_once(off_amount, expected):
    facts = _load(contracts=[_contract("a", 1000)], flows=[_flow(600, "a")],
                  off_process=[_off_process(off_amount, "a", paid=50)])
    assert facts.incurred == Decimal(expected)
    assert facts.paid == Decimal("650")


def test_parent_contract_scope_does_not_count_child_actual_cost_twice():
    facts = _load(contracts=[_contract("a", 1000, code="01-10-0000")],
                  flows=[_flow(600, "a")], off_process=[_off_process(200, "a")])
    assert facts.incurred == Decimal("1000")
    by_code = {row["cost_code"]: row for row in facts.cost_codes}
    assert by_code[CODE]["own_incurred_amount"] == 800
    assert by_code["01-10-0000"]["own_incurred_amount"] == 200
    assert by_code["01-10-0000"]["incurred_amount"] == 1000


@pytest.mark.parametrize("scope", ["01-00-0000", "01-10-0000"])
def test_manual_pending_and_unassigned_refund_remain_authoritative(scope):
    facts = _load(contracts=[_contract("a", 1000)], flows=[_flow(500, "a"), _flow(-100)],
                  off_process=[_off_process(200)], overrides=[
                       {"project_id": "project-1", "cost_code": scope,
                       "field_key": "unincurred", "override_value": "50", "revision": 2}])
    assert facts.incurred == Decimal("1100")
    assert facts.pending == Decimal("50")
    assert facts.dynamic == Decimal("1150")


@pytest.mark.parametrize("scope", ["01-00-0000", "01-10-0000"])
@pytest.mark.parametrize("manual", [-50, 0])
def test_explicit_nonpositive_manual_pending_is_not_clamped_on_its_active_subject(scope, manual):
    facts = _load(flows=[_flow(100)], overrides=[
         {"project_id": "project-1", "cost_code": scope,
          "field_key": "unincurred", "override_value": str(manual), "revision": 2}])
    rows = {row["cost_code"]: row for row in facts.cost_codes}
    assert rows[scope]["pending_amount"] == manual
    assert rows[scope]["pending_override_value"] == str(manual)
    assert rows[scope]["dynamic_amount"] == 100 + manual
    assert rows[CODE]["pending_amount"] is None
    assert rows[CODE]["incurred_amount"] == 100


def test_unsigned_foreign_and_unassigned_costs_do_not_reduce_other_commitments():
    facts = _load(contracts=[_contract("a", 1000), _contract("unsigned", 900, status="在投标中"),
                            _contract("foreign", 800, project="project-2")],
                  flows=[_flow(50, "unsigned"), _flow(75, "foreign")],
                  off_process=[_off_process(-25)])
    assert facts.incurred == Decimal("1100")


def test_legacy_losing_award_keeps_paid_cost_and_signed_payment_is_counted_once():
    misclassified = _contract("losing", 900, status="won")
    misclassified["contract_raw_json"] = {"award_status": "won", "raw": {"award_status": "Not awarded"}}
    facts = _load(contracts=[_contract("signed", 100, status="Awarded"), misclassified],
                  flows=[_flow(25, "signed"), _flow(37, "losing")])
    assert facts.incurred == Decimal("137")
    assert facts.paid == Decimal("62")


@pytest.mark.parametrize(("amount", "expected"), [(40, "100"), (75, "25"), (None, "25")])
def test_ordinary_import_financial_inputs_require_detail_and_header_to_reconcile(amount, expected):
    first, second = _contract("file", 60), _contract("file", amount, code="01-10-0020")
    evidence = {
        "_ordinary_contract_file": True, "award_status": "won",
        "raw": {"award_status": "Awarded"}, "details": [{"cost_code": CODE}, {"cost_code": "01-10-0020"}],
    }
    for line in (first, second):
        line.update(contract_amount=100, award_status="won", contract_raw_json=evidence)
    facts = _load(contracts=[first, second], flows=[_flow(25, "file")])
    assert facts.incurred == Decimal(expected)
    assert facts.paid == Decimal("25")


def test_multiple_contract_code_allocations_use_the_most_specific_scope():
    parent = _contract("a", 400, code="01-10-0000")
    child = _contract("a", 600)
    parent["contract_amount"] = child["contract_amount"] = 1000
    facts = _load(contracts=[parent, child],
                  flows=[_flow(700, "a"), _flow(200, "a", code="01-10-0020")])
    assert facts.incurred == Decimal("1100")
    assert facts.paid == Decimal("900")


def test_duplicate_import_attribution_retains_existing_contract_deduplication():
    first, duplicate = _contract("a", 1000), _contract("b", 1000)
    first["contract_name"] = duplicate["contract_name"] = "Same imported contract"
    facts = _load(contracts=[first, duplicate], flows=[_flow(1200, "b")])
    assert facts.incurred == Decimal("1200")


def test_missing_contract_split_allocation_fails_visibly_instead_of_guessing():
    flow = _flow(100)
    flow["contract_ids_json"] = '["a","b"]'
    from business_api.financial_authority import FinancialAuthorityError

    with pytest.raises(FinancialAuthorityError, match="multiple contract"):
        _load(flows=[flow], contracts=[_contract("a", 500), _contract("b", 500)])


@pytest.mark.parametrize("raw_code", ["", "not a dictionary scope"])
def test_unrecognized_signed_contract_is_visible_and_counted_without_rewriting_source(raw_code):
    from costflow.services.project_fact_views import _build_empty_flow_cost_code_rows

    contract = _contract("Unclassified agreement", 800, code=raw_code)
    original = deepcopy(contract)
    facts = _load(contracts=[contract])
    assert contract == original
    assert facts.incurred == Decimal("800")
    unknown = next(row for row in facts.cost_codes if row["cost_code"] == "(unrecognized)")
    assert unknown["own_contract_amount"] == 800
    rows = _build_empty_flow_cost_code_rows({"facts": {row["cost_code"]: row for row in facts.cost_codes}})
    unmatched = [row for row in rows if row["section"] == "unmatched_scope"]
    assert len(unmatched) == 1
    assert unmatched[0]["values"]["cc_code"]
    assert sum(row["values"]["footer_own"]["subject_incurred_dynamic_cost"] for row in rows) == 800


def test_exact_link_to_wholly_unclassified_contract_does_not_duplicate_commitment():
    facts = _load(contracts=[_contract("Unclassified agreement", 800, code="")],
                  flows=[_flow(500, "Unclassified agreement")])
    assert facts.incurred == Decimal("800")


def _source_contract(identity, amount, *, awarded=True, date="2026-01-01"):
    from costflow.services.contract_source_records import mapped_contract_packets
    mapped = {
        "source_identity": ["tenant", "international", "base", "table", identity],
        "raw_record": {"record_id": identity, "fields": {"Final": amount}},
        "issues": [], "eligible": True, "vendor_id": "supplier-1", "vendor_name": "Supplier",
        "project_id": "project-1", "projects": [{"project_id": "project-1", "project_name": "Project"}],
        "amount": str(amount), "awarded": awarded, "change_order": False,
        "scope": ["Scope"], "date_utc": date, "codes": [CODE],
        "details": [{"project_id": "project-1", "code": CODE, "amount": str(amount),
                     "basis": "source_single_project_single_code"}],
    }
    (packet,) = mapped_contract_packets([mapped], {CODE})
    contract = packet["source_contract"]
    return {**_contract(contract["contract_id"], amount), "contract_name": "Same Scope",
            "vendor_id": "supplier-1", "vendor_name": "Supplier", "signed_date": date,
            "line_id": contract["details"][0]["line_id"], "contract_raw_json": {"_source_contract": packet}}


def test_actual_financial_loader_counts_only_complete_source_contracts_and_deduplicates_paid():
    eligible = _source_contract("source-a", 100)
    pending = _source_contract("source-b", 900, awarded=False)
    for _ in range(2):
        facts = _load(contracts=[eligible, pending],
                      flows=[_flow(80, eligible["contract_id"]), _flow(50, pending["contract_id"])])
        assert facts.incurred == Decimal("150")
        assert facts.paid == Decimal("130")


def test_actual_financial_loader_keeps_date_distinct_source_contracts_independent():
    first = _source_contract("source-a", 100)
    second = _source_contract("source-b", 100, date="2026-02-01")
    facts = _load(contracts=[first, second], flows=[_flow(120, first["contract_id"])])
    assert facts.incurred == Decimal("220")
    assert facts.paid == Decimal("120")


def test_actual_financial_loader_does_not_count_stale_physical_source_lines():
    row = _source_contract("source-a", 100)
    row["split_amount"] = 500
    facts = _load(contracts=[row], flows=[_flow(80, row["contract_id"])])
    assert facts.incurred == Decimal("80")
