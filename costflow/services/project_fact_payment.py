"""Desktop payment periods built only from published dated cost facts."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.services.project_facts import ReadModelUnavailable

GRANULARITIES = ("month", "week", "half_month", "quarter")
FINANCIAL_CONTEXT_KEYS = frozenset({"amounts_by_project", "amount_cost_code_keys_by_project",
                                    "budget_total_by_project", "incurred_total_by_project"})


def project_payment_facts(payload):
    """Expand compact payment display values from the same verified project facts."""
    facts = payload.get("payment_facts") or {}
    flow_marker = facts.get("flow_events_schema")
    if flow_marker is not None:
        if flow_marker != "project_leaf_payment.v1":
            raise ReadModelUnavailable("payment flow event schema is unsupported")
        sources = payload.get("source_records") or []
        flows = []
        for leaf in payload.get("leaves") or ():
            index = leaf.get("source_index")
            if type(index) is not int or not 0 <= index < len(sources):
                raise ReadModelUnavailable("payment flow source identity is invalid")
            flows.append({**sources[index], **leaf})
        events = project_leaf_payment_events(flows, project_id=payload.get("project_id"))
        facts = {key: value for key, value in facts.items() if key != "flow_events_schema"} | {
            "events": [[project, code, paid_at.isoformat(), amount] for project, code, paid_at, amount in events]
                       + list(facts.get("events") or ())}
    marker = facts.get("financial_context_schema")
    if marker is None:
        return facts
    if marker != "project_values.v1":
        raise ReadModelUnavailable("payment financial context schema is unsupported")
    scope = payload.get("scope") or {}
    dictionaries = {str(row["code"]): {"description": str(row.get("description") or "").strip()}
                    for row in scope.get("cost_code_rows") or ()}
    projects = tuple(facts.get("project_ids") or ())
    if projects != (payload.get("project_id"),):
        raise ReadModelUnavailable("payment financial context is outside the project")
    amounts, budgets, incurred = payment_financial_values(scope.get("project_financial_rows") or (),
        project_ids=projects, dictionaries=dictionaries)
    if amounts is None:
        raise ReadModelUnavailable("payment financial authority is incomplete")
    context = facts.get("context") or {}
    if FINANCIAL_CONTEXT_KEYS.intersection(context):
        raise ReadModelUnavailable("payment financial context duplicates canonical values")
    return {key: value for key, value in facts.items() if key != "financial_context_schema"} | {
        "context": {**context, "amounts_by_project": _legacy_payment_amounts(amounts),
                    "amount_cost_code_keys_by_project": _payment_amount_code_keys(amounts),
                    "budget_total_by_project": budgets, "incurred_total_by_project": incurred}}


def _payment_date(value):
    digits = re.sub(r"\D", "", _text(value))[:8]
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


def project_leaf_payment_events(flows, *, project_id):
    """Apply the existing SQL grouping and date rules to verified leaf values."""
    groups = {}
    identities = set()
    for flow in flows:
        if flow.get("is_off_process"):
            continue
        identity = flow.get("row_id")
        if not identity or identity in identities or flow.get("project_id") != project_id:
            raise ReadModelUnavailable("payment flow identity is ambiguous or outside the project")
        identities.add(identity)
        if flow.get("include_in_dynamic") != "yes":
            continue
        if "payment_cost_code" not in flow or "payment_dynamic_override" not in flow:
            raise ReadModelUnavailable("payment flow grouping authority is missing")
        key = tuple(flow.get(field) for field in ("payment_cost_code", "request_no", "flow_type",
                                                 "flow_status", "payment_dynamic_override"))
        if any(value is not None and not isinstance(value, str) for value in key):
            raise ReadModelUnavailable("payment flow grouping authority is invalid")
        try:
            amount = Decimal(str(flow["split_amount"]))
            if not amount.is_finite():
                raise ValueError("nonfinite")
        except (KeyError, ValueError, InvalidOperation) as exc:
            raise ReadModelUnavailable("payment flow amount is invalid") from exc
        groups[key] = groups.get(key, Decimal(0)) + amount
    events = []
    for (code, request_no, *_), amount in groups.items():
        paid_at = _payment_date(request_no)
        if paid_at:
            events.append((project_id, _text(code) or UNCATEGORIZED_COST_CODE_BUCKET_ID, paid_at, _float(amount)))
    return events


def payment_widget_from_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Expand dated authority locally; preserve legacy widget/display contracts."""
    if facts.get("schema_version") != "project_payment_facts.v1":
        raise ReadModelUnavailable("project payment facts schema is unsupported")
    projects = tuple(str(value) for value in facts.get("project_ids") or ())
    if not projects or len(set(projects)) != len(projects):
        raise ReadModelUnavailable("project payment scope is invalid")
    events = []
    for raw in facts.get("events") or ():
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            raise ReadModelUnavailable("project payment event is malformed")
        project_id, code, paid_at, amount = raw
        if project_id not in projects or not str(code):
            raise ReadModelUnavailable("project payment event is out of scope")
        try:
            parsed_date, parsed_amount = date.fromisoformat(str(paid_at)), float(amount)
        except (TypeError, ValueError) as exc:
            raise ReadModelUnavailable("project payment event is invalid") from exc
        if not math.isfinite(parsed_amount):
            raise ReadModelUnavailable("project payment amount is not finite")
        events.append((project_id, str(code), parsed_date, parsed_amount))
    semantic = _timelines_by_granularity(events)
    timelines_by_granularity = {}
    for granularity, timelines in semantic.items():
        legacy = {project_id: _legacy_payment_timeline(timeline, granularity=granularity)
                  for project_id, timeline in timelines.items()}
        timelines_by_granularity[granularity] = (
            legacy.get(projects[0], _empty_timeline(projects[0])) if len(projects) == 1 else legacy)
    return {
        **dict(facts.get("context") or {}),
        "schema_version": "payment_widget.v1", "semantic_contract_version": "system_identity.v1",
        "granularity": "month", "timelines": timelines_by_granularity["month"],
        "timelines_by_granularity": timelines_by_granularity,
    }


def _empty_timeline(project_id: str) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "months": [],
        "by_code": {},
        "code_total": {},
    }

def _legacy_payment_timeline(
    timeline: Mapping[str, Any],
    *,
    granularity: str,
) -> dict[str, Any]:
    periods = [
        _legacy_payment_period(period, granularity=granularity)
        for period in timeline.get("months") or ()
    ]
    by_code: dict[str, dict[str, float]] = {}
    for code, values in dict(timeline.get("by_code") or {}).items():
        legacy_code = "(未识别)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)
        by_code[legacy_code] = {
            _legacy_payment_period(period, granularity=granularity): float(amount or 0.0)
            for period, amount in dict(values).items()
        }
    return {
        "project_id": str(timeline.get("project_id") or ""),
        "months": periods,
        "period_keys": [str(period) for period in timeline.get("months") or ()],
        "by_code": by_code,
        "cost_code_keys": {
            ("(未识别)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)): str(code)
            for code in dict(timeline.get("by_code") or {})
        },
        "code_total": {
            ("(未识别)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)): float(
                amount or 0.0
            )
            for code, amount in dict(timeline.get("code_total") or {}).items()
        },
    }

def _legacy_payment_period(value: object, *, granularity: str) -> str:
    text = str(value or "")
    if granularity != "half_month":
        return text
    match = re.fullmatch(r"(\d{2}M\d+)H([12])", text)
    if match is None:
        return text
    return f"{match.group(1)}{'上' if match.group(2) == '1' else '下'}"

def _timelines(
    events: Sequence[tuple[str, str, date, float]], *, granularity: str
) -> dict[str, dict[str, Any]]:
    return _timelines_by_granularity(events, granularities=(granularity,))[granularity]

def _timelines_by_granularity(
    events: Sequence[tuple[str, str, date, float]],
    *,
    granularities: Sequence[str] = GRANULARITIES,
) -> dict[str, dict[str, dict[str, Any]]]:
    clean_granularities = tuple(dict.fromkeys(granularities))
    grouped: dict[str, dict[str, dict[str, dict[str, float]]]] = {
        granularity: {} for granularity in clean_granularities
    }
    project_ranges: dict[str, tuple[date, date]] = {}
    for project_id, code, paid_at, amount in events:
        old_range = project_ranges.get(project_id)
        project_ranges[project_id] = (
            (paid_at, paid_at)
            if old_range is None
            else (min(old_range[0], paid_at), max(old_range[1], paid_at))
        )
        for granularity in clean_granularities:
            period = _period_key(paid_at, granularity)
            by_period = grouped[granularity].setdefault(project_id, {}).setdefault(code, {})
            by_period[period] = round(by_period.get(period, 0.0) + amount, 2)
    output: dict[str, dict[str, dict[str, Any]]] = {}
    for granularity, by_project in grouped.items():
        timelines: dict[str, dict[str, Any]] = {}
        for project_id, codes in by_project.items():
            first, last = project_ranges[project_id]
            periods = _period_range(first, last, granularity)
            # The axis is complete, but values describe only sourced periods.
            # Desktop display/export expands absent combinations to blank/zero;
            # actual zero events and payment/refund sums of zero remain present.
            by_code = {
                code: {period: round(amount, 2) for period, amount in values.items()}
                for code, values in codes.items()
            }
            timelines[project_id] = {
                "project_id": project_id,
                "months": periods,
                "by_code": by_code,
                "code_total": {
                    code: round(sum(values.values()), 2) for code, values in by_code.items()
                },
            }
        output[granularity] = timelines
    return output

def _period_key(value: date, granularity: str) -> str:
    if granularity == "quarter":
        return f"{value.year % 100}Q{(value.month - 1) // 3 + 1}"
    if granularity == "week":
        iso = value.isocalendar()
        return f"{iso.year % 100}W{iso.week:02d}"
    if granularity == "half_month":
        return f"{value.year % 100}M{value.month}H{1 if value.day <= 15 else 2}"
    return f"{value.year % 100}M{value.month}"

def _period_range(first: date, last: date, granularity: str) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    current = first
    while current <= last:
        key = _period_key(current, granularity)
        if key not in seen:
            seen.add(key)
            values.append(key)
        current += timedelta(days=1)
    return values
def payment_financial_values(rows, *, project_ids, dictionaries):
    """Present verified financial facts using the server's existing amount rules."""
    from costflow.cost_logic import classify_fee_category
    from costflow.cost_rollup import code_ancestors, code_level
    from costflow.services.project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION

    if len(rows) != len(project_ids):
        return None, {}, {}
    amounts: dict[str, dict[str, dict[str, Any]]] = {}
    budget_totals: dict[str, float] = {}
    incurred_totals: dict[str, float] = {}
    dictionary_codes = list(dictionaries)
    parent_codes = {
        ancestor
        for code in dictionary_codes
        for ancestor in code_ancestors(code)
        if ancestor in dictionaries
    }
    for row in rows:
        project_id = _text(row.get("project_id"))
        values = row.get("values")
        if (
            project_id not in project_ids
            or not isinstance(values, Mapping)
            or values.get("financial_authority_profile") != "calculation_2_2_0_p1"
            or values.get("financial_by_cost_code_schema_version")
            != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
            or not isinstance(values.get("financial_by_cost_code"), list)
        ):
            return None, {}, {}
        facts = {
            _text(fact.get("cost_code")): dict(fact)
            for fact in values["financial_by_cost_code"]
            if isinstance(fact, Mapping) and _text(fact.get("cost_code"))
        }
        project_amounts: dict[str, dict[str, Any]] = {}
        # ``all_codes`` carries the complete dictionary for empty-row rendering.
        # Amount maps stay sparse: serializing every zero-valued dictionary code
        # for every project makes an organization Payment page quadratic without
        # adding product information.
        fact_codes = [code for code in dictionary_codes if code in facts]
        for code in [*fact_codes, *[value for value in facts if value not in dictionaries]]:
            fact = facts.get(code, {})
            try:
                fact_level = int(fact.get("level") or code_level(code))
            except (TypeError, ValueError):
                fact_level = code_level(code)
            has_level_value = any(
                _float(fact.get(field))
                for field in (
                    "own_budget_amount",
                    "own_incurred_amount",
                    "dynamic_amount",
                    "pending_amount",
                    "budget_overrun",
                    "budget_surplus",
                )
            )
            has_level_value = has_level_value or bool(fact.get("has_own_budget")) or bool(fact.get("has_budget"))
            if code in parent_codes and not has_level_value:
                continue
            pending_override = fact.get("pending_override_value") if fact_level in {1, 2} else None
            budget = _float(fact.get("own_budget_amount"))
            has_own_budget = (
                bool(fact.get("has_own_budget"))
                if "has_own_budget" in fact
                else bool(budget)
            )
            incurred = _float(fact.get("own_incurred_amount"))
            pending_display = _optional_float(fact.get("pending_amount")) if fact_level in {1, 2} else None
            # Persisted scope facts are authoritative.  ``unincurred`` and
            # ``dynamic`` are only the non-overlapping ownership shape used by
            # legacy consumers: pending belongs to L1 once, while L2/L3 expose
            # their overlapping scope values exclusively through *_display.
            unincurred = (
                float(pending_display)
                if fact_level == 1 and pending_display is not None
                else 0.0
            )
            description = _text(dictionaries.get(code, {}).get("description"))
            project_amounts[_p1_payment_code(code)] = {
                "budget": budget,
                "budget_display": _float(fact.get("budget_amount")),
                "has_budget_display": bool(fact.get("has_budget")),
                "source_budget_amount": fact.get("source_budget_amount"),
                "has_source_budget": bool(fact.get("has_source_budget")),
                "incurred": incurred,
                "unincurred": unincurred if fact_level in {1, 2} else None,
                "unincurred_display": pending_display,
                "overrun_display": (
                    _optional_float(fact.get("budget_overrun"))
                    if fact_level in {1, 2}
                    else None
                ),
                "surplus_display": (
                    _optional_float(fact.get("budget_surplus"))
                    if fact_level in {1, 2}
                    else None
                ),
                "dynamic_display": _float(fact.get("dynamic_amount")),
                "override": (None if pending_override in (None, "") else str(pending_override)),
                "dynamic": round(incurred + unincurred, 2),
                "has_budget": has_own_budget,
                "desc": description,
                "fee_category": classify_fee_category(
                    code,
                    description,
                    _float(fact.get("own_contract_amount")),
                ),
            }
        amounts[project_id] = project_amounts
        budget_totals[project_id] = _float(values.get("summary_budget_amount"))
        incurred_totals[project_id] = _float(values.get("summary_incurred_cost"))
    if set(amounts) != set(project_ids):
        return None, {}, {}
    return amounts, budget_totals, incurred_totals


def _p1_payment_code(code: str) -> str:
    return UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code




def _legacy_payment_amounts(
    amounts: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Keep the released 2.2.3 amount-map keys while adding semantic peers."""

    out: dict[str, dict[str, dict[str, Any]]] = {}
    for project_id, by_code in amounts.items():
        legacy_by_code: dict[str, dict[str, Any]] = {}
        for code, values in by_code.items():
            legacy_code = "(未分类)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else code
            legacy_by_code[str(legacy_code)] = dict(values)
        out[str(project_id)] = legacy_by_code
    return out


def _payment_amount_code_keys(
    amounts: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, str]]:
    return {
        str(project_id): {
            ("(未分类)" if code == UNCATEGORIZED_COST_CODE_BUCKET_ID else str(code)): str(code)
            for code in by_code
        }
        for project_id, by_code in amounts.items()
    }







def _optional_float(value):
    return None if value is None else _float(value)


def _float(value: Any) -> float:
    try:
        return round(float(value or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _text(value: Any) -> str:
    return str(value or "").strip()
