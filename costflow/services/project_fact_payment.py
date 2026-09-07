"""Desktop payment periods built only from published dated cost facts."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.services.project_facts import ReadModelUnavailable

GRANULARITIES = ("month", "week", "half_month", "quarter")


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
