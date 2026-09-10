"""Regression for contract-scoped incurred cost at the authoritative loader."""

import asyncio
import json
from copy import deepcopy
from decimal import Decimal

import pytest

from business_api.project_rollup_jobs import _load_p1_project_financial_facts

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


def test_unassigned_flow_does_not_disappear_under_contract_commitment():
    facts = _load(contracts=[_contract("a", 1000)],
                  flows=[_flow(200, "a"), _flow(300)])
    assert facts.incurred == Decimal("1300")
    assert facts.pending == Decimal("700")
    assert facts.dynamic == Decimal("2000")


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


def test_manual_pending_and_unassigned_refund_remain_authoritative():
    facts = _load(contracts=[_contract("a", 1000)], flows=[_flow(500, "a"), _flow(-100)],
                  off_process=[_off_process(200)], overrides=[
                      {"project_id": "project-1", "cost_code": CODE,
                       "field_key": "unincurred", "override_value": "50", "revision": 2}])
    assert facts.incurred == Decimal("1100")
    assert facts.pending == Decimal("50")
    assert facts.dynamic == Decimal("1150")


def test_explicit_negative_manual_pending_is_not_clamped_on_its_subject():
    facts = _load(flows=[_flow(100)], overrides=[
        {"project_id": "project-1", "cost_code": CODE,
         "field_key": "unincurred", "override_value": "-50", "revision": 2}])
    leaf = next(row for row in facts.cost_codes if row["cost_code"] == CODE)
    assert leaf["pending_amount"] == -50
    assert leaf["dynamic_amount"] == 50


def test_unsigned_foreign_and_unassigned_costs_do_not_reduce_other_commitments():
    facts = _load(contracts=[_contract("a", 1000), _contract("unsigned", 900, status="在投标中"),
                            _contract("foreign", 800, project="project-2")],
                  flows=[_flow(50, "unsigned"), _flow(75, "foreign")],
                  off_process=[_off_process(-25)])
    assert facts.incurred == Decimal("1100")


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
