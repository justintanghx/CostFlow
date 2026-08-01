"""Build and independently validate Phase 7S event-loop sample evidence."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

EVENT_LOOP_CONTRACT_SCHEMA = "costflow.phase7s.event_loop_contract.v1"
EVENT_LOOP_SAMPLE_CLASSES = (
    "cold_async_publication",
    "direct_user_operation",
    "startup",
    "login",
    "main_interactive",
)

_LIMITS = {
    "cold_async_publication": {
        "p95_ms": 50.0,
        "p99_ms": 150.0,
        "max_ms": 500.0,
    },
    "direct_user_operation": {"max_ms": 150.0},
}
_NON_INTERACTIVE_STAGE_TOKENS = (
    "construct",
    "configure",
    "direct_http",
    "collector",
    "cleanup",
)


def _nearest_rank(ordered: Sequence[float], percentile: float) -> float:
    rank = max(1, math.ceil(percentile * len(ordered)))
    return float(ordered[rank - 1])


def _sample_summary(samples: Sequence[float]) -> dict[str, float]:
    raw = [float(value) for value in samples]
    if not raw or any(not math.isfinite(value) or value < 0 for value in raw):
        raise ValueError("samples must be finite non-negative values")
    ordered = sorted(raw)
    return {
        "p95_ms": _nearest_rank(ordered, 0.95),
        "p99_ms": _nearest_rank(ordered, 0.99),
        "max_ms": ordered[-1],
    }


def _within_budget(sample_class: str, summary: Mapping[str, float]) -> bool:
    return all(
        float(summary.get(statistic, math.inf)) <= maximum
        for statistic, maximum in _LIMITS.get(sample_class, {}).items()
    )


def build_event_loop_contract(
    class_samples: Mapping[str, Sequence[tuple[str, float]]],
) -> dict[str, Any]:
    """Create the five-class evidence block from explicit stage/sample pairs."""
    classes: dict[str, dict[str, Any]] = {}
    for sample_class in EVENT_LOOP_SAMPLE_CLASSES:
        pairs = list(class_samples.get(sample_class, ()))
        stages = [str(stage) for stage, _value in pairs]
        samples = [float(value) for _stage, value in pairs]
        if not samples:
            classes[sample_class] = {
                "sample_class": sample_class,
                "samples_ms": [],
                "sample_stages": [],
                "sample_classes": [],
                "p95_ms": None,
                "p99_ms": None,
                "max_ms": None,
                "max_sample_stage": None,
                "max_sample_class": sample_class,
                "within_budget": False,
            }
            continue
        summary = _sample_summary(samples)
        maximum_index = max(range(len(samples)), key=samples.__getitem__)
        within_budget = _within_budget(sample_class, summary)
        classes[sample_class] = {
            "sample_class": sample_class,
            "samples_ms": samples,
            "sample_stages": stages,
            "sample_classes": [sample_class] * len(samples),
            **summary,
            "max_sample_stage": stages[maximum_index],
            "max_sample_class": sample_class,
            "within_budget": within_budget,
        }
    return {
        "schema": EVENT_LOOP_CONTRACT_SCHEMA,
        "classes": classes,
        "within_budget": all(row["within_budget"] for row in classes.values()),
    }


def validate_event_loop_contract(payload: Any) -> list[str]:
    """Recalculate every class statistic and fail closed on shape or scope drift."""
    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if root.get("schema") != EVENT_LOOP_CONTRACT_SCHEMA:
        failures.append("event-loop contract schema drifted")
    classes = root.get("classes")
    classes = classes if isinstance(classes, dict) else {}
    expected_classes = set(EVENT_LOOP_SAMPLE_CLASSES)
    if set(classes) != expected_classes:
        failures.append("event-loop sample class matrix is incomplete or expanded")

    calculated_budget: dict[str, bool] = {}
    for sample_class in EVENT_LOOP_SAMPLE_CLASSES:
        row = classes.get(sample_class)
        row = row if isinstance(row, dict) else {}
        samples = row.get("samples_ms")
        stages = row.get("sample_stages")
        sample_classes = row.get("sample_classes")
        samples = samples if isinstance(samples, list) else []
        stages = stages if isinstance(stages, list) else []
        sample_classes = sample_classes if isinstance(sample_classes, list) else []
        if (
            not samples
            or len(samples) != len(stages)
            or len(samples) != len(sample_classes)
            or any(not isinstance(stage, str) or not stage for stage in stages)
            or any(value != sample_class for value in sample_classes)
            or row.get("sample_class") != sample_class
        ):
            failures.append(f"event-loop {sample_class} sample binding is invalid")
            continue
        try:
            summary = _sample_summary(samples)
        except (TypeError, ValueError):
            failures.append(f"event-loop {sample_class} samples are invalid")
            continue
        maximum_index = max(
            range(len(samples)),
            key=lambda index: float(samples[index]),
        )
        expected = {
            **summary,
            "max_sample_stage": stages[maximum_index],
            "max_sample_class": sample_class,
        }
        for field, value in expected.items():
            if row.get(field) != value:
                failures.append(f"event-loop {sample_class}.{field} drifted")
        within_budget = _within_budget(sample_class, summary)
        calculated_budget[sample_class] = within_budget
        if row.get("within_budget") is not within_budget:
            failures.append(f"event-loop {sample_class}.within_budget drifted")
        for statistic, maximum in _LIMITS.get(sample_class, {}).items():
            actual = summary[statistic]
            if actual > maximum:
                failures.append(f"event-loop {sample_class}.{statistic}={actual:.3f}>{maximum:.3f}")
        if sample_class in {"cold_async_publication", "direct_user_operation"}:
            for stage in stages:
                normalized = stage.strip().lower()
                if any(token in normalized for token in _NON_INTERACTIVE_STAGE_TOKENS):
                    failures.append(
                        f"event-loop {sample_class} includes non-interactive stage {stage}"
                    )

    expected_root_budget = len(calculated_budget) == len(EVENT_LOOP_SAMPLE_CLASSES) and all(
        calculated_budget.values()
    )
    if root.get("within_budget") is not expected_root_budget:
        failures.append("event-loop contract within_budget drifted")
    return failures
