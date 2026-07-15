from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from business_api.financial_authority import FinancialInputs, calculate_financial_facts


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
