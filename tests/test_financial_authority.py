from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from business_api.financial_authority import (
    FinancialAuthorityError,
    FinancialInputs,
    calculate_financial_facts,
    calculate_p1_project_financial_facts,
    p1_effective_in_dynamic,
    p1_effective_in_dynamic_sql,
    require_single_current_budget_versions,
)


def test_financial_facts_follow_the_single_authoritative_formula() -> None:
    facts = calculate_financial_facts(
        FinancialInputs(
            budget=Decimal("10000"),
            contract_commitments=(),
            attributed_contract_payments=(),
            noncontract_payments=(),
            off_process_expenses=(Decimal("5000"),),
            off_process_payments=(Decimal("1200"), Decimal("800")),
        )
    )

    assert facts.incurred == Decimal("5000")
    assert facts.paid == Decimal("2000")
    assert facts.pending == Decimal("5000")
    assert facts.dynamic == Decimal("10000")
    assert facts.remaining == Decimal("8000")


def test_p1_dynamic_sql_uses_a_psycopg_safe_speed_request_substring_predicate() -> None:
    predicate = p1_effective_in_dynamic_sql()

    assert "strpos(lower(btrim(source.flow_type)), 'speed request') > 0" in predicate
    assert "%" not in predicate


def test_p1_dynamic_sql_does_not_lock_rejected_or_recalled_against_user_yes() -> None:
    predicate = p1_effective_in_dynamic_sql()

    assert "not in ('Rejected','Recalled')" not in predicate


def test_contract_incurred_uses_the_larger_of_commitment_and_attributed_payment() -> None:
    below = calculate_financial_facts(
        FinancialInputs(
            budget=Decimal("10000"),
            contract_commitments=(Decimal("5000"),),
            attributed_contract_payments=(Decimal("4000"),),
        )
    )
    above = calculate_financial_facts(
        FinancialInputs(
            budget=Decimal("10000"),
            contract_commitments=(Decimal("5000"),),
            attributed_contract_payments=(Decimal("6000"),),
        )
    )

    assert below.incurred == Decimal("5000")
    assert above.incurred == Decimal("6000")
    assert above.pending == Decimal("4000")
    assert above.dynamic == Decimal("10000")


def test_remaining_is_clamped_and_excluded_inputs_do_not_enter_any_metric() -> None:
    facts = calculate_financial_facts(
        FinancialInputs(
            budget=Decimal("100"),
            noncontract_payments=(Decimal("30"),),
            off_process_expenses=(Decimal("20"),),
            off_process_payments=(Decimal("150"),),
            excluded_contract_commitments=(Decimal("999"),),
            excluded_noncontract_payments=(Decimal("999"),),
            excluded_off_process_expenses=(Decimal("999"),),
            excluded_off_process_payments=(Decimal("999"),),
        )
    )

    assert facts.incurred == Decimal("50")
    assert facts.pending == Decimal("50")
    assert facts.dynamic == Decimal("100")
    assert facts.paid == Decimal("180")
    assert facts.remaining == Decimal("0")


def test_complex_financial_oracle_covers_all_authoritative_sources() -> None:
    facts = calculate_financial_facts(
        FinancialInputs(
            budget=Decimal("20000"),
            contract_commitments=(Decimal("8000"), Decimal("4000")),
            attributed_contract_payments=(Decimal("6000"), Decimal("5000")),
            noncontract_payments=(Decimal("1500"),),
            off_process_expenses=(Decimal("3000"),),
            off_process_payments=(Decimal("1000"), Decimal("500")),
        )
    )

    assert facts.incurred == Decimal("17500")
    assert facts.paid == Decimal("14000")
    assert facts.pending == Decimal("2500")
    assert facts.dynamic == Decimal("20000")
    assert facts.remaining == Decimal("6000")

    over_budget = calculate_financial_facts(
        FinancialInputs(
            budget=Decimal("15000"),
            contract_commitments=(Decimal("8000"), Decimal("4000")),
            attributed_contract_payments=(Decimal("6000"), Decimal("5000")),
            noncontract_payments=(Decimal("1500"),),
            off_process_expenses=(Decimal("3000"),),
            off_process_payments=(Decimal("1000"), Decimal("500")),
        )
    )
    assert over_budget.pending == Decimal("0")
    assert over_budget.dynamic == Decimal("17500")
    assert over_budget.remaining == Decimal("3500")
    assert over_budget.dynamic - over_budget.budget == Decimal("2500")


def test_off_process_parent_payment_schema_is_fail_closed_before_shape_change() -> None:
    sql = Path("business_api/sql/037_off_process_parent_payments.sql").read_text(encoding="utf-8")
    normalized = " ".join(sql.lower().split())

    assert "off_process_preflight_nonzero" in normalized
    assert "alter table cloud_off_process_cost" in normalized
    assert "off_process_cost_id uuid" in normalized
    assert "cloud_off_process_payments" in normalized
    assert "payment_id uuid" in normalized
    assert "off_process_cost_id uuid" in normalized
    assert "references cloud_off_process_cost(off_process_cost_id)" in normalized
    assert "default gen_random_uuid()" in normalized
    assert "idempotency_key" in normalized
    assert "revision" in normalized
    assert "is_deleted" in normalized
    assert "enable row level security" in normalized
    assert "using (org_id='local')" in normalized
    assert "with check (org_id='local')" in normalized
    assert "revoke delete" in normalized


@pytest.mark.parametrize(
    ("flow_type", "status", "override", "expected"),
    [
        ("Speed Request1", "Under Review", None, True),
        ("Ramp", "", None, True),
        ("Payment - Project Expense (Hard Cost)", "Approved", None, True),
        ("Payment - Entity Expense", "Approved", None, False),
        ("Payment - Entity Expense", "Approved", "是", True),
        ("Payment - Entity Expense", "Approved", "y", True),
        ("Payment - Entity Expense", "Approved", "on", True),
        ("Speed Lark", "Approved", "否", False),
        ("Speed Lark", "Approved", "n", False),
        ("Speed Lark", "Approved", "off", False),
        ("Speed Lark", "Rejected", "是", True),
        ("Ramp", "Recalled", "yes", True),
        ("Payment - Project Expense (Soft Cost)", "Approved", "yes", True),
    ],
)
def test_p1_flow_eligibility_matches_2_2_0_effective_in_dynamic(
    flow_type: str,
    status: str,
    override: str | None,
    expected: bool,
) -> None:
    assert p1_effective_in_dynamic(flow_type, status, override) is expected


def test_p1_pending_is_summed_after_each_second_level_cost_code_is_evaluated() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("200"),
        budget_by_code={
            "01-10-0010": Decimal("100"),
            "02-20-0010": Decimal("100"),
        },
        incurred_by_code={
            "01-10-0010": Decimal("150"),
            "02-20-0010": Decimal("0"),
        },
        paid_by_code={"01-10-0010": Decimal("150")},
    )

    # A project-total formula would produce 50.  The mature P1 rule first
    # computes each L2 bucket (0 + 100), then sums the buckets.
    assert facts.pending == Decimal("100")
    assert facts.incurred == Decimal("150")
    assert facts.dynamic == Decimal("250")
    assert facts.paid == Decimal("150")
    assert facts.remaining == Decimal("100")
    assert facts.overrun == Decimal("50")
    assert facts.surplus == Decimal("0")


def test_p1_project_balance_preserves_the_per_code_owner_rule() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("100"),
        budget_by_code={
            "01-10-0010": Decimal("100"),
            "02-20-0010": Decimal("100"),
        },
        incurred_by_code={
            "01-10-0010": Decimal("50"),
            "02-20-0010": Decimal("50"),
        },
        paid_by_code={},
    )

    assert facts.pending == Decimal("100")
    assert facts.dynamic == Decimal("200")
    # Owner 2026-06-24: pending/overrun/surplus are computed per Cost Code
    # leaf and parent/project values are sums of those leaf results.  The
    # workbook total remains the displayed project budget, but it must not
    # replace the cost-code allocation when deriving these three columns.
    assert facts.overrun == Decimal("0")
    assert facts.surplus == Decimal("0")


def test_p1_project_balance_sums_l1_overrun_and_surplus_separately() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("200"),
        budget_by_code={
            "01-10-0010": Decimal("100"),
            "06-10-0010": Decimal("100"),
        },
        incurred_by_code={
            "01-10-0010": Decimal("150"),
            "06-10-0010": Decimal("50"),
        },
        paid_by_code={},
    )

    # Pending fills the under-budget L1 to its budget, while the other L1
    # remains over budget. L2 exposes its scope; L3 has no variance.
    assert facts.overrun == Decimal("50")
    assert facts.surplus == Decimal("0")
    by_code = {row["cost_code"]: row for row in facts.cost_codes}
    assert by_code["01-00-0000"]["budget_overrun"] == 50.0
    assert by_code["01-10-0000"]["budget_overrun"] == 50.0
    assert by_code["01-10-0010"]["budget_overrun"] is None


def test_p1_keeps_a_total_only_workbook_budget_at_the_project_boundary() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("1000"),
        budget_by_code={},
        incurred_by_code={"01-10-0010": Decimal("250")},
        paid_by_code={"01-10-0010": Decimal("200")},
    )

    # 2.2.0 P1 treats the workbook total as authoritative for the project.
    # There is no approved basis to fabricate a cost-code allocation.
    assert facts.budget == Decimal("1000")
    assert facts.incurred == Decimal("250")
    assert facts.pending == Decimal("750")
    assert facts.dynamic == Decimal("1000")
    assert facts.paid == Decimal("200")
    assert facts.remaining == Decimal("800")
    assert facts.overrun == Decimal("0")
    assert facts.surplus == Decimal("0")
    assert facts.cost_codes[0]["budget_amount"] == 0.0
    assert facts.cost_codes[0]["budget_overrun"] is None
    assert facts.cost_codes[0]["budget_surplus"] is None


def test_p1_treats_an_explicit_zero_cost_code_budget_as_canonical() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("0"),
        budget_by_code={"01-10-0010": Decimal("0")},
        incurred_by_code={"01-10-0010": Decimal("25")},
        paid_by_code={"01-10-0010": Decimal("25")},
    )

    assert facts.budget == Decimal("0")
    assert facts.pending == Decimal("0")
    assert facts.dynamic == Decimal("25")
    assert facts.overrun == Decimal("25")
    assert facts.surplus == Decimal("0")
    by_code = {row["cost_code"]: row for row in facts.cost_codes}
    assert by_code["01-10-0010"]["own_budget_amount"] == 0.0
    assert by_code["01-10-0010"]["has_own_budget"] is True
    assert by_code["01-10-0010"]["has_budget"] is True
    assert by_code["01-00-0000"]["has_budget"] is True


def test_p1_cost_code_facts_separate_own_values_from_hierarchy_rollups() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("100"),
        budget_by_code={
            "01-00-0000": Decimal("0"),
            "01-10-0000": Decimal("0"),
            "01-10-0010": Decimal("100"),
        },
        incurred_by_code={
            "01-00-0000": Decimal("0"),
            "01-10-0000": Decimal("0"),
            "01-10-0010": Decimal("80"),
        },
        paid_by_code={
            "01-00-0000": Decimal("0"),
            "01-10-0000": Decimal("0"),
            "01-10-0010": Decimal("70"),
        },
        contract_by_code={
            "01-00-0000": Decimal("0"),
            "01-10-0000": Decimal("0"),
            "01-10-0010": Decimal("75"),
        },
    )

    by_code = {str(row["cost_code"]): row for row in facts.cost_codes}
    assert by_code["01-00-0000"]["own_budget_amount"] == 0.0
    # Explicit source zero is preserved; the child remains 100 separately.
    assert by_code["01-00-0000"]["budget_amount"] == 0.0
    assert by_code["01-10-0010"]["budget_amount"] == 100.0
    assert by_code["01-00-0000"]["own_incurred_amount"] == 0.0
    assert by_code["01-00-0000"]["incurred_amount"] == 80.0
    assert by_code["01-00-0000"]["own_contract_amount"] == 0.0
    assert by_code["01-00-0000"]["contract_amount"] == 75.0
    assert by_code["01-10-0010"]["own_paid_amount"] == 70.0
    assert by_code["01-10-0010"]["paid_amount"] == 70.0


def test_current_budget_version_allows_a_missing_workbook_version() -> None:
    assert require_single_current_budget_versions(("project-1",), []) == {}


def test_current_budget_version_is_fail_closed_when_duplicated() -> None:
    with pytest.raises(
        FinancialAuthorityError,
        match="at most one active current budget version",
    ):
        require_single_current_budget_versions(
            ("project-1",),
            [{"project_id": "project-1"}, {"project_id": "project-1"}],
        )
