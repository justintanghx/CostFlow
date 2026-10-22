"""One revision-bound financial definition shared by every runtime view."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from .currency import BASE_CURRENCY, normalize_currency
from .project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION

SCHEMA_VERSION = "financial_contract.v1"

METRIC_FIELDS = {
    "budget_amount": "summary_budget_amount",
    "dynamic_cost": "summary_dynamic_cost",
    "incurred_cost": "summary_incurred_cost",
    "paid_amount": "summary_paid_amount",
    "pending_cost": "summary_pending_cost",
    "budget_overrun": "summary_budget_overrun",
    "budget_surplus": "summary_budget_surplus",
    "remaining_unpaid": "summary_remaining_payment",
}


class FinancialConsistencyError(ValueError):
    """A fail-closed financial contract error with machine-readable evidence."""

    def __init__(self, message: str, *, evidence: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.evidence = dict(evidence)


def build_financial_contract(
    rollup_rows: Iterable[Mapping[str, Any]],
    *,
    scope_key: str,
) -> dict[str, Any]:
    """Build the immutable project-metric contract for one authorized scope.

    Each project contributes exactly once.  The input is the persisted project
    rollup projection, never a view-specific subtotal or desktop presenter.
    """
    by_project: dict[str, dict[str, Any]] = {}
    budget_warnings: list[dict[str, Any]] = []
    budget_diagnostics: dict[str, Any] = {}
    for raw_row in rollup_rows:
        row = dict(raw_row)
        values = _mapping(row.get("values"))
        project_id = _text(row.get("project_id") or values.get("summary_project_id"))
        # The catalog counter can advance for an unrelated project. Financial
        # identity advances only when this project's authoritative values do.
        revision = _int(values.get("financial_output_revision", row.get("output_revision")))
        fact_schema = values.get("financial_by_cost_code_schema_version")
        if fact_schema is not None and fact_schema != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION:
            raise FinancialConsistencyError(
                "current financial facts use an obsolete budget policy; rebuild required",
                evidence={"metric": "budget_authority_policy", "project_id": project_id},
            )
        if not project_id:
            raise FinancialConsistencyError(
                "financial rollup row has no project identity",
                evidence=_evidence(
                    view="financial_authority",
                    metric="project_identity",
                    scope=scope_key,
                    revision=str(revision),
                    detail_total=1,
                    summary_total=0,
                    record_keys=[],
                ),
            )
        if project_id in by_project:
            prior = by_project[project_id]
            raise FinancialConsistencyError(
                f"duplicate financial rollup for project {project_id}",
                evidence=_evidence(
                    view="financial_authority",
                    metric="project_identity",
                    scope=scope_key,
                    revision=f"{prior['output_revision']}/{revision}",
                    detail_total=2,
                    summary_total=1,
                    record_keys=[project_id],
                ),
            )
        allocation_state = _text(values.get("budget_cost_code_allocation_state"))
        diagnostics = _mapping(values.get("budget_contribution_diagnostics"))
        if diagnostics:
            budget_diagnostics[project_id] = {
                **diagnostics,
                "version_id": _text(values.get("budget_version_id")),
                "output_revision": revision,
            }
        if allocation_state == "incomplete":
            raise FinancialConsistencyError(
                f"project budget allocation is incomplete for {project_id}",
                evidence=_evidence(
                    view="financial_authority",
                    metric="budget_cost_code_allocation",
                    scope=scope_key,
                    revision=str(revision),
                    detail_total=values.get("budget_cost_code_allocation_total"),
                    summary_total=values.get("summary_budget_amount"),
                    record_keys=[project_id],
                ),
            )
        if (
            "budget_source_declared_total" in values
            and "budget_cost_code_allocation_total" in values
        ):
            declared_total = _number(values.get("budget_source_declared_total"))
            calculated_total = _number(
                values.get("budget_cost_code_allocation_total")
            )
            difference = calculated_total - declared_total
            parent_difference_count = len(diagnostics.get("parent_differences") or ())
            if abs(difference) > Decimal("0.01") or parent_difference_count:
                budget_warnings.append(
                    {
                        "code": "budget.declared_total_mismatch",
                        "project_id": project_id,
                        "source_declared_total": _float(declared_total),
                        "calculated_detail_total": _float(calculated_total),
                        "difference": _float(difference),
                        "parent_difference_count": parent_difference_count,
                    }
                )
        by_project[project_id] = {
            "project_id": project_id,
            "output_revision": revision,
            "metrics": {
                metric: _number(values.get(field))
                for metric, field in METRIC_FIELDS.items()
            },
        }

    projects = [by_project[key] for key in sorted(by_project)]
    totals = {
        metric: _float(sum((project["metrics"][metric] for project in projects), Decimal()))
        for metric in METRIC_FIELDS
    }
    identity = {
        "schema_version": SCHEMA_VERSION,
        "currency": BASE_CURRENCY,
        "scope": {
            "scope_key": _text(scope_key),
            "project_ids": [project["project_id"] for project in projects],
        },
        "project_count": len(projects),
        "project_revisions": {
            project["project_id"]: project["output_revision"] for project in projects
        },
        "metrics": totals,
    }
    content_hash = _canonical_hash(identity)
    return {
        **identity,
        "revision": f"financial:{_canonical_hash(identity['project_revisions'])[:24]}",
        "content_hash": content_hash,
        # Additive/backward-compatible advisory metadata.  The outer runtime
        # snapshot hash binds it; released clients that do not know this field
        # continue to validate and display the same financial contract.
        "warnings": sorted(
            budget_warnings,
            key=lambda item: (str(item["project_id"]), str(item["code"])),
        ),
        "budget_diagnostics": budget_diagnostics,
    }


def validate_financial_contract(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy only when revision and content hash match the payload."""
    bound = dict(contract)
    identity = {
        "schema_version": bound.get("schema_version"),
        "currency": normalize_currency(bound.get("currency")),
        "scope": bound.get("scope"),
        "project_count": bound.get("project_count"),
        "project_revisions": bound.get("project_revisions"),
        "metrics": bound.get("metrics"),
    }
    expected_revision = (
        f"financial:{_canonical_hash(identity['project_revisions'])[:24]}"
    )
    if (
        identity["schema_version"] != SCHEMA_VERSION
        or bound.get("revision") != expected_revision
        or bound.get("content_hash") != _canonical_hash(identity)
    ):
        raise FinancialConsistencyError(
            "financial contract identity is invalid",
            evidence=_evidence(
                view="financial_authority",
                metric="contract_identity",
                scope=_text(_mapping(identity["scope"]).get("scope_key")),
                revision=_text(bound.get("revision")),
                detail_total=_text(bound.get("content_hash")),
                summary_total=_canonical_hash(identity),
                record_keys=[
                    str(item)
                    for item in _mapping(identity["scope"]).get("project_ids") or ()
                ][:10],
            ),
        )
    return bound


def compare_financial_contracts(
    contracts: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return deterministic cross-view differences against the first view."""
    ordered = sorted((str(view), dict(contract)) for view, contract in contracts.items())
    if not ordered:
        return []
    _authority_view, authority = ordered[0]
    authority_metrics = _mapping(authority.get("metrics"))
    authority_scope = _mapping(authority.get("scope"))
    authority_project_ids = [str(item) for item in authority_scope.get("project_ids") or ()]
    differences: list[dict[str, Any]] = []
    for view, contract in ordered[1:]:
        metrics = _mapping(contract.get("metrics"))
        for identity_field in ("scope", "revision", "content_hash"):
            expected_identity = authority.get(identity_field)
            actual_identity = contract.get(identity_field)
            if actual_identity == expected_identity:
                continue
            differences.append(
                _evidence(
                    view=view,
                    metric=identity_field,
                    scope=_text(authority_scope.get("scope_key")),
                    revision=_text(contract.get("revision")),
                    detail_total=actual_identity,
                    summary_total=expected_identity,
                    record_keys=authority_project_ids[:10],
                )
            )
        for metric in METRIC_FIELDS:
            expected = _float(_number(authority_metrics.get(metric)))
            actual = _float(_number(metrics.get(metric)))
            if actual == expected:
                continue
            differences.append(
                _evidence(
                    view=view,
                    metric=metric,
                    scope=_text(authority_scope.get("scope_key")),
                    revision=_text(contract.get("revision")),
                    detail_total=actual,
                    summary_total=expected,
                    record_keys=authority_project_ids[:10],
                )
            )
    return differences


def _evidence(
    *,
    view: str,
    metric: str,
    scope: str,
    revision: str,
    detail_total: Any,
    summary_total: Any,
    record_keys: list[str],
) -> dict[str, Any]:
    return {
        "view": view,
        "metric": metric,
        "scope": scope,
        "revision": revision,
        "detail_total": detail_total,
        "summary_total": summary_total,
        "record_keys": list(record_keys),
    }


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        parsed = json.loads(value)
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _number(value: Any) -> Decimal:
    try:
        return Decimal(str(value or "0"))
    except (InvalidOperation, ValueError) as exc:
        raise FinancialConsistencyError(
            f"invalid financial amount {value!r}",
            evidence=_evidence(
                view="financial_authority",
                metric="numeric_value",
                scope="",
                revision="",
                detail_total=value,
                summary_total="numeric",
                record_keys=[],
            ),
        ) from exc


def _float(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01")))


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
