"""Single authoritative financial formulas shared by server projections."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal("0")


@dataclass(frozen=True)
class FinancialInputs:
    budget: Decimal = ZERO
    contract_commitments: tuple[Decimal, ...] = ()
    attributed_contract_payments: tuple[Decimal, ...] = ()
    noncontract_payments: tuple[Decimal, ...] = ()
    off_process_expenses: tuple[Decimal, ...] = ()
    off_process_payments: tuple[Decimal, ...] = ()
    # Excluded values are accepted only to make the authority boundary explicit:
    # they never participate in any financial fact.
    excluded_contract_commitments: tuple[Decimal, ...] = ()
    excluded_noncontract_payments: tuple[Decimal, ...] = ()
    excluded_off_process_expenses: tuple[Decimal, ...] = ()
    excluded_off_process_payments: tuple[Decimal, ...] = ()


@dataclass(frozen=True)
class FinancialFacts:
    budget: Decimal
    incurred: Decimal
    pending: Decimal
    dynamic: Decimal
    paid: Decimal
    remaining: Decimal


def calculate_financial_facts(inputs: FinancialInputs) -> FinancialFacts:
    """Return the immutable server-authoritative project financial facts."""
    contract_incurred = sum(
        (
            max(commitment, payment)
            for commitment, payment in _paired(
                inputs.contract_commitments,
                inputs.attributed_contract_payments,
            )
        ),
        ZERO,
    )
    incurred = (
        contract_incurred
        + sum(inputs.noncontract_payments, ZERO)
        + sum(inputs.off_process_expenses, ZERO)
    )
    paid = (
        sum(inputs.attributed_contract_payments, ZERO)
        + sum(inputs.noncontract_payments, ZERO)
        + sum(inputs.off_process_payments, ZERO)
    )
    return calculate_financial_facts_from_totals(
        budget=inputs.budget,
        incurred=incurred,
        paid=paid,
    )


def calculate_financial_facts_from_totals(
    *, budget: Decimal, incurred: Decimal, paid: Decimal
) -> FinancialFacts:
    """Apply the authority formula to totals already proven by typed source facts."""
    pending = max(budget - incurred, ZERO)
    dynamic = incurred + pending
    return FinancialFacts(
        budget=budget,
        incurred=incurred,
        pending=pending,
        dynamic=dynamic,
        paid=paid,
        remaining=max(dynamic - paid, ZERO),
    )


def _paired(
    commitments: Iterable[Decimal],
    attributed_payments: Iterable[Decimal],
) -> tuple[tuple[Decimal, Decimal], ...]:
    left = tuple(commitments)
    right = tuple(attributed_payments)
    size = max(len(left), len(right))
    return tuple(
        (
            left[index] if index < len(left) else ZERO,
            right[index] if index < len(right) else ZERO,
        )
        for index in range(size)
    )
