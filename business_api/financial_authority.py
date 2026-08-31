"""Single authoritative financial formulas shared by server projections."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

ZERO = Decimal("0")
CENT = Decimal("0.01")

P1_DYNAMIC_FLOW_TYPES = frozenset(
    {
        "Speed Lark",
        "Ramp",
        "Payment - Project Expense (Hard Cost)",
    }
)
P1_DYNAMIC_STATUSES = frozenset({"Approved", "Under Review", "Ramp"})
P1_HARD_EXCLUDE_STATUSES = frozenset({"Rejected", "Recalled"})
_TRUE_OVERRIDES = frozenset({"是", "yes", "true", "1", "y", "on"})
_FALSE_OVERRIDES = frozenset({"否", "no", "false", "0", "n", "off"})


class FinancialAuthorityError(RuntimeError):
    """Raised when authoritative financial inputs are incomplete or ambiguous."""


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


@dataclass(frozen=True)
class P1ProjectFinancialFacts:
    """The mature 2.2.0 P1 project facts and their cost-code evidence."""

    budget: Decimal
    incurred: Decimal
    pending: Decimal
    dynamic: Decimal
    paid: Decimal
    remaining: Decimal
    overrun: Decimal
    surplus: Decimal
    cost_codes: tuple[dict[str, Any], ...]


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


def p1_effective_in_dynamic(
    raw_flow_type: Any,
    raw_status: Any,
    override: Any = None,
) -> bool:
    """Mirror the 2.2.0 P1 ``effective_in_dynamic`` decision.

    Cloud mutations accept the English boolean spellings in addition to the
    desktop Chinese values.  Rejected/Recalled is still the first and
    irreversible exclusion, exactly as in the P1 rule.
    """

    flow_type = _p1_display_flow_type(raw_flow_type)
    status = str(raw_status or "").strip() or ("Ramp" if flow_type == "Ramp" else "")
    if status in P1_HARD_EXCLUDE_STATUSES:
        return False
    clean_override = str(override or "").strip().casefold()
    if clean_override in _TRUE_OVERRIDES:
        return True
    if clean_override in _FALSE_OVERRIDES:
        return False
    return flow_type in P1_DYNAMIC_FLOW_TYPES and status in P1_DYNAMIC_STATUSES


def p1_effective_in_dynamic_sql(
    *,
    source_alias: str = "source",
    cell_alias: str = "cell",
) -> str:
    """Return the PostgreSQL predicate equivalent of the P1 pure rule."""

    if not source_alias.isidentifier() or not cell_alias.isidentifier():
        raise ValueError("financial SQL aliases must be identifiers")
    flow_type = (
        f"(case when strpos(lower(btrim({source_alias}.flow_type)), 'speed request') > 0 "
        "then 'Speed Lark' "
        f"when lower(btrim({source_alias}.flow_type))='ramp' then 'Ramp' "
        f"else btrim({source_alias}.flow_type) end)"
    )
    status = (
        f"(case when btrim({source_alias}.status)<>'' "
        f"then btrim({source_alias}.status) "
        f"when lower(btrim({source_alias}.flow_type))='ramp' then 'Ramp' else '' end)"
    )
    override = f"lower(btrim(coalesce({cell_alias}.value,'')))"
    return (
        f"{status} not in ('Rejected','Recalled') and ("
        f"{override} in ('yes','true','1','y','on','是') or ("
        f"{override} not in "
        "('yes','true','1','y','on','是','no','false','0','n','off','否') "
        f"and {flow_type} in "
        "('Speed Lark','Ramp','Payment - Project Expense (Hard Cost)') "
        f"and {status} in ('Approved','Under Review','Ramp')))"
    )


def require_single_current_budget_versions(
    project_ids: Iterable[str],
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """Return zero or one active current version per project.

    A project without a workbook budget is a valid P1 state: its rollup can
    fall back to active legacy budget rows, then to a zero budget.  Two current
    workbook versions are an ambiguous authority state and must fail closed.
    """

    expected = tuple(dict.fromkeys(str(item or "").strip() for item in project_ids))
    grouped: dict[str, list[Mapping[str, Any]]] = {project_id: [] for project_id in expected}
    for row in rows:
        project_id = str(row.get("project_id") or "").strip()
        if project_id not in grouped:
            continue
        if int(row.get("is_current", 1) or 0) != 1:
            continue
        if int(row.get("is_deleted", 0) or 0) != 0:
            continue
        grouped[project_id].append(row)
    invalid = {
        project_id: len(grouped[project_id])
        for project_id in expected
        if len(grouped[project_id]) > 1
    }
    if invalid:
        detail = ", ".join(
            f"{project_id}={count}" for project_id, count in sorted(invalid.items())
        )
        raise FinancialAuthorityError(
            "each project allows at most one active current budget version; "
            f"observed {detail}"
        )
    return {
        project_id: grouped[project_id][0]
        for project_id in expected
        if grouped[project_id]
    }


def calculate_p1_project_financial_facts(
    *,
    budget_amount: Decimal,
    budget_by_code: Mapping[str, Decimal],
    incurred_by_code: Mapping[str, Decimal],
    paid_by_code: Mapping[str, Decimal],
    contract_by_code: Mapping[str, Decimal] | None = None,
) -> P1ProjectFinancialFacts:
    """Apply the exact P1 cost-code hierarchy before producing project totals."""

    from costflow.cost_rollup import (
        budget_leaf_codes,
        code_level,
        hierarchy_rollup,
        sum_three_cols,
        three_cols_by_level,
    )

    own_budget = {
        str(code): _money(value)
        for code, value in budget_by_code.items()
        if str(code)
    }
    own_incurred = {
        str(code): _money(value)
        for code, value in incurred_by_code.items()
        if str(code)
    }
    own_paid = {
        str(code): _money(value)
        for code, value in paid_by_code.items()
        if str(code)
    }
    own_contract = {
        str(code): _money(value)
        for code, value in (contract_by_code or {}).items()
        if str(code)
    }
    project_budget = _money(budget_amount)
    # Mapping membership carries the distinction between an explicit zero
    # budget and no cost-code allocation at all.
    has_canonical_budget = bool(own_budget)
    total_only_budget = bool(project_budget) and not has_canonical_budget

    all_codes = set(own_budget) | set(own_incurred) | set(own_paid) | set(own_contract)
    budget_leaves = budget_leaf_codes(
        {code: float(value) for code, value in own_budget.items()},
        declared_codes=own_budget.keys(),
    )
    rolled_incurred = hierarchy_rollup(
        {
            code: {"incurred": float(own_incurred.get(code, ZERO))}
            for code in all_codes
        },
        target_codes=all_codes,
    )
    rolled_budget = hierarchy_rollup(
        {
            code: {
                "budget": (
                    float(own_budget.get(code, ZERO)) if code in budget_leaves else 0.0
                )
            }
            for code in all_codes
        },
        target_codes=all_codes,
    )
    rolled_budget_presence = hierarchy_rollup(
        {
            code: {"present": 1.0 if code in budget_leaves else 0.0}
            for code in all_codes
        },
        target_codes=all_codes,
    )
    rolled_paid = hierarchy_rollup(
        {code: {"paid": float(own_paid.get(code, ZERO))} for code in all_codes},
        target_codes=all_codes,
    )
    rolled_contract = hierarchy_rollup(
        {
            code: {"contract": float(own_contract.get(code, ZERO))}
            for code in all_codes
        },
        target_codes=all_codes,
    )
    incurred_values = {
        code: values.get("incurred", 0.0)
        for code, values in rolled_incurred.items()
    }
    budget_values = {
        code: values.get("budget", 0.0)
        for code, values in rolled_budget.items()
    }
    budget_presence_values = {
        code: bool(values.get("present", 0.0))
        for code, values in rolled_budget_presence.items()
    }
    paid_values = {
        code: values.get("paid", 0.0)
        for code, values in rolled_paid.items()
    }
    contract_values = {
        code: values.get("contract", 0.0)
        for code, values in rolled_contract.items()
    }
    level_values = three_cols_by_level(
        incurred_values,
        budget_values,
        budget_presence_by_code=budget_presence_values,
        target_codes=all_codes,
    )
    pending_raw, overrun_raw, surplus_raw = sum_three_cols(
        level_values[code][:3]
        for code in level_values
        if code_level(code) == 1
    )

    incurred = _money(sum(own_incurred.values(), ZERO))
    paid = _money(sum(own_paid.values(), ZERO))
    # A mature P1 workbook may carry an authoritative project total even when
    # its snapshot has no recognized cost-code rows.  Keep that total at the
    # project boundary; inventing an allocation would change the workbook's
    # business meaning.  Cost-code rows remain unbudgeted in this case.
    pending = (
        _money(max(project_budget - incurred, ZERO))
        if project_budget and not has_canonical_budget
        else _money(pending_raw)
    )
    dynamic = _money(incurred + pending)
    remaining = _money(max(dynamic - paid, ZERO))
    # The project boundary separately sums L1 overrun and L1 surplus.  This
    # preserves the business meaning that one L1 category may be over budget
    # while another still has a surplus; a net project comparison would hide
    # both facts.
    # A total-only workbook has no approved Cost Code allocation, so only that
    # explicit fallback is evaluated against the authoritative project total.
    overrun = (
        _money(max(dynamic - project_budget, ZERO))
        if project_budget and not has_canonical_budget
        else _money(overrun_raw)
    )
    surplus = (
        _money(max(project_budget - dynamic, ZERO))
        if project_budget and not has_canonical_budget
        else _money(surplus_raw)
    )
    cost_codes = tuple(
        {
            "cost_code": code,
            "level": code_level(code),
            "own_budget_amount": float(
                _money(own_budget.get(code, ZERO) if code in budget_leaves else ZERO)
            ),
            "has_own_budget": code in budget_leaves,
            "own_incurred_amount": float(_money(own_incurred.get(code, ZERO))),
            "own_paid_amount": float(_money(own_paid.get(code, ZERO))),
            "own_contract_amount": float(_money(own_contract.get(code, ZERO))),
            "budget_amount": float(_money(budget_values.get(code))),
            "has_budget": bool(rolled_budget_presence.get(code, {}).get("present", 0.0)),
            "incurred_amount": float(_money(incurred_values.get(code))),
            "paid_amount": float(_money(paid_values.get(code))),
            "contract_amount": float(_money(contract_values.get(code))),
            "pending_amount": (
                None if level_values[code][0] is None else float(_money(level_values[code][0]))
            ),
            "budget_overrun": (
                None
                if total_only_budget
                or code_level(code) != 1
                or level_values[code][1] is None
                else float(_money(level_values[code][1]))
            ),
            "budget_surplus": (
                None
                if total_only_budget
                or code_level(code) != 1
                or level_values[code][2] is None
                else float(_money(level_values[code][2]))
            ),
            "dynamic_amount": float(_money(level_values[code][3])),
        }
        for code in sorted(level_values)
    )
    return P1ProjectFinancialFacts(
        budget=project_budget,
        incurred=incurred,
        pending=pending,
        dynamic=dynamic,
        paid=paid,
        remaining=remaining,
        overrun=overrun,
        surplus=surplus,
        cost_codes=cost_codes,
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


def _p1_display_flow_type(raw_flow_type: Any) -> str:
    flow_type = str(raw_flow_type or "").strip()
    folded = flow_type.casefold()
    if "speed request" in folded:
        return "Speed Lark"
    if folded == "ramp":
        return "Ramp"
    return flow_type


def _money(value: Any) -> Decimal:
    if value in (None, ""):
        return ZERO
    return Decimal(str(value)).quantize(CENT)
