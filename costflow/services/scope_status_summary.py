"""Revision-bound fixed status summary identity for one runtime scope."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from .financial_contract import validate_financial_contract

ORG_SCOPE_KEY = "__org__"
SCHEMA_VERSION = "scope_status_summary.v1"
# These pages have independent source rows even when this project's cost calculation is off.
HIDDEN_PROJECT_SOURCE_VIEWS = frozenset({
    "contract_ledger", "cost_code_dict", "cost_report", "metrics", "off_process_cost", "project_budget",
})


class ScopeStatusSummaryError(ValueError):
    """The fixed status summary cannot be trusted for the requested scope."""


def build_flow_only_status_summary(*, scope_key, authorized_project_ids, flow_identity, view_key=""):
    """A complete FLOW identity with explicitly unavailable financial totals."""
    scope, projects = _validated_scope(scope_key, authorized_project_ids)
    if (flow_identity.get("scope_key") != scope or
            _canonical_project_ids(flow_identity.get("authorized_project_ids") or ()) != projects):
        raise ScopeStatusSummaryError("scope status flow scope identity mismatch")
    identity = {"schema_version": "scope_status_flow_only.v1",
        "scope": {"scope_key": scope, "authorized_project_ids": list(projects)},
        "flow_projection_revision": _required_revision(flow_identity.get("flow_projection_revision")),
        "flow_count": _nonnegative_int(flow_identity.get("flow_count")), "financial_state": "unavailable"}
    if view_key:
        if view_key not in HIDDEN_PROJECT_SOURCE_VIEWS:
            raise ScopeStatusSummaryError("this view requires a financial publication")
        identity["view_key"] = view_key
    return {**identity, "content_hash": _canonical_hash(identity)}


def validate_flow_only_status_summary(summary, *, scope_key, flow_revision, view_key=""):
    if not isinstance(summary, Mapping):
        raise ScopeStatusSummaryError("flow-only status summary is missing")
    scope = _mapping(summary.get("scope"))
    expected = build_flow_only_status_summary(scope_key=scope_key, view_key=view_key,
        authorized_project_ids=scope.get("authorized_project_ids") or (), flow_identity={
            **scope, "flow_projection_revision": flow_revision, "flow_count": summary.get("flow_count")})
    if dict(summary) != expected:
        raise ScopeStatusSummaryError("flow-only status summary identity is invalid")
    return expected


def build_scope_status_summary(
    *,
    scope_key: str,
    authorized_project_ids: Sequence[str],
    flow_identity: Mapping[str, Any],
    financial_contract: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind distinct flow count to the exact flow and financial revisions."""

    clean_scope, clean_projects = _validated_scope(scope_key, authorized_project_ids)
    actual_scope = _text(flow_identity.get("scope_key"))
    actual_projects = _canonical_project_ids(
        flow_identity.get("authorized_project_ids") or ()
    )
    if actual_scope != clean_scope or actual_projects != clean_projects:
        raise ScopeStatusSummaryError("scope status flow scope identity mismatch")

    flow_revision = _required_revision(flow_identity.get("flow_projection_revision"))
    flow_count = _nonnegative_int(flow_identity.get("flow_count"))
    try:
        financial = validate_financial_contract(financial_contract)
    except ValueError as exc:
        raise ScopeStatusSummaryError("scope status financial contract is invalid") from exc
    financial_scope = _mapping(financial.get("scope"))
    financial_scope_key = _text(financial_scope.get("scope_key"))
    financial_projects = _canonical_project_ids(financial_scope.get("project_ids") or ())
    project_scope_matches = (
        set(financial_projects).issubset(clean_projects)
        if clean_scope == ORG_SCOPE_KEY
        else financial_projects == clean_projects
    )
    if financial_scope_key != clean_scope or not project_scope_matches:
        raise ScopeStatusSummaryError("scope status financial scope identity mismatch")

    identity = {
        "schema_version": SCHEMA_VERSION,
        "scope": {
            "scope_key": clean_scope,
            "authorized_project_ids": list(clean_projects),
        },
        "flow_projection_revision": flow_revision,
        "financial_contract_revision": _text(financial.get("revision")),
        "financial_contract_content_hash": _text(financial.get("content_hash")),
        "flow_count": flow_count,
    }
    return {**identity, "content_hash": _canonical_hash(identity)}


def validate_scope_status_summary(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy only when all scope and revision identities still hash."""

    bound = dict(contract)
    scope = _mapping(bound.get("scope"))
    try:
        clean_scope, clean_projects = _validated_scope(
            scope.get("scope_key"),
            scope.get("authorized_project_ids") or (),
        )
        identity = {
            "schema_version": bound.get("schema_version"),
            "scope": {
                "scope_key": clean_scope,
                "authorized_project_ids": list(clean_projects),
            },
            "flow_projection_revision": _required_revision(
                bound.get("flow_projection_revision")
            ),
            "financial_contract_revision": _required_revision(
                bound.get("financial_contract_revision")
            ),
            "financial_contract_content_hash": _required_hash(
                bound.get("financial_contract_content_hash")
            ),
            "flow_count": _nonnegative_int(bound.get("flow_count")),
        }
    except ScopeStatusSummaryError as exc:
        raise ScopeStatusSummaryError("scope status summary identity is invalid") from exc
    if (
        identity["schema_version"] != SCHEMA_VERSION
        or bound.get("scope") != identity["scope"]
        or _text(bound.get("content_hash")) != _canonical_hash(identity)
    ):
        raise ScopeStatusSummaryError("scope status summary identity is invalid")
    return bound


def _validated_scope(
    scope_key: Any,
    authorized_project_ids: Sequence[Any],
) -> tuple[str, tuple[str, ...]]:
    clean_scope = _text(scope_key)
    if not clean_scope:
        raise ScopeStatusSummaryError("scope status scope key is required")
    clean_projects = _canonical_project_ids(authorized_project_ids)
    if clean_scope != ORG_SCOPE_KEY and clean_projects != (clean_scope,):
        raise ScopeStatusSummaryError("scope status project scope identity is invalid")
    return clean_scope, clean_projects


def _canonical_project_ids(values: Sequence[Any]) -> tuple[str, ...]:
    return tuple(sorted({_text(value) for value in values if _text(value)}))


def _required_revision(value: Any) -> str:
    revision = _text(value)
    if not revision or revision == "0":
        raise ScopeStatusSummaryError("scope status revision is unavailable")
    return revision


def _nonnegative_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ScopeStatusSummaryError("scope status flow count is invalid")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ScopeStatusSummaryError("scope status flow count is invalid") from exc
    if number < 0 or str(value).strip() != str(number):
        raise ScopeStatusSummaryError("scope status flow count is invalid")
    return number


def _required_hash(value: Any) -> str:
    digest = _text(value)
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest.casefold()):
        raise ScopeStatusSummaryError("scope status financial content hash is invalid")
    return digest


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _canonical_hash(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
