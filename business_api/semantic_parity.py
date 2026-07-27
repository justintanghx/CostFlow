"""Executable guardrails for preserving business semantics during cloud migration."""

from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from .semantic_view_surface import (
    SemanticViewSurfaceError,
    compare_view_surfaces,
    rebuild_actual_view_surface,
    reference_view_surface,
)

MATRIX_SCHEMA_VERSION = "semantic_parity_matrix.v1"
ALLOWED_CLASSIFICATIONS = frozenset(
    {
        "REUSED_CANONICAL",
        "ADAPTER_ONLY",
        "REIMPLEMENTED",
        "INTENTIONALLY_CHANGED",
    }
)
SEMANTIC_COMPARISON_FIELDS = (
    "record_identity",
    "project",
    "cost_code",
    "amount",
    "contract_attribution",
    "split_result",
    "incurred_cost",
    "paid_amount",
    "pending_cost",
    "dynamic_cost",
    "remaining_unpaid",
    "budget_overrun",
    "deleted",
    "revision",
)
LEAF_COMPARISON_FIELDS = (
    "leaf_identity",
    "parent_stable_identity",
    "record_key",
    "occurrence",
    "project_id",
    "project_name",
    "cost_code",
    "cost_code_description",
    "amount",
    "currency",
    "recognition_source",
    "recognition_rule",
    "manual_override_state",
    "contract_attribution",
    "vendor_attribution",
    "other_attribution",
    "deleted",
    "effective",
    "is_leaf",
    "rounding_delta",
)
LEAF_DIFFERENCE_CATEGORIES = (
    "missing_leaf",
    "extra_leaf",
    "field_mismatch",
    "amount_nonconservation",
    "duplicate_persistence",
    "unrecognized_state_changed",
)
_APPROVED_SPLIT_AUTHORITY_REPAIR_LEAVES = frozenset(
    {
        "speed_lark:speed_lark:request:202508080029:3796207282261791792-L1",
        "speed_lark:speed_lark:request:202508220040:5028285807825107163-L1",
        "speed_lark:speed_lark:request:202605190052:2373932786319191366-L3-3",
    }
)
DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID = "PHASE4_FINAL_DECIMAL_ROUND_HALF_UP_20260726"
APPROVED_DECIMAL_VENDOR_AMOUNTS = {
    "VEN-0167": Decimal("117211.78"),
    "VEN-0347": Decimal("201408.97"),
}
PAYMENT_D221_023_APPROVAL_ID = "D221-023"
PAYMENT_D221_023_APPROVED_TOTAL = Decimal("5448687.17")
PAYMENT_D221_023_REJECTED_LEGACY_TOTAL = Decimal("5432120.54")
GLOBAL_SUPPLIER_AUTHORITY_APPROVAL_ID = "PHASE4_CONVERGENCE_CLOSURE_USER_OVERRIDE_20260727_01"
CONTRACT_ORDER_METADATA_APPROVAL_ID = (
    "PHASE4_AGGREGATE_GLOBAL_FILTER_ORDER_METADATA_RECOVERY_AMENDMENT_20260727_01"
)
_MONEY_QUANTUM = Decimal("0.01")
REQUIRED_OPERATION_SEQUENCE = (
    "create",
    "edit",
    "delete",
    "restore",
    "reimport",
    "dict_revision",
    "contract_attribution",
    "offprocess_payments",
    "job_retry",
    "concurrent_edit",
)
REQUIRED_VIEW_KEYS = (
    "cost_summary",
    "project_info",
    "cost_code",
    "flow",
    "supplier",
    "metrics",
    "fee_category",
    "cost_code_dict",
    "project_budget",
    "contract_ledger",
    "worker_roster",
    "payment",
    "cost_report",
    "off_process_cost",
)
REQUIRED_RULE_IDS = frozenset(
    {
        "import.source_speed_lark",
        "import.source_payment_lark",
        "import.source_ramp",
        "import.contract_ledger",
        "import.cost_code_dict",
        "import.off_process_cost",
        "import.project_area",
        "import.project_budget",
        "import.project_master",
        "import.vendor_master",
        "import.worker_roster",
        "recognition.project",
        "recognition.cost_code",
        "recognition.vendor",
        "split.rebuild",
        "contract.attribution",
        "finance.six_metrics",
        "finance.off_process",
        "finance.summary_views",
        "lifecycle.delete_restore",
        "mutation.revision_idempotency",
        "ai.result_writeback",
    }
)
REQUIRED_ORACLE_PROFILES = {
    "recognition_2_1_27": {
        "source_kind": "EXACT_GIT_SOURCE",
        "version": "2.1.27",
        "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
        "tree": "4edf410f21026441a88e772648a331e3187629db",
        "scope": [
            "project_name_recognition",
            "vendor_name_recognition",
            "cost_code_recognition",
            "cost_code_final_automatic_contract_alignment",
        ],
    },
    "calculation_2_2_0_p1": {
        "source_kind": "EXACT_GIT_SOURCE",
        "version": "2.2.0",
        "tag": "v2.2.0-phase9",
        "commit": "265c93fef12035a72bce302b5893c74e7985a879",
        "tree": "bf7be04e6233a6638cdacbd2206dafef0a1e9759",
        "scope": [
            "non_recognition_calculation",
            "import_and_feature_baseline",
            "contract_entity_attribution",
        ],
    },
    "approved_2_2_2_override": {
        "source_kind": "INDEPENDENT_USER_APPROVED",
        "version": None,
        "commit": None,
        "tree": None,
        "approval_reference": ("user_plan:costflow_2_2_2_final_cloud_phase_0_9:2026-07-19"),
        "applies_after": [
            "recognition_2_1_27",
            "calculation_2_2_0_p1",
        ],
        "scope": [
            "name_and_address_authority_with_internal_uuid",
            "ramp_complete_form_identity_v2",
            "remaining_unpaid_nonnegative",
            "dynamic_cost_exclusion",
            "money_aggregation_decimal_sum_round_half_up_2dp",
            "payment_d221_023_consistent_detail_total",
        ],
    },
    "current_cloud_architecture": {
        "source_kind": "CURRENT_CLOUD_ARCHITECTURE",
        "version": None,
        "commit": None,
        "tree": None,
        "business_semantics_profile": "calculation_2_2_0_p1",
        "scope": [
            "postgresql_authority",
            "revision_idempotency_audit",
            "jobs_sse_validated_snapshots",
        ],
    },
}
COMPOSITE_ORACLE_EXECUTION_ORDER = (
    "recognition_2_1_27",
    "calculation_2_2_0_p1",
    "approved_2_2_2_override",
)
ORACLE_AUDIT_REASON_CODES = frozenset(
    {
        "RECOGNITION_BASELINE_2_1_27",
        "CALCULATION_BASELINE_2_2_0_P1",
        "APPROVED_2_2_2_OVERRIDE",
        "CURRENT_CLOUD_ARCHITECTURE",
    }
)
_ORACLE_AUDIT_REASON_BY_PROFILE = {
    "recognition_2_1_27": "RECOGNITION_BASELINE_2_1_27",
    "calculation_2_2_0_p1": "CALCULATION_BASELINE_2_2_0_P1",
    "approved_2_2_2_override": "APPROVED_2_2_2_OVERRIDE",
    "current_cloud_architecture": "CURRENT_CLOUD_ARCHITECTURE",
}
REQUIRED_RULE_ORACLE_PROFILES = {
    "ai.result_writeback": "calculation_2_2_0_p1",
    "contract.attribution": "calculation_2_2_0_p1",
    "finance.off_process": "approved_2_2_2_override",
    "finance.six_metrics": "approved_2_2_2_override",
    "finance.summary_views": "approved_2_2_2_override",
    "import.contract_ledger": "calculation_2_2_0_p1",
    "import.cost_code_dict": "calculation_2_2_0_p1",
    "import.off_process_cost": "calculation_2_2_0_p1",
    "import.project_area": "calculation_2_2_0_p1",
    "import.project_budget": "calculation_2_2_0_p1",
    "import.project_master": "calculation_2_2_0_p1",
    "import.source_payment_lark": "calculation_2_2_0_p1",
    "import.source_ramp": "approved_2_2_2_override",
    "import.source_speed_lark": "calculation_2_2_0_p1",
    "import.vendor_master": "calculation_2_2_0_p1",
    "import.worker_roster": "calculation_2_2_0_p1",
    "lifecycle.delete_restore": "calculation_2_2_0_p1",
    "mutation.revision_idempotency": "current_cloud_architecture",
    "recognition.cost_code": "recognition_2_1_27",
    "recognition.project": "recognition_2_1_27",
    "recognition.vendor": "recognition_2_1_27",
    "split.rebuild": "calculation_2_2_0_p1",
}
_RULE_BASE_ORACLE_PROFILES = {
    "finance.off_process": "calculation_2_2_0_p1",
    "finance.six_metrics": "calculation_2_2_0_p1",
    "finance.summary_views": "calculation_2_2_0_p1",
    "import.source_ramp": "calculation_2_2_0_p1",
}
_NUMERIC_FIELDS = frozenset(
    {
        "amount",
        "incurred_cost",
        "paid_amount",
        "pending_cost",
        "dynamic_cost",
        "remaining_unpaid",
        "budget_overrun",
    }
)
_EMPTY_BASELINE_FIXTURE_IDS = frozenset({"import.off_process_cost.v1"})

_COMPLEX_FINANCIAL_GOLDEN = {
    "fixture_id": "finance.complex_contract_off_process.v1",
    "input": {
        "budget_amount": 20000,
        "contracts": [
            {"contract_id": "contract-a", "contract_amount": 8000, "payments": [6000]},
            {"contract_id": "contract-b", "contract_amount": 4000, "payments": [5000]},
        ],
        "non_contract_payments": [1500],
        "off_process_costs": [
            {
                "off_process_cost_id": "off-process-1",
                "amount": 3000,
                "payments": [1000, 500],
            }
        ],
    },
    "expected": {
        "incurred_cost": 17500,
        "paid_amount": 14000,
        "pending_cost": 2500,
        "dynamic_cost": 20000,
        "remaining_unpaid": 6000,
        "budget_overrun": 0,
    },
    "lower_budget_expected": {
        "budget_amount": 15000,
        "incurred_cost": 17500,
        "paid_amount": 14000,
        "pending_cost": 0,
        "dynamic_cost": 17500,
        "remaining_unpaid": 3500,
        "budget_overrun": 2500,
    },
}

_GOLDEN_SPLIT_FIXTURE = {
    "fixture_id": "split.parent_a.seven_leaves.v1",
    "normalized_source": {
        "parent_stable_identity": "flow-a",
        "amount": 2800,
        "currency": "USD",
        "project_master_revision": 5,
        "project_master_manifest": {"active_record_count": 438, "max_revision": 5},
        "cost_code_dict_revision": 7,
    },
    "parent_amounts": {"flow-a": 2800},
    "expected_leaf_rows": [
        {
            "leaf_identity": f"flow-a:leaf:{index}",
            "parent_stable_identity": "flow-a",
            "record_key": "flow-a",
            "occurrence": index,
            "project_id": f"project-{((index - 1) % 5) + 1}",
            "project_name": f"Project {((index - 1) % 5) + 1}",
            "cost_code": f"03-10-00{index:02d}",
            "cost_code_description": f"Golden Cost {index}",
            "amount": index * 100,
            "currency": "USD",
            "recognition_source": "canonical",
            "recognition_rule": "exact_mapping",
            "manual_override_state": "none",
            "contract_attribution": "",
            "vendor_attribution": "",
            "other_attribution": {},
            "deleted": False,
            "effective": True,
            "is_leaf": True,
            "rounding_delta": 0,
        }
        for index in range(1, 8)
    ],
}


class SemanticParityError(ValueError):
    """Fail-closed semantic migration contract violation."""

    def __init__(self, message: str, *, evidence: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.evidence = dict(evidence or {})


class SemanticParityRunner(Protocol):
    """Injectable legacy or cloud runner used by offline and PostgreSQL gates."""

    def run(self, scenario: dict[str, Any]) -> Mapping[str, Any]: ...


def load_migration_matrix(path: str | Path | None = None) -> dict[str, Any]:
    """Load the versioned machine-readable migration matrix."""
    matrix_path = (
        Path(path)
        if path is not None
        else Path(__file__).with_name("semantic_parity_matrix_v1.json")
    )
    try:
        payload = json.loads(matrix_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SemanticParityError(
            "semantic parity matrix is unreadable",
            evidence={"path": str(matrix_path), "error": str(exc)},
        ) from exc
    if not isinstance(payload, Mapping):
        raise SemanticParityError("semantic parity matrix root must be an object")
    return dict(payload)


def validate_migration_matrix(matrix: Mapping[str, Any]) -> dict[str, Any]:
    """Validate classification, evidence obligations and critical-rule coverage."""
    payload = deepcopy(dict(matrix))
    if payload.get("schema_version") != MATRIX_SCHEMA_VERSION:
        raise SemanticParityError(
            "semantic parity matrix schema_version is invalid",
            evidence={"schema_version": payload.get("schema_version")},
        )
    rules = payload.get("rules")
    if not isinstance(rules, list):
        raise SemanticParityError("semantic parity matrix rules must be a list")
    raw_profiles = payload.get("oracle_profiles")
    if not isinstance(raw_profiles, Mapping):
        raise SemanticParityError("semantic parity oracle_profiles must be an object")
    profile_ids = {str(profile_id) for profile_id in raw_profiles}
    if profile_ids != set(REQUIRED_ORACLE_PROFILES):
        raise SemanticParityError(
            "semantic parity oracle profile set is incomplete or unexpected",
            evidence={
                "missing": sorted(set(REQUIRED_ORACLE_PROFILES) - profile_ids),
                "unexpected": sorted(profile_ids - set(REQUIRED_ORACLE_PROFILES)),
            },
        )
    profiles: dict[str, dict[str, Any]] = {}
    for profile_id, expected in REQUIRED_ORACLE_PROFILES.items():
        raw_profile = raw_profiles.get(profile_id)
        if not isinstance(raw_profile, Mapping):
            raise SemanticParityError(
                f"semantic parity oracle profile is invalid for {profile_id}",
                evidence={"oracle_profile": profile_id},
            )
        profile = dict(raw_profile)
        mismatches = {
            field: {
                "expected": value,
                "actual": (profile[field] if field in profile else {"missing": True}),
            }
            for field, value in expected.items()
            if field not in profile or profile[field] != value
        }
        if mismatches:
            raise SemanticParityError(
                f"semantic parity oracle profile binding is invalid for {profile_id}",
                evidence={"oracle_profile": profile_id, "mismatches": mismatches},
            )
        profiles[profile_id] = profile

    seen: set[str] = set()
    for index, raw_rule in enumerate(rules):
        if not isinstance(raw_rule, Mapping):
            raise SemanticParityError(
                "semantic parity rule must be an object", evidence={"index": index}
            )
        rule = dict(raw_rule)
        rule_id = str(rule.get("rule_id") or "").strip()
        if not rule_id or rule_id in seen:
            raise SemanticParityError(
                "semantic parity rule_id is missing or duplicated",
                evidence={"index": index, "rule_id": rule_id},
            )
        seen.add(rule_id)
        expected_profile = REQUIRED_RULE_ORACLE_PROFILES.get(rule_id)
        oracle_profile = str(rule.get("oracle_profile") or "").strip()
        if expected_profile is None or oracle_profile != expected_profile:
            raise SemanticParityError(
                f"semantic parity oracle_profile is invalid for {rule_id}",
                evidence={
                    "rule_id": rule_id,
                    "expected": expected_profile,
                    "actual": oracle_profile,
                },
            )
        if "base_oracle_profile" in rule:
            raise SemanticParityError(
                f"semantic parity public rule exposes base_oracle_profile for {rule_id}",
                evidence={"rule_id": rule_id},
            )
        classification = str(rule.get("classification") or "").strip()
        if classification not in ALLOWED_CLASSIFICATIONS:
            raise SemanticParityError(
                f"semantic parity classification is invalid for {rule_id}",
                evidence={"rule_id": rule_id, "classification": classification},
            )
        canonical_reference = str(rule.get("canonical_reference") or "").strip()
        differential_fixture = str(rule.get("differential_fixture") or "").strip()
        if classification in {"REUSED_CANONICAL", "ADAPTER_ONLY"} and not canonical_reference:
            raise SemanticParityError(
                f"canonical_reference is required for {rule_id}",
                evidence={"rule_id": rule_id, "classification": classification},
            )
        if classification == "REIMPLEMENTED":
            if not (canonical_reference or differential_fixture):
                raise SemanticParityError(
                    f"canonical_reference or differential_fixture is required for {rule_id}",
                    evidence={"rule_id": rule_id},
                )
            if differential_fixture:
                comparison_fields = tuple(rule.get("comparison_fields") or ())
                missing_fields = sorted(set(SEMANTIC_COMPARISON_FIELDS) - set(comparison_fields))
                if missing_fields:
                    raise SemanticParityError(
                        f"differential_fixture comparison fields are incomplete for {rule_id}",
                        evidence={"rule_id": rule_id, "missing_fields": missing_fields},
                    )
        if (
            classification == "INTENTIONALLY_CHANGED"
            and not str(rule.get("user_approval_id") or "").strip()
        ):
            raise SemanticParityError(
                f"user_approval_id is required for intentionally changed rule {rule_id}",
                evidence={"rule_id": rule_id},
            )

    missing_rules = sorted(REQUIRED_RULE_IDS - seen)
    if missing_rules:
        raise SemanticParityError(
            "semantic parity matrix omits required business rules",
            evidence={"missing_rule_ids": missing_rules},
        )
    payload["oracle_profiles"] = profiles
    payload["rules"] = [dict(rule) for rule in rules]
    return payload


def _rule_oracle_audit_metadata(
    rule: Mapping[str, Any],
    *,
    profiles: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Build evidence-only audit metadata without accepting caller values.

    ``reason`` is an Oracle provenance enum, never a source-row payment,
    workflow, memo, identity, amount, or business-revision field.
    """

    rule_id = str(rule["rule_id"])
    profile_id = str(rule["oracle_profile"])
    base_profile_id = _RULE_BASE_ORACLE_PROFILES.get(rule_id)
    profile = profiles[profile_id]
    reason = _ORACLE_AUDIT_REASON_BY_PROFILE.get(profile_id)
    if reason not in ORACLE_AUDIT_REASON_CODES:
        raise SemanticParityError(
            f"oracle audit reason is unavailable for {rule_id}",
            evidence={"rule_id": rule_id, "oracle_profile": profile_id},
        )

    source_kind = str(profile.get("source_kind") or "")
    if source_kind == "EXACT_GIT_SOURCE":
        oracle_version = str(profile["version"])
        oracle_commit = str(profile["commit"])
        oracle_tree = str(profile["tree"])
    else:
        oracle_version = None
        oracle_commit = None
        oracle_tree = None

    approval_reference = (
        str(profile["approval_reference"]).strip() if profile.get("approval_reference") else None
    )
    if reason == "APPROVED_2_2_2_OVERRIDE" and not approval_reference:
        raise SemanticParityError(
            f"approved oracle audit reference is missing for {rule_id}",
            evidence={"rule_id": rule_id, "oracle_profile": profile_id},
        )

    participating_profiles = {profile_id}
    if base_profile_id is not None:
        participating_profiles.add(base_profile_id)
    override_order = [
        candidate
        for candidate in COMPOSITE_ORACLE_EXECUTION_ORDER
        if candidate in participating_profiles
    ]
    if profile_id == "current_cloud_architecture":
        override_order.append(profile_id)
    expected_chain = [
        *([base_profile_id] if base_profile_id is not None else []),
        profile_id,
    ]
    if override_order != expected_chain:
        raise SemanticParityError(
            f"oracle override order is invalid for {rule_id}",
            evidence={
                "rule_id": rule_id,
                "expected": expected_chain,
                "actual": override_order,
            },
        )

    return {
        "oracle_profile": profile_id,
        "oracle_version": oracle_version,
        "oracle_commit": oracle_commit,
        "oracle_tree": oracle_tree,
        "reason": reason,
        "approval_reference": approval_reference,
        "override_order": override_order,
    }


def oracle_rule_audit_metadata(
    rule_id: str,
    *,
    matrix: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return immutable per-rule Oracle evidence metadata."""

    validated = validate_migration_matrix(load_migration_matrix() if matrix is None else matrix)
    selected = next(
        (rule for rule in validated["rules"] if str(rule.get("rule_id") or "") == str(rule_id)),
        None,
    )
    if selected is None:
        raise SemanticParityError(
            f"oracle audit rule is unknown: {rule_id}",
            evidence={"rule_id": str(rule_id)},
        )
    return _rule_oracle_audit_metadata(
        selected,
        profiles=validated["oracle_profiles"],
    )


def composite_oracle_contract(
    matrix: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the complete, ordered rule-to-oracle release contract.

    Profile metadata alone is insufficient release provenance: a rule could be
    silently reassigned while leaving that metadata unchanged.  This contract
    therefore binds the validated rule mapping, each approved rule's
    mechanically generated override order and approval reference, and the
    required execution order.
    """

    validated = validate_migration_matrix(load_migration_matrix() if matrix is None else matrix)
    profiles = validated["oracle_profiles"]
    rules = []
    for rule in sorted(validated["rules"], key=lambda item: str(item["rule_id"])):
        rules.append(
            {
                "rule_id": str(rule["rule_id"]),
                **_rule_oracle_audit_metadata(
                    rule,
                    profiles=profiles,
                ),
            }
        )
    return {
        "schema_version": "costflow.composite_oracle_contract.v2",
        "matrix_schema_version": validated["schema_version"],
        "oracle_profiles": profiles,
        "rule_bindings": rules,
        "execution_order": list(COMPOSITE_ORACLE_EXECUTION_ORDER),
    }


def compare_semantic_records(
    reference_records: Iterable[Mapping[str, Any]],
    candidate_records: Iterable[Mapping[str, Any]],
    *,
    fields: Sequence[str] = SEMANTIC_COMPARISON_FIELDS,
    cross_system: bool = False,
) -> list[dict[str, Any]]:
    """Return deterministic record-and-field differences, never aggregate-only evidence."""
    comparison_fields = tuple(str(field) for field in fields)
    if comparison_fields != SEMANTIC_COMPARISON_FIELDS:
        missing = sorted(set(SEMANTIC_COMPARISON_FIELDS) - set(comparison_fields))
        if missing:
            raise SemanticParityError(
                "semantic comparator fields are incomplete", evidence={"missing_fields": missing}
            )
    reference = _index_records(reference_records, side="reference")
    candidate = _index_records(candidate_records, side="candidate")
    differences: list[dict[str, Any]] = []
    for identity in sorted(reference.keys() - candidate.keys()):
        differences.append(
            _difference(
                identity,
                field="record_identity",
                reference=identity,
                candidate=None,
                kind="missing_candidate_record",
            )
        )
    for identity in sorted(candidate.keys() - reference.keys()):
        differences.append(
            _difference(
                identity,
                field="record_identity",
                reference=None,
                candidate=identity,
                kind="extra_candidate_record",
            )
        )
    for identity in sorted(reference.keys() & candidate.keys()):
        reference_row = reference[identity]
        candidate_row = candidate[identity]
        for field in comparison_fields[1:]:
            in_reference = field in reference_row
            in_candidate = field in candidate_row
            if not in_reference or not in_candidate:
                if not in_reference and not in_candidate:
                    kind = "missing_both_fields"
                elif not in_reference:
                    kind = "missing_reference_field"
                else:
                    kind = "missing_candidate_field"
                differences.append(
                    _difference(
                        identity,
                        field=field,
                        reference=reference_row.get(field),
                        candidate=candidate_row.get(field),
                        kind=kind,
                    )
                )
                continue
            if cross_system and field == "revision":
                continue
            reference_raw = reference_row.get(field)
            candidate_raw = candidate_row.get(field)
            if cross_system and field == "split_result":
                reference_raw = _without_revision_fields(reference_raw)
                candidate_raw = _without_revision_fields(candidate_raw)
            reference_value = _semantic_value(field, reference_raw)
            candidate_value = _semantic_value(field, candidate_raw)
            if reference_value == candidate_value:
                continue
            differences.append(
                _difference(
                    identity,
                    field=field,
                    reference=reference_row.get(field),
                    candidate=candidate_row.get(field),
                    kind="field_mismatch",
                )
            )
    return differences


def compare_leaf_multiset(
    reference_leaves: Iterable[Mapping[str, Any]],
    candidate_leaves: Iterable[Mapping[str, Any]],
    *,
    parent_amounts: Mapping[str, Any],
    candidate_parent_amounts: Mapping[str, Any] | None = None,
    allow_recognition_oracle_changes: bool = False,
) -> dict[str, Any]:
    """Compare persisted split leaves by stable identity and every semantic field."""
    differences: list[dict[str, Any]] = []
    reference_input = [dict(leaf) for leaf in reference_leaves]
    candidate_input = [dict(leaf) for leaf in candidate_leaves]
    reference, reference_duplicates = _index_leaves(reference_input, side="reference")
    candidate, candidate_duplicates = _index_leaves(candidate_input, side="candidate")
    for duplicate in (*reference_duplicates, *candidate_duplicates):
        differences.append(
            {
                "category": "duplicate_persistence",
                **duplicate,
            }
        )
    for identity in sorted(reference.keys() - candidate.keys()):
        differences.append(
            {
                "category": "missing_leaf",
                "leaf_identity": identity,
                "reference": reference[identity],
                "candidate": None,
            }
        )
    for identity in sorted(candidate.keys() - reference.keys()):
        differences.append(
            {
                "category": "extra_leaf",
                "leaf_identity": identity,
                "reference": None,
                "candidate": candidate[identity],
            }
        )
    recognition_fields = {
        "project_id",
        "project_name",
        "cost_code",
        "cost_code_description",
        "recognition_source",
        "recognition_rule",
        "manual_override_state",
    }
    for identity in sorted(reference.keys() & candidate.keys()):
        reference_leaf = reference[identity]
        candidate_leaf = candidate[identity]
        for field in LEAF_COMPARISON_FIELDS[1:]:
            if field not in reference_leaf or field not in candidate_leaf:
                differences.append(
                    {
                        "category": "field_mismatch",
                        "leaf_identity": identity,
                        "field": field,
                        "reference": reference_leaf.get(field),
                        "candidate": candidate_leaf.get(field),
                        "reason": "required_field_missing",
                    }
                )
                continue
            reference_value = _leaf_value(field, reference_leaf[field])
            candidate_value = _leaf_value(field, candidate_leaf[field])
            if reference_value == candidate_value:
                continue
            category = (
                "unrecognized_state_changed" if field in recognition_fields else "field_mismatch"
            )
            differences.append(
                {
                    "category": category,
                    "leaf_identity": identity,
                    "field": field,
                    "reference": reference_leaf[field],
                    "candidate": candidate_leaf[field],
                }
            )
    approved_amount_parents = _append_amount_conservation_differences(
        differences,
        reference_rows=reference_input,
        candidate_rows=candidate_input,
        parent_amounts=parent_amounts,
        candidate_parent_amounts=candidate_parent_amounts,
    )
    approved_changes, differences = _classify_approved_leaf_changes(
        differences,
        reference_rows=reference_input,
        candidate_rows=candidate_input,
        approved_amount_parents=approved_amount_parents,
        allow_recognition_oracle_changes=allow_recognition_oracle_changes,
    )
    counts = {category: 0 for category in LEAF_DIFFERENCE_CATEGORIES}
    for difference in differences:
        counts[str(difference["category"])] += 1
    return {
        "ready": not differences,
        "difference_counts": counts,
        "differences": differences,
        "known_bug_fixed": [],
        "approved_changes": approved_changes,
    }


def evaluate_migration_matrix(
    matrix: Mapping[str, Any],
    *,
    differential_fixtures: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Evaluate canonical references and every declared differential fixture."""
    validated = validate_migration_matrix(matrix)
    results: list[dict[str, Any]] = []
    unapproved_intentionally_changed = 0
    for rule in validated["rules"]:
        rule_id = str(rule["rule_id"])
        classification = str(rule["classification"])
        result: dict[str, Any] = {
            "rule_id": rule_id,
            "classification": classification,
            "status": "PASS",
        }
        canonical_reference = str(rule.get("canonical_reference") or "").strip()
        if canonical_reference:
            try:
                _resolve_reference(canonical_reference)
            except (ImportError, AttributeError) as exc:
                result.update(
                    status="RED", reason="canonical_reference_unavailable", error=str(exc)
                )
        differential_fixture = str(rule.get("differential_fixture") or "").strip()
        if differential_fixture:
            fixture = differential_fixtures.get(differential_fixture)
            if not isinstance(fixture, Mapping):
                result.update(
                    status="RED",
                    reason="differential_fixture_missing",
                    differential_fixture=differential_fixture,
                )
            else:
                reference = fixture.get("reference")
                candidate = fixture.get("candidate")
                allow_empty = differential_fixture in _EMPTY_BASELINE_FIXTURE_IDS
                if (
                    not isinstance(reference, list)
                    or (not reference and not allow_empty)
                    or not all(isinstance(record, Mapping) for record in reference)
                    or not isinstance(candidate, list)
                    or (not candidate and not allow_empty)
                    or not all(isinstance(record, Mapping) for record in candidate)
                ):
                    result.update(
                        status="RED",
                        reason="differential_fixture_malformed",
                        differential_fixture=differential_fixture,
                    )
                else:
                    differences = compare_semantic_records(
                        reference,
                        candidate,
                        cross_system=True,
                    )
                    if differences:
                        result.update(
                            status="RED",
                            reason="semantic_differences",
                            differential_fixture=differential_fixture,
                            differences=differences,
                        )
        if (
            classification == "INTENTIONALLY_CHANGED"
            and not str(rule.get("user_approval_id") or "").strip()
        ):
            unapproved_intentionally_changed += 1
            result.update(status="RED", reason="user_approval_missing")
        results.append(result)
    return {
        "schema_version": MATRIX_SCHEMA_VERSION,
        "ready": all(result["status"] == "PASS" for result in results)
        and unapproved_intentionally_changed == 0,
        "unapproved_intentionally_changed": unapproved_intentionally_changed,
        "results": results,
    }


def _canonical_difference_multiset(
    differences: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Canonicalize an unordered set of independently projected differences."""

    return sorted(
        json.dumps(
            _canonical_nested(difference),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        for difference in differences
    )


def _classify_approved_amount_matrix_changes(
    matrix_evaluation: dict[str, Any],
    *,
    leaf_result: Mapping[str, Any],
    legacy: Mapping[str, Any],
    cloud: Mapping[str, Any],
    legacy_leaf_rows: Sequence[Mapping[str, Any]],
    cloud_leaf_rows: Sequence[Mapping[str, Any]],
    uncovered: list[str],
) -> None:
    """Carry explicit approved leaves into their exact downstream aggregates."""

    if not leaf_result.get("ready"):
        return
    for result in matrix_evaluation["results"]:
        rule_id = str(result.get("rule_id") or "")
        differences = result.get("differences")
        if result.get("status") != "RED" or not isinstance(differences, list) or not differences:
            continue
        approval_bindings: list[dict[str, str]] = []
        if rule_id == "recognition.vendor":
            vendor_bindings, active_bindings, active_project_ids = (
                _validated_vendor_matrix_bindings(
                    cloud=cloud,
                    leaf_result=leaf_result,
                    uncovered=uncovered,
                )
            )
            expected_differences, approval_bindings = _approved_vendor_aggregate_differences(
                bindings=vendor_bindings,
                active_bindings=active_bindings,
                active_project_ids=active_project_ids,
                reference_records=_list_of_mappings(
                    _mapping_or_empty(legacy.get("differential_fixtures")).get(
                        "recognition.vendor.v1"
                    )
                ),
                legacy_leaf_rows=legacy_leaf_rows,
                cloud_leaf_rows=cloud_leaf_rows,
            )
            decimal_differences, decimal_bindings = _approved_decimal_vendor_aggregate_differences(
                bindings=vendor_bindings,
                active_project_ids=active_project_ids,
                reference_records=_list_of_mappings(
                    _mapping_or_empty(legacy.get("differential_fixtures")).get(
                        "recognition.vendor.v1"
                    )
                ),
                legacy_leaf_rows=legacy_leaf_rows,
                cloud_leaf_rows=cloud_leaf_rows,
            )
            expected_differences.extend(decimal_differences)
            approval_bindings.extend(decimal_bindings)
            approved = bool(expected_differences) and _canonical_difference_multiset(
                differences
            ) == _canonical_difference_multiset(expected_differences)
        else:
            approved = False
        if not approved:
            continue
        result["status"] = "PASS"
        approval_ids = sorted({binding["approval_id"] for binding in approval_bindings})
        result["approval_id"] = approval_ids[0] if len(approval_ids) == 1 else approval_ids
        result["approval_bindings"] = approval_bindings
        result["approved_changes"] = differences
        result.pop("differences", None)
        result.pop("reason", None)
    matrix_evaluation["ready"] = (
        all(result.get("status") == "PASS" for result in matrix_evaluation["results"])
        and matrix_evaluation["unapproved_intentionally_changed"] == 0
    )


def _validated_vendor_matrix_bindings(
    *,
    cloud: Mapping[str, Any],
    leaf_result: Mapping[str, Any],
    uncovered: list[str],
) -> tuple[list[dict[str, str]], list[dict[str, str]], frozenset[str]]:
    raw_bindings = cloud.get("approved_leaf_matrix_bindings")
    raw_project_ids = cloud.get("approved_leaf_matrix_project_ids")
    if not isinstance(raw_bindings, list):
        uncovered.append("approved_leaf_matrix_bindings")
        return [], [], frozenset()
    if (
        not isinstance(raw_project_ids, list)
        or not raw_project_ids
        or not all(isinstance(value, str) and value for value in raw_project_ids)
    ):
        uncovered.append("approved_leaf_matrix_project_ids")
        return [], [], frozenset()

    approved_targets: dict[tuple[str, str], set[str]] = {}
    for raw_change in leaf_result.get("approved_changes") or ():
        if not isinstance(raw_change, Mapping):
            continue
        approval_id = str(raw_change.get("approval_id") or "").strip()
        leaf_identity = str(raw_change.get("leaf_identity") or "").strip()
        source_field = str(raw_change.get("field") or "").strip()
        if (
            approval_id == "PHASE4_AMOUNT_CONSERVATION_HARD_GATE"
            and source_field in {"amount", "rounding_delta"}
        ) or (
            approval_id == "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27"
            and source_field in {"project_id", "project_name", "recognition_rule"}
        ):
            approved_targets.setdefault(
                (approval_id, leaf_identity),
                set(),
            ).update({"amount", "split_result"})

    leaf_ids = {
        str(row.get("leaf_identity") or "") for row in _list_of_mappings(cloud.get("leaf_rows"))
    }
    fixtures = _mapping_or_empty(cloud.get("differential_fixtures"))
    try:
        target_records = _index_records(
            _list_of_mappings(fixtures.get("recognition.vendor.v1")),
            side="cloud recognition.vendor fixture",
        )
    except SemanticParityError:
        uncovered.append("approved_leaf_matrix_bindings.targets")
        return [], [], frozenset()
    required_keys = {
        "approval_id",
        "leaf_identity",
        "view",
        "record_identity",
        "semantic_field",
    }
    allowed_approvals = {
        "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
        "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
        DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID,
    }
    seen: set[tuple[str, str, str, str, str]] = set()
    validated: list[dict[str, str]] = []
    active: list[dict[str, str]] = []
    for index, raw_binding in enumerate(raw_bindings):
        if not isinstance(raw_binding, Mapping) or set(raw_binding) != required_keys:
            uncovered.append(f"approved_leaf_matrix_bindings.{index}.shape")
            continue
        binding = {key: str(raw_binding.get(key) or "").strip() for key in required_keys}
        full_tuple = tuple(
            binding[key]
            for key in (
                "approval_id",
                "leaf_identity",
                "view",
                "record_identity",
                "semantic_field",
            )
        )
        target = target_records.get(binding["record_identity"])
        if (
            not all(binding.values())
            or full_tuple in seen
            or binding["approval_id"] not in allowed_approvals
            or binding["view"] != "recognition.vendor"
            or binding["leaf_identity"] not in leaf_ids
            or binding["semantic_field"] not in {"amount", "split_result"}
            or target is None
            or binding["semantic_field"] not in target
        ):
            uncovered.append(f"approved_leaf_matrix_bindings.{index}.provenance")
            continue
        seen.add(full_tuple)
        validated.append(binding)
        if binding["semantic_field"] in approved_targets.get(
            (binding["approval_id"], binding["leaf_identity"]),
            set(),
        ):
            active.append(binding)
    return validated, active, frozenset(raw_project_ids)


def _approved_vendor_aggregate_differences(
    *,
    bindings: Sequence[Mapping[str, str]],
    active_bindings: Sequence[Mapping[str, str]],
    active_project_ids: frozenset[str],
    reference_records: Sequence[Mapping[str, Any]],
    legacy_leaf_rows: Sequence[Mapping[str, Any]],
    cloud_leaf_rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Verify producer-declared tuples against an independent canonical projection."""

    if not bindings or not active_bindings or not active_project_ids:
        return [], []
    members_by_target: dict[str, set[str]] = {}
    for binding in bindings:
        members_by_target.setdefault(binding["record_identity"], set()).add(
            binding["leaf_identity"]
        )
    active_by_target_field: dict[tuple[str, str], list[dict[str, str]]] = {}
    for raw_binding in active_bindings:
        binding = dict(raw_binding)
        active_by_target_field.setdefault(
            (binding["record_identity"], binding["semantic_field"]),
            [],
        ).append(binding)

    legacy_by_leaf = {str(row.get("leaf_identity") or ""): row for row in legacy_leaf_rows}
    cloud_by_leaf = {str(row.get("leaf_identity") or ""): row for row in cloud_leaf_rows}
    try:
        references_by_vendor = _index_records(
            reference_records,
            side="legacy recognition.vendor aggregate reference",
        )
    except SemanticParityError:
        return [], []
    differences: list[dict[str, Any]] = []
    used_bindings: list[dict[str, str]] = []
    for vendor_id in sorted({key[0] for key in active_by_target_field}):
        member_ids = members_by_target.get(vendor_id, set())
        if not member_ids:
            return [], []
        for leaf_identity in member_ids:
            legacy_member = legacy_by_leaf.get(leaf_identity)
            cloud_member = cloud_by_leaf.get(leaf_identity)
            if (
                legacy_member is None
                or cloud_member is None
                or _canonical_nested(legacy_member.get("vendor_attribution"))
                != _canonical_nested(cloud_member.get("vendor_attribution"))
            ):
                return [], []
        reference = references_by_vendor.get(vendor_id)
        if reference is None:
            return [], []
        candidate = _vendor_aggregate_record(
            vendor_id,
            member_ids=member_ids,
            rows_by_leaf=cloud_by_leaf,
            active_project_ids=active_project_ids,
            decimal_sum=True,
        )
        scoped_differences = compare_semantic_records(
            [reference] if reference is not None else [],
            [candidate] if candidate is not None else [],
            cross_system=True,
        )
        differences.extend(scoped_differences)
        for difference in scoped_differences:
            semantic_field = str(difference.get("field") or "").strip()
            field_bindings = active_by_target_field.get(
                (vendor_id, semantic_field),
                [],
            )
            if semantic_field not in {"amount", "split_result"} or not field_bindings:
                return [], []
            used_bindings.extend(field_bindings)
    return differences, sorted(
        used_bindings,
        key=lambda item: (
            item["approval_id"],
            item["leaf_identity"],
            item["record_identity"],
            item["semantic_field"],
        ),
    )


def _approved_decimal_vendor_aggregate_differences(
    *,
    bindings: Sequence[Mapping[str, str]],
    active_project_ids: frozenset[str],
    reference_records: Sequence[Mapping[str, Any]],
    legacy_leaf_rows: Sequence[Mapping[str, Any]],
    cloud_leaf_rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Prove only the two user-adjudicated Decimal aggregate differences."""

    approved_bindings = [
        dict(binding)
        for binding in bindings
        if binding["approval_id"] == DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID
    ]
    if not approved_bindings or not active_project_ids:
        return [], []
    if {binding["record_identity"] for binding in approved_bindings} != set(
        APPROVED_DECIMAL_VENDOR_AMOUNTS
    ):
        return [], []

    members_by_target: dict[str, set[str]] = {}
    bindings_by_target_field: dict[tuple[str, str], list[dict[str, str]]] = {}
    for binding in approved_bindings:
        members_by_target.setdefault(binding["record_identity"], set()).add(
            binding["leaf_identity"]
        )
        bindings_by_target_field.setdefault(
            (binding["record_identity"], binding["semantic_field"]),
            [],
        ).append(binding)

    legacy_by_leaf = {str(row.get("leaf_identity") or ""): row for row in legacy_leaf_rows}
    cloud_by_leaf = {str(row.get("leaf_identity") or ""): row for row in cloud_leaf_rows}
    try:
        references_by_vendor = _index_records(
            reference_records,
            side="legacy recognition.vendor decimal aggregate reference",
        )
    except SemanticParityError:
        return [], []
    differences: list[dict[str, Any]] = []
    used_bindings: list[dict[str, str]] = []
    for vendor_id, approved_amount in sorted(APPROVED_DECIMAL_VENDOR_AMOUNTS.items()):
        member_ids = members_by_target.get(vendor_id, set())
        if not member_ids:
            return [], []
        for leaf_identity in member_ids:
            legacy_member = legacy_by_leaf.get(leaf_identity)
            cloud_member = cloud_by_leaf.get(leaf_identity)
            if (
                legacy_member is None
                or cloud_member is None
                or _canonical_nested(legacy_member.get("vendor_attribution"))
                != _canonical_nested(cloud_member.get("vendor_attribution"))
            ):
                return [], []
        reference = references_by_vendor.get(vendor_id)
        if reference is None:
            return [], []
        candidate = _vendor_aggregate_record(
            vendor_id,
            member_ids=member_ids,
            rows_by_leaf=cloud_by_leaf,
            active_project_ids=active_project_ids,
            decimal_sum=True,
        )
        if candidate is None or _decimal(candidate["amount"], field="amount") != approved_amount:
            return [], []
        scoped_differences = compare_semantic_records(
            [reference] if reference is not None else [],
            [candidate],
            cross_system=True,
        )
        if {str(difference.get("field") or "") for difference in scoped_differences} != {
            "amount",
            "split_result",
        }:
            return [], []
        for difference in scoped_differences:
            semantic_field = str(difference.get("field") or "")
            field_bindings = bindings_by_target_field.get(
                (vendor_id, semantic_field),
                [],
            )
            if not field_bindings:
                return [], []
            used_bindings.extend(field_bindings)
        differences.extend(scoped_differences)
    return differences, sorted(
        used_bindings,
        key=lambda item: (
            item["approval_id"],
            item["leaf_identity"],
            item["record_identity"],
            item["semantic_field"],
        ),
    )


def _vendor_aggregate_record(
    vendor_id: str,
    *,
    member_ids: set[str],
    rows_by_leaf: Mapping[str, Mapping[str, Any]],
    active_project_ids: frozenset[str],
    decimal_sum: bool = False,
) -> dict[str, Any] | None:
    allowed_project_states = {
        "confirmed",
        "suggested",
        "manual_override",
        "user",
    }
    members: list[Mapping[str, Any]] = []
    for leaf_identity in sorted(member_ids):
        row = rows_by_leaf.get(leaf_identity)
        if row is None:
            return None
        project_id = str(row.get("project_id") or "").strip()
        recognition_rule = row.get("recognition_rule")
        project_state = (
            str(recognition_rule.get("project") or "").strip()
            if isinstance(recognition_rule, Mapping)
            else ""
        )
        attribution = row.get("vendor_attribution")
        if (
            project_id not in active_project_ids
            or project_state not in allowed_project_states
            or not isinstance(attribution, Mapping)
        ):
            continue
        members.append(row)
    if not members:
        return None
    attribution = members[0]["vendor_attribution"]
    exact_amount = approved_money_aggregate(row.get("amount") for row in members)
    split_amount = (
        float(exact_amount)
        if decimal_sum
        else round(
            sum(float(_decimal(row.get("amount"), field="amount")) for row in members),
            2,
        )
    )
    return {
        "record_identity": vendor_id,
        "project": "",
        "cost_code": "",
        "amount": format(exact_amount, "f") if decimal_sum else str(split_amount),
        "contract_attribution": [],
        "split_result": {
            "vendor_id": vendor_id,
            "vendor_name": str(attribution.get("vendor_name") or "").strip(),
            "flow_count": len(members),
            "split_amount": split_amount,
        },
        "incurred_cost": "0",
        "paid_amount": "0",
        "pending_cost": "0",
        "dynamic_cost": "0",
        "remaining_unpaid": "0",
        "budget_overrun": "0",
        "deleted": False,
        "revision": 0,
    }


def complex_financial_golden_fixture() -> dict[str, Any]:
    """Return the user-approved fixed-input oracle without invoking production formulas."""
    return deepcopy(_COMPLEX_FINANCIAL_GOLDEN)


def golden_split_fixture() -> dict[str, Any]:
    """Return a fixed five-project, seven-cost-code, seven-leaf oracle."""
    return deepcopy(_GOLDEN_SPLIT_FIXTURE)


def canonical_evidence_hash(value: Any) -> str:
    """Hash normalized JSON evidence using the gate's deterministic encoding."""
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def write_semantic_parity_evidence(path: str | Path, evidence: Mapping[str, Any]) -> dict[str, Any]:
    """Persist immutable machine-readable gate evidence and return its SHA-256."""
    target = Path(path)
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, indent=2)

    def encoded_chunks():
        for chunk in encoder.iterencode(dict(evidence)):
            yield chunk.encode("utf-8")
        yield b"\n"

    digest = hashlib.sha256()
    if target.exists():
        with target.open("rb") as existing:
            for chunk in encoded_chunks():
                digest.update(chunk)
                if existing.read(len(chunk)) != chunk:
                    raise SemanticParityError(
                        "semantic parity evidence path already contains different bytes",
                        evidence={"path": str(target)},
                    )
            if existing.read(1):
                raise SemanticParityError(
                    "semantic parity evidence path already contains different bytes",
                    evidence={"path": str(target)},
                )
    else:
        with target.open("xb") as stream:
            for chunk in encoded_chunks():
                digest.update(chunk)
                stream.write(chunk)
    return {
        "path": str(target),
        "sha256": digest.hexdigest(),
        "ready": evidence.get("ready") is True,
    }


def run_business_semantic_parity_gate(
    *,
    matrix: Mapping[str, Any],
    scenario: Mapping[str, Any],
    legacy_runner: SemanticParityRunner,
    cloud_runner: SemanticParityRunner,
) -> dict[str, Any]:
    """Run the executable source-to-PG semantic parity evidence contract."""
    unauthorized_changes = _unauthorized_change_count(matrix)
    uncovered = _scenario_uncovered(scenario)
    if uncovered:
        return _red_gate(uncovered=uncovered, unauthorized_changes=unauthorized_changes)
    scenario_payload = deepcopy(dict(scenario))
    try:
        legacy_result = legacy_runner.run(scenario_payload)
        cloud_result = cloud_runner.run(deepcopy(scenario_payload))
    except Exception as exc:  # noqa: BLE001 - runner failures are terminal gate evidence
        return _red_gate(
            uncovered=[f"runner.execution.{type(exc).__name__}"],
            unauthorized_changes=unauthorized_changes,
        )
    if not isinstance(legacy_result, Mapping) or not isinstance(cloud_result, Mapping):
        return _red_gate(
            uncovered=["runner.evidence.root"],
            unauthorized_changes=unauthorized_changes,
        )
    legacy = dict(legacy_result)
    cloud = dict(cloud_result)
    uncovered.extend(
        _runner_binding_uncovered(
            legacy,
            scenario=scenario_payload,
            runner_name="legacy",
            expected_execution_path="legacy_canonical_pure",
        )
    )
    uncovered.extend(
        _runner_binding_uncovered(
            cloud,
            scenario=scenario_payload,
            runner_name="cloud",
            expected_execution_path="cloud_api_job_postgres",
        )
    )

    fixture_inputs, fixture_uncovered = _differential_fixture_inputs(
        matrix, legacy=legacy, cloud=cloud
    )
    uncovered.extend(fixture_uncovered)
    try:
        matrix_evaluation = evaluate_migration_matrix(matrix, differential_fixtures=fixture_inputs)
    except SemanticParityError as exc:
        uncovered.append(f"matrix:{exc}")
        return _red_gate(uncovered=uncovered, unauthorized_changes=unauthorized_changes)

    try:
        passing_rule_ids = {
            str(result.get("rule_id") or "")
            for result in matrix_evaluation["results"]
            if result.get("status") == "PASS"
        }
        leaf_result = compare_leaf_multiset(
            _list_of_mappings(legacy.get("leaf_rows")),
            _list_of_mappings(cloud.get("leaf_rows")),
            parent_amounts=dict(scenario_payload["parent_amounts"]),
            allow_recognition_oracle_changes={
                "recognition.project",
                "recognition.cost_code",
            }.issubset(passing_rule_ids),
        )
        _classify_approved_amount_matrix_changes(
            matrix_evaluation,
            leaf_result=leaf_result,
            legacy=legacy,
            cloud=cloud,
            legacy_leaf_rows=_list_of_mappings(legacy.get("leaf_rows")),
            cloud_leaf_rows=_list_of_mappings(cloud.get("leaf_rows")),
            uncovered=uncovered,
        )
        operation_differences = _operation_differences(
            legacy=legacy, cloud=cloud, uncovered=uncovered
        )
        view_differences, approved_view_changes = _view_differences(
            legacy=legacy,
            cloud=cloud,
            uncovered=uncovered,
            leaf_result=leaf_result,
        )
        actual_view_differences = _actual_view_differences(
            cloud=cloud,
            uncovered=uncovered,
            approved=approved_view_changes,
        )
    except SemanticParityError:
        uncovered.append("evidence.semantic_shape")
        return _red_gate(uncovered=uncovered, unauthorized_changes=unauthorized_changes)
    unauthorized_changes = max(
        unauthorized_changes,
        int(matrix_evaluation["unapproved_intentionally_changed"]),
    )
    ready = (
        bool(matrix_evaluation["ready"])
        and bool(leaf_result["ready"])
        and not operation_differences
        and not view_differences
        and not actual_view_differences
        and not uncovered
        and unauthorized_changes == 0
    )
    return {
        "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
        "ready": ready,
        "matrix": matrix_evaluation,
        "leaf_multiset": leaf_result,
        "operation_differences": operation_differences,
        "view_differences": view_differences,
        "approved_view_changes": approved_view_changes,
        "actual_view_differences": actual_view_differences,
        "uncovered": uncovered,
        "unauthorized_changes": unauthorized_changes,
    }


def _index_records(records: Iterable[Mapping[str, Any]], *, side: str) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for position, raw_record in enumerate(records):
        record = dict(raw_record)
        identity = str(record.get("record_identity") or "").strip()
        if not identity:
            raise SemanticParityError(
                f"{side} record identity is required", evidence={"position": position}
            )
        if identity in indexed:
            raise SemanticParityError(
                f"duplicate record identity in {side}",
                evidence={"record_identity": identity, "position": position},
            )
        indexed[identity] = record
    return indexed


def _index_leaves(
    leaves: Iterable[Mapping[str, Any]], *, side: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    indexed: dict[str, dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    persistence_identities: set[tuple[str, str, int]] = set()
    for position, raw_leaf in enumerate(leaves):
        leaf = dict(raw_leaf)
        missing = [field for field in LEAF_COMPARISON_FIELDS if field not in leaf]
        identity = str(leaf.get("leaf_identity") or "").strip()
        if missing or not identity:
            raise SemanticParityError(
                f"{side} leaf is missing required semantic fields",
                evidence={"position": position, "missing_fields": missing},
            )
        persistence_identity = (
            str(leaf["parent_stable_identity"]),
            str(leaf["record_key"]),
            int(leaf["occurrence"]),
        )
        if identity in indexed or persistence_identity in persistence_identities:
            duplicates.append(
                {
                    "side": side,
                    "leaf_identity": identity,
                    "position": position,
                    "persistence_key": list(persistence_identity),
                }
            )
            continue
        indexed[identity] = leaf
        persistence_identities.add(persistence_identity)
    return indexed, duplicates


def _append_amount_conservation_differences(
    differences: list[dict[str, Any]],
    *,
    reference_rows: list[dict[str, Any]],
    candidate_rows: list[dict[str, Any]],
    parent_amounts: Mapping[str, Any],
    candidate_parent_amounts: Mapping[str, Any] | None,
) -> set[str]:
    def totals_by_parent(rows: list[dict[str, Any]]) -> dict[str, Decimal]:
        totals: dict[str, Decimal] = {}
        for row in rows:
            parent_identity = str(row.get("parent_stable_identity") or "")
            if not parent_identity or bool(row["deleted"]) or not bool(row["effective"]):
                continue
            totals[parent_identity] = totals.get(parent_identity, Decimal()) + _decimal(
                row["amount"], field="amount"
            )
        return totals

    candidate_amounts = (
        parent_amounts if candidate_parent_amounts is None else candidate_parent_amounts
    )
    expected_parent_ids = {str(key) for key in parent_amounts}
    candidate_parent_ids = {str(key) for key in candidate_amounts}
    observed_parent_ids = {
        str(row.get("parent_stable_identity") or "") for row in (*reference_rows, *candidate_rows)
    }
    for unbound_parent in sorted(
        observed_parent_ids - (expected_parent_ids & candidate_parent_ids) - {""}
    ):
        differences.append(
            {
                "category": "amount_nonconservation",
                "parent_stable_identity": unbound_parent,
                "expected": None,
                "reference": "parent is absent from amount manifest",
                "candidate": "parent is absent from amount manifest",
            }
        )
    reference_totals = totals_by_parent(reference_rows)
    candidate_totals = totals_by_parent(candidate_rows)
    approved_amount_parents: set[str] = set()
    for parent_identity in sorted(expected_parent_ids & candidate_parent_ids):
        reference_expected = _currency_decimal(
            parent_amounts[parent_identity],
            field="parent_amount",
        )
        candidate_expected = _currency_decimal(
            candidate_amounts[parent_identity],
            field="candidate_parent_amount",
        )
        if (
            parent_identity in observed_parent_ids
            and parent_identity not in reference_totals
            and parent_identity not in candidate_totals
        ):
            continue
        reference_total = _currency_decimal(
            reference_totals.get(parent_identity, Decimal()),
            field="amount",
        )
        candidate_total = _currency_decimal(
            candidate_totals.get(parent_identity, Decimal()),
            field="amount",
        )
        if reference_total == reference_expected and candidate_total == candidate_expected:
            if reference_expected != candidate_expected:
                approved_amount_parents.add(parent_identity)
            continue
        difference = {
            "category": "amount_nonconservation",
            "parent_stable_identity": parent_identity,
            "expected": str(reference_expected),
            "reference": str(reference_total),
            "candidate": str(candidate_total),
        }
        if candidate_parent_amounts is not None:
            difference["candidate_expected"] = str(candidate_expected)
        differences.append(difference)
    return approved_amount_parents


def _classify_approved_leaf_changes(
    differences: list[dict[str, Any]],
    *,
    reference_rows: list[dict[str, Any]],
    candidate_rows: list[dict[str, Any]],
    approved_amount_parents: set[str],
    allow_recognition_oracle_changes: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate explicitly approved fixes from blocking semantic changes."""

    approved: list[dict[str, Any]] = []
    blocking: list[dict[str, Any]] = []
    leaf_parent = {
        str(row["leaf_identity"]): str(row["parent_stable_identity"])
        for row in (*reference_rows, *candidate_rows)
    }
    conserved_candidate_parents = approved_amount_parents | {
        str(difference["parent_stable_identity"])
        for difference in differences
        if difference.get("category") == "amount_nonconservation"
        and difference.get("expected") is not None
        and _decimal(difference["candidate"], field="candidate_total")
        == _decimal(difference["expected"], field="expected_total")
        and _decimal(difference["reference"], field="reference_total")
        != _decimal(difference["expected"], field="expected_total")
    }
    for difference in differences:
        field = str(difference.get("field") or "")
        leaf_identity = str(difference.get("leaf_identity") or "")
        if (
            field == "manual_override_state"
            and leaf_identity in _APPROVED_SPLIT_AUTHORITY_REPAIR_LEAVES
        ):
            approved.append(
                {
                    **difference,
                    "classification": "KNOWN_BUG_FIXED",
                    "approval_id": "PHASE9_P1_11_LOCAL_AUTHORITY_SPLIT_ROWS",
                }
            )
        elif (
            difference.get("category") == "amount_nonconservation"
            and str(difference.get("parent_stable_identity") or "") in conserved_candidate_parents
        ) or (
            field in {"amount", "rounding_delta"}
            and leaf_parent.get(leaf_identity) in conserved_candidate_parents
        ):
            approved.append(
                {
                    **difference,
                    "classification": "KNOWN_BUG_FIXED",
                    "approval_id": "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
                }
            )
        elif (
            allow_recognition_oracle_changes
            and difference.get("category") == "unrecognized_state_changed"
        ):
            approved.append(
                {
                    **difference,
                    "classification": "KNOWN_BUG_FIXED",
                    "approval_id": ("POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27"),
                }
            )
        else:
            blocking.append(difference)
    return approved, blocking


def _scenario_uncovered(scenario: Mapping[str, Any]) -> list[str]:
    uncovered: list[str] = []
    if scenario.get("all_active_source") is not True:
        uncovered.append("scenario.all_active_source")
    source_records = scenario.get("normalized_source_records")
    if not isinstance(source_records, list) or not source_records:
        uncovered.append("scenario.normalized_source_records")
        source_records = []
    elif not all(isinstance(record, Mapping) for record in source_records):
        uncovered.append("scenario.normalized_source_records.shape")
    source_manifest = scenario.get("active_source_manifest")
    if not isinstance(source_manifest, Mapping):
        uncovered.append("scenario.active_source_manifest")
    elif isinstance(source_records, list):
        if source_manifest.get("record_count") != len(source_records):
            uncovered.append("scenario.active_source_manifest.record_count")
        if source_manifest.get("content_hash") != canonical_evidence_hash(source_records):
            uncovered.append("scenario.active_source_manifest.content_hash")
        source_counts = source_manifest.get("source_counts")
        observed_counts: dict[str, int] = {}
        identities: set[tuple[str, str]] = set()
        for record in source_records:
            if not isinstance(record, Mapping):
                continue
            source_key = str(record.get("source_key") or "").strip()
            record_key = str(record.get("record_key") or "").strip()
            if not source_key or not record_key:
                uncovered.append("scenario.normalized_source_records.identity")
                continue
            identity = (source_key, record_key)
            if identity in identities:
                uncovered.append("scenario.normalized_source_records.duplicate_identity")
            identities.add(identity)
            observed_counts[source_key] = observed_counts.get(source_key, 0) + 1
        required_sources = {"speed_lark", "payment_lark", "ramp"}
        if not isinstance(source_counts, Mapping) or dict(source_counts) != observed_counts:
            uncovered.append("scenario.active_source_manifest.source_counts")
        elif not required_sources.issubset(source_counts) or any(
            isinstance(source_counts[source], bool)
            or not isinstance(source_counts[source], int)
            or source_counts[source] < 1
            for source in required_sources
        ):
            uncovered.append("scenario.active_source_manifest.required_sources")
    release_identity = scenario.get("release_identity")
    if not isinstance(release_identity, Mapping):
        uncovered.append("scenario.release_identity")
    else:
        if release_identity.get("release_version") != "2.2.2":
            uncovered.append("scenario.release_identity.release_version")
        for field, length in (
            ("commit", 40),
            ("tree", 40),
            ("source_archive_sha256", 64),
            ("migration_ledger_hash", 64),
            ("canonical_snapshot_sha256", 64),
            ("fixture_manifest_sha256", 64),
            ("runtime_manifest_sha256", 64),
            ("oracle_profile_hash", 64),
            ("database_fingerprint", 64),
        ):
            value = str(release_identity.get(field) or "").strip().lower()
            if len(value) != length or any(
                character not in "0123456789abcdef" for character in value
            ):
                uncovered.append(f"scenario.release_identity.{field}")
        if not str(release_identity.get("source_archive_path") or "").strip():
            uncovered.append("scenario.release_identity.source_archive_path")
    for revision_key in ("project_master_revision", "cost_code_dict_revision"):
        value = scenario.get(revision_key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            uncovered.append(f"scenario.{revision_key}")
    project_manifest = scenario.get("project_master_manifest")
    if not isinstance(project_manifest, Mapping) or dict(project_manifest) != {
        "active_record_count": 438,
        "max_revision": scenario.get("project_master_revision"),
    }:
        uncovered.append("scenario.project_master_manifest")
    parent_amounts = scenario.get("parent_amounts")
    if not isinstance(parent_amounts, Mapping) or not parent_amounts:
        uncovered.append("scenario.parent_amounts")
    source_parent_amounts = scenario.get("source_parent_amounts")
    if not isinstance(source_parent_amounts, Mapping) or not source_parent_amounts:
        uncovered.append("scenario.source_parent_amounts")
    elif isinstance(parent_amounts, Mapping) and set(map(str, source_parent_amounts)) != set(
        map(str, parent_amounts)
    ):
        uncovered.append("scenario.parent_amount_identity_mismatch")
    operations = tuple(str(item) for item in scenario.get("operation_sequence") or ())
    for required in REQUIRED_OPERATION_SEQUENCE:
        if required not in operations:
            uncovered.append(f"scenario.operation_sequence.{required}")
    return uncovered


def _unauthorized_change_count(matrix: Mapping[str, Any]) -> int:
    rules = matrix.get("rules")
    if not isinstance(rules, list):
        return 0
    return sum(
        1
        for rule in rules
        if isinstance(rule, Mapping)
        and rule.get("classification") == "INTENTIONALLY_CHANGED"
        and not str(rule.get("user_approval_id") or "").strip()
    )


def _runner_binding_uncovered(
    evidence: Mapping[str, Any],
    *,
    scenario: Mapping[str, Any],
    runner_name: str,
    expected_execution_path: str,
) -> list[str]:
    uncovered: list[str] = []
    if evidence.get("execution_path") != expected_execution_path:
        uncovered.append(f"runner.{runner_name}.execution_path")
    binding = _mapping_or_empty(evidence.get("input_binding"))
    manifest = _mapping_or_empty(scenario.get("active_source_manifest"))
    expected = {
        "source_content_hash": manifest.get("content_hash"),
        "project_master_revision": scenario.get("project_master_revision"),
        "project_master_manifest": scenario.get("project_master_manifest"),
        "cost_code_dict_revision": scenario.get("cost_code_dict_revision"),
        **_mapping_or_empty(scenario.get("release_identity")),
    }
    for field, value in expected.items():
        if binding.get(field) != value:
            uncovered.append(f"runner.{runner_name}.input_binding.{field}")
    if runner_name == "cloud":
        postgres_binding = _mapping_or_empty(evidence.get("postgres_binding"))
        postgres_expected = {
            "engine": "postgresql",
            "mode": "shadow",
            "source_record_count": manifest.get("record_count"),
            "database_fingerprint": _mapping_or_empty(scenario.get("release_identity")).get(
                "database_fingerprint"
            ),
        }
        for field, value in postgres_expected.items():
            if postgres_binding.get(field) != value:
                uncovered.append(f"runner.cloud.postgres_binding.{field}")
    return uncovered


def _differential_fixture_inputs(
    matrix: Mapping[str, Any],
    *,
    legacy: Mapping[str, Any],
    cloud: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    legacy_fixtures = legacy.get("differential_fixtures")
    cloud_fixtures = cloud.get("differential_fixtures")
    legacy_mapping = dict(legacy_fixtures) if isinstance(legacy_fixtures, Mapping) else {}
    cloud_mapping = dict(cloud_fixtures) if isinstance(cloud_fixtures, Mapping) else {}
    fixture_inputs: dict[str, dict[str, Any]] = {}
    uncovered: list[str] = []
    for raw_rule in matrix.get("rules") or ():
        if not isinstance(raw_rule, Mapping):
            continue
        fixture_id = str(raw_rule.get("differential_fixture") or "").strip()
        if not fixture_id:
            continue
        if fixture_id not in legacy_mapping or fixture_id not in cloud_mapping:
            uncovered.append(f"differential_fixture.{fixture_id}")
            continue
        fixture_inputs[fixture_id] = {
            "reference": legacy_mapping[fixture_id],
            "candidate": cloud_mapping[fixture_id],
        }
    return fixture_inputs, uncovered


def _operation_differences(
    *,
    legacy: Mapping[str, Any],
    cloud: Mapping[str, Any],
    uncovered: list[str],
) -> list[dict[str, Any]]:
    legacy_operations = legacy.get("operations")
    cloud_operations = cloud.get("operations")
    legacy_mapping = dict(legacy_operations) if isinstance(legacy_operations, Mapping) else {}
    cloud_mapping = dict(cloud_operations) if isinstance(cloud_operations, Mapping) else {}
    differences: list[dict[str, Any]] = []
    for operation in REQUIRED_OPERATION_SEQUENCE:
        if operation not in legacy_mapping or operation not in cloud_mapping:
            uncovered.append(f"operation.{operation}")
            continue
        if not _valid_record_list(legacy_mapping[operation], require_nonempty=True) or not (
            _valid_record_list(cloud_mapping[operation], require_nonempty=True)
        ):
            uncovered.append(f"operation.{operation}")
            continue
        for difference in compare_semantic_records(
            _list_of_mappings(legacy_mapping[operation]),
            _list_of_mappings(cloud_mapping[operation]),
            cross_system=True,
        ):
            differences.append({"operation": operation, **difference})
    return differences


def _view_differences(
    *,
    legacy: Mapping[str, Any],
    cloud: Mapping[str, Any],
    uncovered: list[str],
    leaf_result: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    legacy_views = _mapping_or_empty(legacy.get("views"))
    cloud_views = _mapping_or_empty(cloud.get("views"))
    clients = _mapping_or_empty(cloud.get("clients"))
    account_a_views = _mapping_or_empty(_mapping_or_empty(clients.get("account_a")).get("views"))
    account_b_views = _mapping_or_empty(_mapping_or_empty(clients.get("account_b")).get("views"))
    differences: list[dict[str, Any]] = []
    approved: list[dict[str, Any]] = []
    approved_leaf_view_bindings = _approved_leaf_view_bindings(
        cloud=cloud,
        leaf_result=leaf_result,
        uncovered=uncovered,
    )
    supplier_authority = _mapping_or_empty(cloud.get("supplier_authority"))
    global_supplier_authority = supplier_authority == {
        "scope": "GLOBAL",
        "membership": "costflow.dynamic_cost.record_in_dynamic",
        "unmatched": "INCLUDE",
        "money": "numeric_decimal_round_half_up_after_aggregation",
    }
    for view in REQUIRED_VIEW_KEYS:
        if view not in legacy_views or view not in cloud_views:
            uncovered.append(f"view.{view}")
            continue
        legacy_payload = _mapping_or_empty(legacy_views[view])
        cloud_payload = _mapping_or_empty(cloud_views[view])
        if not _valid_view_payload(legacy_payload) or not _valid_view_payload(cloud_payload):
            uncovered.append(f"view.{view}.payload")
            continue
        legacy_to_cloud = _compare_view_payloads(
            view=view,
            reference=legacy_payload,
            candidate=cloud_payload,
            comparison="legacy_to_cloud",
            ignored_fields=_approved_override_view_fields(legacy, view),
        )
        if view == "supplier" and global_supplier_authority:
            retained: list[dict[str, Any]] = []
            for difference in legacy_to_cloud:
                if difference.get("kind") == "view_content_hash_invalid":
                    retained.append(difference)
                    continue
                approved.append(
                    {
                        **difference,
                        "classification": "APPROVED_GLOBAL_AUTHORITY_CHANGE",
                        "approval_id": GLOBAL_SUPPLIER_AUTHORITY_APPROVAL_ID,
                    }
                )
            legacy_to_cloud = retained
        if approved_leaf_view_bindings:
            try:
                reference_view_surface(view, cloud_payload)
            except SemanticViewSurfaceError as exc:
                uncovered.append(f"view.{view}.current_composite.{exc.code}")
                differences.extend(legacy_to_cloud)
            else:
                for difference in legacy_to_cloud:
                    bindings = approved_leaf_view_bindings.get(
                        (
                            view,
                            str(difference.get("record_identity") or ""),
                            str(difference.get("field") or ""),
                        )
                    )
                    if difference.get("kind") == "view_content_hash_invalid" or bindings is None:
                        differences.append(difference)
                        continue
                    approval_ids = sorted({binding["approval_id"] for binding in bindings})
                    leaf_identities = sorted({binding["leaf_identity"] for binding in bindings})
                    approved.append(
                        {
                            **difference,
                            "classification": "APPROVED_ORACLE_CHANGE",
                            "approval_id": (
                                approval_ids[0] if len(approval_ids) == 1 else approval_ids
                            ),
                            "leaf_identity": (
                                leaf_identities[0] if len(leaf_identities) == 1 else leaf_identities
                            ),
                            "approval_bindings": bindings,
                        }
                    )
        else:
            differences.extend(legacy_to_cloud)
        for account, account_views in (
            ("account_a", account_a_views),
            ("account_b", account_b_views),
        ):
            if view not in account_views:
                uncovered.append(f"client.{account}.view.{view}")
                continue
            account_payload = _mapping_or_empty(account_views[view])
            if not _valid_view_payload(account_payload):
                uncovered.append(f"client.{account}.view.{view}.payload")
                continue
            differences.extend(
                _compare_view_payloads(
                    view=view,
                    reference=_mapping_or_empty(cloud_views[view]),
                    candidate=account_payload,
                    comparison=f"cloud_to_{account}",
                )
            )
    return differences, approved


def _approved_leaf_view_bindings(
    *,
    cloud: Mapping[str, Any],
    leaf_result: Mapping[str, Any],
    uncovered: list[str],
) -> dict[tuple[str, str, str], list[dict[str, str]]]:
    """Validate producer-declared leaf-to-view approval tuples fail-closed."""

    raw_bindings = cloud.get("approved_leaf_view_bindings")
    if not isinstance(raw_bindings, list):
        uncovered.append("approved_leaf_view_bindings")
        return {}

    approved_changes: dict[tuple[str, str], set[str]] = {}
    for change in leaf_result.get("approved_changes") or ():
        if not isinstance(change, Mapping):
            continue
        approval_id = str(change.get("approval_id") or "").strip()
        leaf_identity = str(change.get("leaf_identity") or "").strip()
        semantic_field = _approved_leaf_semantic_field(change)
        if approval_id and leaf_identity and semantic_field:
            approved_changes.setdefault((approval_id, leaf_identity), set()).add(semantic_field)

    cloud_leaf_ids = {
        str(row.get("leaf_identity") or "").strip()
        for row in _list_of_mappings(cloud.get("leaf_rows"))
    }
    cloud_views = _mapping_or_empty(cloud.get("views"))
    validated: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    seen_tuples: set[tuple[str, str, str, str, str]] = set()
    required_keys = {
        "approval_id",
        "leaf_identity",
        "view",
        "record_identity",
        "semantic_field",
    }
    for index, raw_binding in enumerate(raw_bindings):
        if not isinstance(raw_binding, Mapping) or set(raw_binding) != required_keys:
            uncovered.append(f"approved_leaf_view_bindings.{index}.shape")
            continue
        binding = {key: str(raw_binding.get(key) or "").strip() for key in required_keys}
        if not all(binding.values()):
            uncovered.append(f"approved_leaf_view_bindings.{index}.value")
            continue
        full_tuple = (
            binding["approval_id"],
            binding["leaf_identity"],
            binding["view"],
            binding["record_identity"],
            binding["semantic_field"],
        )
        if full_tuple in seen_tuples:
            uncovered.append(f"approved_leaf_view_bindings.{index}.duplicate")
            continue
        seen_tuples.add(full_tuple)
        approval_key = (binding["approval_id"], binding["leaf_identity"])
        target_key = (
            binding["view"],
            binding["record_identity"],
            binding["semantic_field"],
        )
        target_view = _mapping_or_empty(cloud_views.get(binding["view"]))
        try:
            target_records = _index_records(
                _list_of_mappings(target_view.get("details")),
                side=f"cloud view {binding['view']}",
            )
        except SemanticParityError:
            uncovered.append(f"approved_leaf_view_bindings.{index}.provenance")
            continue
        target_record = target_records.get(binding["record_identity"])
        if (
            binding["view"] not in REQUIRED_VIEW_KEYS
            or binding["semantic_field"] not in SEMANTIC_COMPARISON_FIELDS
            or binding["leaf_identity"] not in cloud_leaf_ids
            or binding["semantic_field"] not in approved_changes.get(approval_key, set())
            or target_record is None
            or binding["semantic_field"] not in target_record
        ):
            uncovered.append(f"approved_leaf_view_bindings.{index}.provenance")
            continue
        validated.setdefault(target_key, []).append(
            {
                "approval_id": binding["approval_id"],
                "leaf_identity": binding["leaf_identity"],
            }
        )
    return validated if leaf_result.get("ready") else {}


def _approved_leaf_semantic_field(change: Mapping[str, Any]) -> str:
    approval_id = str(change.get("approval_id") or "")
    field = str(change.get("field") or "")
    if approval_id == "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27":
        if field in {"project_id", "project_name"}:
            return "project"
        if field in {"cost_code", "cost_code_description"}:
            return "cost_code"
    if approval_id == "PHASE4_AMOUNT_CONSERVATION_HARD_GATE" and field in {
        "amount",
        "rounding_delta",
    }:
        return "amount"
    return ""


def _compare_view_payloads(
    *,
    view: str,
    reference: Mapping[str, Any],
    candidate: Mapping[str, Any],
    comparison: str,
    ignored_fields: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    reference_details = _list_of_mappings(reference.get("details"))
    candidate_details = _list_of_mappings(candidate.get("details"))
    record_differences: list[dict[str, Any]] = []
    if "details" not in ignored_fields:
        try:
            record_differences = compare_semantic_records(
                reference_details,
                candidate_details,
                cross_system=comparison == "legacy_to_cloud",
            )
        except SemanticParityError as exc:
            record_differences = _semantic_shape_gaps(
                reference_details,
                candidate_details,
                error=exc,
            )
    differences = [
        {"view": view, "comparison": comparison, **difference} for difference in record_differences
    ]
    for side, payload in (("reference", reference), ("candidate", candidate)):
        expected_hash = canonical_evidence_hash(
            {
                "details": payload.get("details"),
                "footer": payload.get("footer"),
                "summary": payload.get("summary"),
            }
        )
        if str(payload.get("content_hash") or "") != expected_hash:
            differences.append(
                {
                    "view": view,
                    "comparison": comparison,
                    "field": "content_hash",
                    "side": side,
                    "reference": expected_hash,
                    "candidate": payload.get("content_hash"),
                    "kind": "view_content_hash_invalid",
                }
            )
    compared_fields = (
        ("footer", "summary")
        if comparison == "legacy_to_cloud"
        else ("footer", "summary", "revision", "content_hash")
    )
    for field in compared_fields:
        if field in ignored_fields:
            continue
        reference_raw = reference.get(field)
        candidate_raw = candidate.get(field)
        if comparison == "legacy_to_cloud":
            reference_raw = _without_revision_fields(reference_raw)
            candidate_raw = _without_revision_fields(candidate_raw)
        reference_value = _canonical_nested(reference_raw)
        candidate_value = _canonical_nested(candidate_raw)
        if reference_value == candidate_value and field in reference and field in candidate:
            continue
        differences.append(
            {
                "view": view,
                "comparison": comparison,
                "field": field,
                "reference": reference.get(field),
                "candidate": candidate.get(field),
                "kind": "view_field_mismatch",
            }
        )
    return differences


def _supplier_oracle_with_included_unmatched(
    oracle_surface: Mapping[str, Any],
    actual_surface: Mapping[str, Any],
) -> dict[str, Any]:
    """Propagate the approved unmatched-supplier class into the view oracle."""

    oracle = deepcopy(dict(oracle_surface))
    details = [dict(row) for row in oracle.get("details", ())]
    existing = {str(row.get("record_identity") or "") for row in details}
    unmatched = [
        dict(row)
        for row in actual_surface.get("details", ())
        if (
            str(row.get("record_identity") or "").startswith("supplier-na-")
            and str(row.get("record_identity") or "").endswith(":split_amount")
            and str(row.get("record_identity") or "") not in existing
        )
    ]
    if not unmatched:
        return oracle
    footer = oracle.get("footer")
    if not isinstance(footer, list):
        return oracle
    total = next(
        (
            dict(row)
            for row in footer
            if str(row.get("record_identity") or "") == "__totals__:split_amount"
        ),
        None,
    )
    if total is None:
        return oracle
    aggregate = approved_money_aggregate(
        [
            total.get("amount"),
            *(row.get("amount") for row in unmatched),
        ]
    )
    total["amount"] = "0" if aggregate == 0 else format(aggregate.normalize(), "f")
    oracle["details"] = sorted(
        [*details, *unmatched],
        key=lambda row: str(row.get("record_identity") or ""),
    )
    oracle["footer"] = [
        total if str(row.get("record_identity") or "") == "__totals__:split_amount" else dict(row)
        for row in footer
    ]
    summary = dict(oracle.get("summary") or {})
    summary["record_count"] = len(oracle["details"])
    oracle["summary"] = summary
    return oracle


def _actual_view_differences(
    *,
    cloud: Mapping[str, Any],
    uncovered: list[str],
    approved: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    current_views = _mapping_or_empty(cloud.get("views"))
    actual_views = _mapping_or_empty(cloud.get("actual_views"))
    clients = _mapping_or_empty(cloud.get("clients"))
    differences: list[dict[str, Any]] = []
    for view in REQUIRED_VIEW_KEYS:
        oracle_payload = _mapping_or_empty(current_views.get(view))
        reference = _mapping_or_empty(actual_views.get(view))
        if not _valid_view_payload(oracle_payload):
            uncovered.append(f"actual_view.{view}.oracle_payload")
            continue
        if not _valid_view_payload(reference):
            uncovered.append(f"actual_view.{view}.payload")
            continue
        try:
            oracle_surface = reference_view_surface(view, oracle_payload)
            actual_surface = rebuild_actual_view_surface(view, reference)
        except SemanticViewSurfaceError as exc:
            uncovered.append(f"actual_view.{view}.{exc.code}")
            continue
        comparison_oracle = (
            _supplier_oracle_with_included_unmatched(oracle_surface, actual_surface)
            if view == "supplier"
            else oracle_surface
        )
        for difference in compare_view_surfaces(
            comparison_oracle,
            actual_surface,
            cross_system=True,
        ):
            classified = {
                "view": view,
                "comparison": "current_composite_oracle_to_actual",
                **difference,
            }
            if _approved_contract_order_metadata_difference(classified):
                approved.append(
                    {
                        **classified,
                        "classification": "APPROVED_CONTRACT_ORDER_METADATA_CHANGE",
                        "approval_id": CONTRACT_ORDER_METADATA_APPROVAL_ID,
                    }
                )
            else:
                differences.append(classified)
        for account in ("account_a", "account_b"):
            account_views = _mapping_or_empty(
                _mapping_or_empty(clients.get(account)).get("actual_views")
            )
            candidate = _mapping_or_empty(account_views.get(view))
            if not _valid_view_payload(candidate):
                uncovered.append(f"client.{account}.actual_view.{view}.payload")
                continue
            try:
                candidate_surface = rebuild_actual_view_surface(view, candidate)
            except SemanticViewSurfaceError as exc:
                uncovered.append(f"client.{account}.actual_view.{view}.{exc.code}")
                continue
            account_oracle = (
                _supplier_oracle_with_included_unmatched(
                    oracle_surface,
                    candidate_surface,
                )
                if view == "supplier"
                else oracle_surface
            )
            for difference in compare_view_surfaces(
                account_oracle,
                candidate_surface,
                cross_system=True,
            ):
                classified = {
                    "view": view,
                    "comparison": f"current_composite_oracle_to_{account}_actual",
                    **difference,
                }
                if _approved_contract_order_metadata_difference(classified):
                    approved.append(
                        {
                            **classified,
                            "classification": "APPROVED_CONTRACT_ORDER_METADATA_CHANGE",
                            "approval_id": CONTRACT_ORDER_METADATA_APPROVAL_ID,
                        }
                    )
                else:
                    differences.append(classified)
            for field in (
                "details",
                "footer",
                "summary",
                "revision",
                "content_hash",
                "canonical_surface_hash",
            ):
                if _canonical_nested(reference.get(field)) == _canonical_nested(
                    candidate.get(field)
                ):
                    continue
                differences.append(
                    {
                        "view": view,
                        "comparison": f"actual_view_to_{account}",
                        "field": field,
                        "reference": reference.get(field),
                        "candidate": candidate.get(field),
                        "kind": "actual_view_field_mismatch",
                    }
                )
            if _canonical_nested(
                _actual_business_source(reference.get("source"))
            ) != _canonical_nested(_actual_business_source(candidate.get("source"))):
                differences.append(
                    {
                        "view": view,
                        "comparison": f"actual_view_to_{account}",
                        "field": "source",
                        "reference": _actual_business_source(reference.get("source")),
                        "candidate": _actual_business_source(candidate.get("source")),
                        "kind": "actual_view_field_mismatch",
                    }
                )
    return differences


def _approved_contract_order_metadata_difference(
    difference: Mapping[str, Any],
) -> bool:
    """Accept only cost-code display deltas that are pure contract reordering."""

    if (
        difference.get("view") != "cost_code"
        or difference.get("kind") != "actual_view_record_mismatch"
        or difference.get("field") != "details"
    ):
        return False
    reference = difference.get("reference")
    candidate = difference.get("candidate")
    if not isinstance(reference, Mapping) or not isinstance(candidate, Mapping):
        return False
    normalized_reference = _normalize_contract_order_metadata(reference)
    normalized_candidate = _normalize_contract_order_metadata(candidate)
    return (
        normalized_reference is not None
        and normalized_candidate is not None
        and _canonical_nested(normalized_reference) == _canonical_nested(normalized_candidate)
    )


def _normalize_contract_order_metadata(record: Mapping[str, Any]) -> dict[str, Any] | None:
    normalized = deepcopy(dict(record))
    split_result = normalized.get("split_result")
    if not isinstance(split_result, Mapping):
        return None
    split_result = deepcopy(dict(split_result))
    display_row = split_result.get("display_row")
    if not isinstance(display_row, Mapping):
        return None
    display_row = deepcopy(dict(display_row))
    contract_display = display_row.get("contract_display")
    cells = display_row.get("cells")
    if not isinstance(contract_display, Mapping) or not isinstance(cells, Mapping):
        return None
    contract_display = deepcopy(dict(contract_display))
    amount_lines = contract_display.get("amount_lines")
    scope_lines = contract_display.get("scope_lines")
    if (
        not isinstance(amount_lines, list)
        or not all(isinstance(line, Mapping) for line in amount_lines)
        or not isinstance(scope_lines, list)
        or not all(isinstance(line, str) for line in scope_lines)
        or len(scope_lines) % 2
    ):
        return None
    normalized_amount_lines = [
        {key: value for key, value in dict(line).items() if key != "ordinal"}
        for line in amount_lines
    ]
    normalized_amount_lines.sort(key=_canonical_nested)
    scope_pairs = [tuple(scope_lines[index : index + 2]) for index in range(0, len(scope_lines), 2)]
    scope_pairs.sort(key=_canonical_nested)
    normalized_scope_lines = [line for pair in scope_pairs for line in pair]
    amount_text = "\n".join(str(line.get("display") or "") for line in normalized_amount_lines)
    scope_text = "\n".join(normalized_scope_lines)
    contract_display["amount_lines"] = normalized_amount_lines
    contract_display["amount_text"] = amount_text
    contract_display["scope_lines"] = normalized_scope_lines
    contract_display["scope_text"] = scope_text
    normalized_cells = deepcopy(dict(cells))
    normalized_cells["subject_contract_amount"] = amount_text
    normalized_cells["subject_contract_names"] = scope_text
    display_row["cells"] = normalized_cells
    display_row["contract_display"] = contract_display
    split_result["display_row"] = display_row
    normalized["split_result"] = split_result
    return normalized


def _approved_override_view_fields(
    legacy: Mapping[str, Any],
    view: str,
) -> frozenset[str]:
    """Return only sections explicitly bound to an approved 2.2.2 override."""

    sources = _mapping_or_empty(legacy.get("view_oracle_sources"))
    view_sources = _mapping_or_empty(sources.get(view))
    approved: set[str] = set()
    for section in ("details", "footer", "summary"):
        receipt = _mapping_or_empty(view_sources.get(section))
        if (
            receipt.get("oracle_profile") == "approved_2_2_2_override"
            and str(receipt.get("approval_reference") or "").strip()
        ):
            approved.add(section)
    return frozenset(approved)


def _actual_business_source(value: Any) -> Any:
    """Exclude per-account preferences while retaining business source binding."""

    if not isinstance(value, Mapping):
        return value
    source = deepcopy(dict(value))
    snapshot = source.get("snapshot")
    if isinstance(snapshot, Mapping):
        snapshot = deepcopy(dict(snapshot))
        payload = snapshot.get("payload")
        if isinstance(payload, Mapping):
            payload = deepcopy(dict(payload))
            payload.pop("preferences", None)
            snapshot["payload"] = payload
        source["snapshot"] = snapshot
    source.pop("snapshot_hash", None)
    return source


def _semantic_shape_gaps(
    reference: list[dict[str, Any]],
    candidate: list[dict[str, Any]],
    *,
    error: SemanticParityError,
) -> list[dict[str, Any]]:
    """Describe every malformed semantic field without discarding sibling evidence."""
    gaps: list[dict[str, Any]] = []
    for side, rows in (("reference", reference), ("candidate", candidate)):
        grouped: dict[str, list[str]] = {}
        for position, row in enumerate(rows):
            record_key = _diagnostic_record_key(row, position=position)
            for field in SEMANTIC_COMPARISON_FIELDS:
                if field in row and (field != "record_identity" or str(row[field]).strip()):
                    continue
                grouped.setdefault(field, []).append(record_key)
        for field, record_keys in sorted(grouped.items()):
            gaps.append(
                {
                    "kind": "semantic_shape_gap",
                    "side": side,
                    "field": field,
                    "count": len(record_keys),
                    "first_record_keys": record_keys[:10],
                }
            )
    if gaps:
        return gaps
    return [
        {
            "kind": "semantic_shape_error",
            "side": "comparison",
            "field": "record_identity",
            "count": 1,
            "first_record_keys": [],
            "error": str(error),
            "evidence": dict(error.evidence),
        }
    ]


def _diagnostic_record_key(row: Mapping[str, Any], *, position: int) -> str:
    for field in ("record_identity", "row_key", "id", "row_id"):
        value = str(row.get(field) or "").strip()
        if value:
            return value
    source_key = str(row.get("source_key") or "").strip()
    record_key = str(row.get("record_key") or "").strip()
    if source_key or record_key:
        return f"{source_key}:{record_key}"
    return f"position:{position}"


def _red_gate(*, uncovered: list[str], unauthorized_changes: int = 0) -> dict[str, Any]:
    return {
        "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
        "ready": False,
        "matrix": {"ready": False, "results": []},
        "leaf_multiset": {
            "ready": False,
            "difference_counts": {category: 0 for category in LEAF_DIFFERENCE_CATEGORIES},
            "differences": [],
        },
        "operation_differences": [],
        "view_differences": [],
        "actual_view_differences": [],
        "uncovered": list(uncovered),
        "unauthorized_changes": unauthorized_changes,
    }


def _list_of_mappings(value: Any) -> list[dict[str, Any]]:
    if not _valid_record_list(value, require_nonempty=False):
        raise SemanticParityError("semantic record evidence must be a list of objects")
    return [dict(item) for item in value]


def _valid_record_list(value: Any, *, require_nonempty: bool) -> bool:
    return (
        isinstance(value, list)
        and (bool(value) or not require_nonempty)
        and all(isinstance(item, Mapping) for item in value)
    )


def _valid_view_payload(value: Mapping[str, Any]) -> bool:
    return (
        _valid_record_list(value.get("details"), require_nonempty=False)
        and isinstance(value.get("footer"), (Mapping, list))
        and isinstance(value.get("summary"), Mapping)
        and bool(str(value.get("revision") or "").strip())
        and bool(str(value.get("content_hash") or "").strip())
    )


def _mapping_or_empty(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _leaf_value(field: str, value: Any) -> Any:
    if field in {"amount", "rounding_delta"}:
        return _currency_decimal(value, field=field)
    return _canonical_nested(value)


def _decimal(value: Any, *, field: str) -> Decimal:
    try:
        return Decimal(str(value)).normalize()
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise SemanticParityError(
            f"semantic numeric field {field} is invalid", evidence={"value": value}
        ) from exc


def approved_money_aggregate(values: Iterable[Any]) -> Decimal:
    """Sum monetary values exactly and round once using approved 2.2.2 rules."""

    total = sum(
        (_decimal(value, field="amount") for value in values),
        Decimal("0"),
    )
    return total.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _currency_decimal(value: Any, *, field: str) -> Decimal:
    return _decimal(value, field=field).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def _without_revision_fields(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _without_revision_fields(item)
            for key, item in value.items()
            if str(key) != "revision"
        }
    if isinstance(value, list):
        return [_without_revision_fields(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_without_revision_fields(item) for item in value)
    return value


def _semantic_value(field: str, value: Any) -> Any:
    if field in _NUMERIC_FIELDS:
        try:
            return Decimal(str(value)).normalize()
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise SemanticParityError(
                f"semantic numeric field {field} is invalid", evidence={"value": value}
            ) from exc
    return _canonical_nested(value)


def _canonical_nested(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple(
            (str(key), _canonical_nested(item))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_nested(item) for item in value)
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n")
    return value


def _resolve_reference(reference: str) -> Any:
    parts = reference.split(".")
    for index in range(len(parts), 0, -1):
        module_name = ".".join(parts[:index])
        try:
            resolved: Any = importlib.import_module(module_name)
        except ImportError:
            continue
        for attribute in parts[index:]:
            resolved = getattr(resolved, attribute)
        return resolved
    raise ImportError(f"cannot import canonical reference {reference}")


def _difference(
    identity: str,
    *,
    field: str,
    reference: Any,
    candidate: Any,
    kind: str,
) -> dict[str, Any]:
    return {
        "record_identity": identity,
        "field": field,
        "reference": reference,
        "candidate": candidate,
        "kind": kind,
    }
