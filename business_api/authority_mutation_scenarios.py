"""Deterministic typed-mutation scenarios for the cloud-authority terminal.

The registry owns safe requests for every shipping typed mutation. Runtime
permission, OCC, idempotency, revision, audit, and PostgreSQL evidence must be
observed by the terminal driver itself.
"""

from __future__ import annotations

import copy
from typing import Any

from costflow.services.financial_ledger import RULE_VERSION as LEDGER_RULE_VERSION

from .postgres_mutations import MUTATION_HANDLERS

SCHEMA = "costflow.authority_mutation_scenarios.v1"
FORBIDDEN_RESULT_FIELDS = frozenset(
    {
        "authoritative_readback",
        "dead_letter",
        "dead_letter_verified",
        "idempotency",
        "lease",
        "occ_revision",
        "passed",
        "permission",
        "postgres_roundtrip",
        "retry",
        "retry_verified",
        "same_content_hash",
        "same_revision",
    }
)

_PROJECT = "authority-project"
_TARGET_PROJECT = "authority-project-renamed"
_OFF_PROCESS_COST = "22222222-2222-5222-8222-222222222222"
_PAYMENT_ID = "11111111-1111-5111-8111-111111111111"
_SPLIT_ROW = "920001-L3-authority"
_CONTRACT = "authority-contract"
_CONTRACT_LINE = "authority-contract-line"


def _idempotency(operation: str, entity_type: str) -> str:
    return f"authority-fixture-{operation}-{entity_type}"


def _mutation(
    operation: str,
    entity_type: str,
    entity_id: str,
    payload: dict[str, Any],
    *,
    setup: tuple[str, ...],
    evidence: tuple[str, ...],
    expected_revision: int = 0,
    revision_scope: str = "row",
    field_key: str = "",
    guard_revisions: dict[str, int] | None = None,
) -> dict[str, Any]:
    key = _idempotency(operation, entity_type)
    return {
        "operation": operation,
        "entity_type": entity_type,
        "classification": "RESOLVED",
        "setup_dependencies": list(setup),
        "request": {
            "operation": operation,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "base_revision": expected_revision,
            "expected_revision": expected_revision,
            "revision_scope": revision_scope,
            "field_key": field_key or None,
            "guard_revisions": dict(guard_revisions or {}),
            "payload": copy.deepcopy(payload),
            "client_mutation_id": key,
            "actor_session_id": "authority-session-a",
            "idempotency_key": key,
        },
        "expectations": {
            "permission_contract": {
                "allowed_role": "admin",
                "denied_role": "guest",
                "denied_code": "business_permission_denied",
            },
            "occ_contract": {
                "replay_expected_revision": "readback_revision",
                "stale_code": "revision_conflict",
            },
            "idempotency_contract": {
                "replay_key": key,
                "duplicate_business_write": 0,
            },
        },
        "evidence": list(evidence),
    }


def _upsert_delete_restore(
    entity_type: str,
    entity_id: str,
    payload: dict[str, Any],
    *,
    setup_prefix: str,
    common_setup: tuple[str, ...] = (),
    evidence: tuple[str, ...],
) -> list[dict[str, Any]]:
    return [
        _mutation(
            "upsert",
            entity_type,
            entity_id,
            payload,
            setup=(*common_setup, f"{setup_prefix}:absent"),
            evidence=evidence,
        ),
        _mutation(
            "delete",
            entity_type,
            entity_id,
            {},
            setup=(*common_setup, f"{setup_prefix}:active_revision_1"),
            evidence=evidence,
            expected_revision=1,
        ),
        _mutation(
            "restore",
            entity_type,
            entity_id,
            {},
            setup=(*common_setup, f"{setup_prefix}:deleted_revision_1"),
            evidence=evidence,
            expected_revision=1,
        ),
    ]


_MUTATIONS: list[dict[str, Any]] = [
    _mutation(
        "upsert", "financial_ledger", _PROJECT,
        {"project_id": _PROJECT, "mode": "complete", "rule_version": LEDGER_RULE_VERSION, "currency": "USD", "currency_confirmed": True, "lines": []},
        setup=("project:authority-project:active", "financial_ledger:authority-project:absent"),
        evidence=("tests/test_financial_ledger_postgres.py", "tests/test_financial_ledger_desktop_postgres.py"),
    ),
    _mutation(
        "bind",
        "project_mapping",
        "Authority Project Token",
        {"project_id": _PROJECT},
        setup=("project:authority-project:active", "project_mapping:token:absent"),
        evidence=("business_api/postgres_mutations.py:apply_project_mapping_mutation",),
    ),
    _mutation(
        "unbind",
        "project_mapping",
        "Authority Project Token",
        {},
        setup=("project_mapping:token:bound_revision_1",),
        evidence=("business_api/postgres_mutations.py:apply_project_mapping_mutation",),
        expected_revision=1,
    ),
    _mutation(
        "restore_automatic",
        "project_mapping",
        "Authority Project Token",
        {},
        setup=("project_mapping:token:bound_revision_1",),
        evidence=("business_api/postgres_mutations.py:apply_project_mapping_mutation",),
        expected_revision=1,
    ),
    _mutation(
        "upsert",
        "project_profile",
        _PROJECT,
        {"field_key": "project_type", "new_value": "Residential"},
        setup=("project:authority-project:active", "project_profile:authority-project:absent"),
        evidence=("tests/test_business_api_postgres_roundtrip.py",),
        field_key="project_type",
        revision_scope="field",
    ),
    _mutation(
        "upsert",
        "project_master",
        _PROJECT,
        {
            "field_key": "project_info_project_name",
            "new_value": "Authority Project",
            "project_number": "AUTH-001",
        },
        setup=("project:authority-project:absent",),
        evidence=("tests/test_master_backend_contracts.py",),
        field_key="project_info_project_name",
        revision_scope="field",
    ),
    _mutation(
        "delete",
        "project_master",
        _PROJECT,
        {},
        setup=("project:authority-project:active_revision_1",),
        evidence=("tests/test_master_backend_contracts.py",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "project_master",
        _PROJECT,
        {},
        setup=("project:authority-project:deleted_revision_1",),
        evidence=("tests/test_master_backend_contracts.py",),
        expected_revision=1,
    ),
    _mutation(
        "upsert",
        "vendor_master",
        "authority-vendor",
        {"field_key": "supplier_name", "new_value": "Authority Vendor"},
        setup=("vendor:authority-vendor:absent",),
        evidence=("tests/test_master_backend_contracts.py",),
        field_key="supplier_name",
        revision_scope="field",
    ),
    _mutation(
        "delete",
        "vendor_master",
        "authority-vendor",
        {},
        setup=("vendor:authority-vendor:active_revision_1",),
        evidence=("tests/test_master_backend_contracts.py",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "vendor_master",
        "authority-vendor",
        {},
        setup=("vendor:authority-vendor:deleted_revision_1",),
        evidence=("tests/test_master_backend_contracts.py",),
        expected_revision=1,
    ),
    _mutation(
        "upsert",
        "project_cost_override",
        f"{_PROJECT}:override_pending_cost",
        {
            "project_id": _PROJECT,
            "field_key": "override_pending_cost",
            "new_value": "250.00",
            "default_value_at_edit": "0",
            "reason": "authority fixture",
        },
        setup=("project:authority-project:active",),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
        field_key="override_pending_cost",
        revision_scope="field",
    ),
    _mutation(
        "upsert",
        "cost_code_override",
        f"{_PROJECT}:01-10-0000:unincurred",
        {
            "project_id": _PROJECT,
            "cost_code": "01-10-0000",
            "field_key": "unincurred",
            "cost_code_level": 2,
            "new_value": "250.00",
            "default_value_at_edit": "0",
            "reason": "authority fixture",
        },
        setup=(
            "project:authority-project:active",
            "cost_code:01-10-0000:active_level_2",
            "cost_code_override:authority-project:01-10-0000:unincurred:absent",
        ),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        field_key="unincurred",
    ),
    _mutation(
        "upsert",
        "custom_column",
        "project_info:custom_authority_note",
        {
            "view_key": "project_info",
            "column_key": "custom_authority_note",
            "label": "Authority note",
            "value_type": "text",
            "order_index": 990,
        },
        setup=("custom_column:project_info:custom_authority_note:absent",),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
    ),
    _mutation(
        "upsert",
        "custom_cell_value",
        f"project_info:{_PROJECT}:custom_authority_note",
        {
            "view_key": "project_info",
            "row_key": _PROJECT,
            "column_key": "custom_authority_note",
            "project_id": _PROJECT,
            "new_value": "Fixture value",
        },
        setup=(
            "project:authority-project:active",
            "custom_column:project_info:custom_authority_note:active",
        ),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
    ),
    _mutation(
        "upsert",
        "user_column_pref",
        "flow",
        {"view_key": "flow", "preferences": {"hidden": ["remark"]}},
        setup=("user_column_pref:authority-user:flow:absent",),
        evidence=("business_api/postgres_mutations.py:apply_user_column_pref_mutation",),
    ),
    _mutation(
        "delete",
        "user_column_pref",
        "flow",
        {"view_key": "flow"},
        setup=("user_column_pref:authority-user:flow:active_revision_1",),
        evidence=("business_api/postgres_mutations.py:apply_user_column_pref_mutation",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "user_column_pref",
        "flow",
        {"view_key": "flow"},
        setup=("user_column_pref:authority-user:flow:deleted_revision_1",),
        evidence=("business_api/postgres_mutations.py:apply_user_column_pref_mutation",),
        expected_revision=1,
    ),
    _mutation(
        "upsert",
        "cell_state",
        "920001:include_in_dynamic",
        {
            "record_id": 920001,
            "column": "include_in_dynamic",
            "project_id": _PROJECT,
            "new_value": "yes",
        },
        setup=("project:authority-project:active", "source_leaf:record_id_920001:active"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        field_key="include_in_dynamic",
        revision_scope="field",
    ),
    _mutation(
        "upsert",
        "vendor_resolution_override",
        "920001",
        {
            "record_id": 920001,
            "source_key": "authority-source",
            "record_key": "authority-record-920001",
            "project_id": _PROJECT,
            "project_ids": [_PROJECT],
            "field_key": "recognized_vendor_name",
            "new_value": "Authority Vendor",
        },
        setup=(
            "project:authority-project:active",
            "vendor:authority-vendor:active",
            "source_leaf:record_id_920001:active",
            "vendor_resolution_override:920001:absent",
        ),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        field_key="recognized_vendor_name",
    ),
    _mutation(
        "upsert",
        "contract_vendor_resolution_override",
        _CONTRACT,
        {
            "contract_id": _CONTRACT,
            "project_id": _PROJECT,
            "project_ids": [_PROJECT],
            "field_key": "recognized_vendor_name",
            "new_value": "Authority Vendor",
        },
        setup=(
            "project:authority-project:active",
            "vendor:authority-vendor:active",
            "contract:authority-contract:active",
            "contract_vendor_resolution_override:authority-contract:absent",
        ),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        field_key="recognized_vendor_name",
    ),
    _mutation(
        "upsert",
        "flow_amount_override",
        "920001",
        {
            "record_id": 920001,
            "source_key": "authority-source",
            "record_key": "authority-record-920001",
            "project_id": _PROJECT,
            "project_ids": [_PROJECT],
            "field_key": "amount",
            "new_value": "125.00",
        },
        setup=(
            "project:authority-project:active",
            "source_leaf:record_id_920001:active",
            "flow_amount_override:920001:absent",
        ),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        field_key="amount",
    ),
    _mutation(
        "delete",
        "cell_state",
        "920001:include_in_dynamic",
        {"record_id": 920001, "column": "include_in_dynamic", "project_id": _PROJECT},
        setup=("source_leaf:record_id_920001:active", "cell_state:920001:active_revision_1"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "cell_state",
        "920001:include_in_dynamic",
        {"record_id": 920001, "column": "include_in_dynamic", "project_id": _PROJECT},
        setup=("source_leaf:record_id_920001:active", "cell_state:920001:deleted_revision_1"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
    ),
    _mutation(
        "delete",
        "cost_report_snapshot",
        "authority-report-snapshot",
        {"project_id": _PROJECT},
        setup=("project:authority-project:active", "report_snapshot:authority:active_revision_1"),
        evidence=("business_api/postgres_mutations.py:apply_cost_report_snapshot_mutation",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "cost_report_snapshot",
        "authority-report-snapshot",
        {"project_id": _PROJECT},
        setup=("project:authority-project:active", "report_snapshot:authority:deleted_revision_1"),
        evidence=("business_api/postgres_mutations.py:apply_cost_report_snapshot_mutation",),
        expected_revision=1,
    ),
    _mutation(
        "upsert",
        "contract_row_override",
        _SPLIT_ROW,
        {"row_id": _SPLIT_ROW, "project_id": _PROJECT, "contract_ids": [_CONTRACT]},
        setup=("project:authority-project:active", "contract:authority-contract:active"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    *_upsert_delete_restore(
        "off_process_cost",
        _OFF_PROCESS_COST,
        {
            "row_id": _OFF_PROCESS_COST,
            "project_id": _PROJECT,
            "project_name": "Authority Project",
            "cost_code": "01-00-0010",
            "amount": "5000.00",
            "cost_item": "Authority cost",
            "include_in_dynamic": "yes",
        },
        setup_prefix="off_process_cost:authority",
        common_setup=("project:authority-project:active",),
        evidence=("tests/test_financial_authority_postgres.py",),
    ),
    _mutation(
        "upsert",
        "off_process_payment",
        "new",
        {
            "off_process_cost_id": _OFF_PROCESS_COST,
            "amount": "1200.00",
            "paid_at": "2026-07-15",
            "payee": "Authority Vendor",
            "idempotency_key": _idempotency("upsert", "off_process_payment"),
        },
        setup=("off_process_cost:authority:active",),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    _mutation(
        "delete",
        "off_process_payment",
        _PAYMENT_ID,
        {},
        setup=("off_process_cost:authority:active", "off_process_payment:fixed:active_revision_1"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "off_process_payment",
        _PAYMENT_ID,
        {},
        setup=("off_process_cost:authority:active", "off_process_payment:fixed:deleted_revision_1"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
    ),
    _mutation(
        "insert",
        "split_row",
        _SPLIT_ROW,
        {
            "row_id": _SPLIT_ROW,
            "record_id": 920001,
            "level": 3,
            "sort_order": 1,
            "recognized_project_id": _PROJECT,
            "project_name": "Authority Project",
            "cost_code": "01-00-0010",
            "split_amount": "100.00",
        },
        setup=("project:authority-project:active", "split_row:authority:absent"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    _mutation(
        "update",
        "split_row",
        _SPLIT_ROW,
        {
            "row_id": _SPLIT_ROW,
            "recognized_project_id": _PROJECT,
            "field_key": "split_amount",
            "new_value": "125.00",
        },
        setup=("project:authority-project:active", "split_row:authority:active_revision_1"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
        field_key="split_amount",
        revision_scope="field",
    ),
    _mutation(
        "delete",
        "split_row",
        _SPLIT_ROW,
        {"row_id": _SPLIT_ROW},
        setup=("split_row:authority:active_revision_1",),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "split_row",
        _SPLIT_ROW,
        {"row_id": _SPLIT_ROW, "recognized_project_id": _PROJECT},
        setup=("project:authority-project:active", "split_row:authority:deleted_revision_1"),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
    ),
    *_upsert_delete_restore(
        "contract_ledger",
        _CONTRACT,
        {
            "id": _CONTRACT,
            "project_id": _PROJECT,
            "contract_name": "Authority Contract",
            "contract_amount": "8000.00",
        },
        setup_prefix="contract:authority",
        common_setup=("project:authority-project:active",),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    *_upsert_delete_restore(
        "contract_ledger_line",
        _CONTRACT_LINE,
        {
            "id": _CONTRACT_LINE,
            "contract_id": _CONTRACT,
            "project_id": _PROJECT,
            "scope_cost_code": "01-00-0010",
            "split_amount": "6000.00",
        },
        setup_prefix="contract_line:authority",
        common_setup=(
            "project:authority-project:active",
            "contract:authority-contract:active",
        ),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    *_upsert_delete_restore(
        "worker_master",
        "authority-worker",
        {"id": "authority-worker", "worker_name": "Authority Worker", "labor_trade": "Carpenter"},
        setup_prefix="worker:authority",
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    *_upsert_delete_restore(
        "cost_code_dict",
        "01-00-0010",
        {"code": "01-00-0010", "description": "Authority framing", "level": 3},
        setup_prefix="cost_code:01-00-0010",
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
    ),
    *_upsert_delete_restore(
        "knowledge_base_entry",
        "920001",
        {"content": "Authority knowledge", "title": "Fixture"},
        setup_prefix="knowledge:920001",
        evidence=("tests/test_business_api_cloud_authority_targets.py",),
    ),
    *_upsert_delete_restore(
        "reconciliation_result",
        "920002",
        {"status": "matched", "payload": {"fixture": True}},
        setup_prefix="reconciliation:920002",
        evidence=("tests/test_business_api_cloud_authority_targets.py",),
    ),
    *_upsert_delete_restore(
        "ai_cost_analysis",
        "authority-ai-analysis",
        {"id": "authority-ai-analysis", "project_id": _PROJECT, "status": "pending"},
        setup_prefix="ai_analysis:authority",
        common_setup=("project:authority-project:active",),
        evidence=("tests/test_business_api_cloud_authority_targets.py",),
    ),
    *_upsert_delete_restore(
        "source_version_record",
        "authority-source:authority-version",
        {
            "source_key": "authority-source",
            "version_id": "authority-version",
            "row_count": 1,
            "artifact_hash": "a" * 64,
        },
        setup_prefix="source_version:authority",
        evidence=("tests/test_business_api_cloud_authority_targets.py",),
    ),
    _mutation(
        "upsert",
        "project_budget_version",
        _PROJECT,
        {
            "project_id": _PROJECT,
            "version": {
                "version_id": "authority-budget-v1",
                "budget_amount": "20000.00",
                "tab_alias": "Authority budget",
                "snapshot": [],
            },
        },
        setup=("project:authority-project:active", "budget:authority-project:absent"),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
    ),
    _mutation(
        "set_current",
        "project_budget_version",
        _PROJECT,
        {"project_id": _PROJECT, "version_id": "authority-budget-v1"},
        setup=("project:authority-project:active", "budget:authority-project:v1_active_revision_1"),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
        expected_revision=1,
    ),
    _mutation(
        "soft_delete",
        "project_budget_version",
        _PROJECT,
        {"project_id": _PROJECT},
        setup=("project:authority-project:active", "budget_tab:authority-project:active_revision_1"),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
        expected_revision=1,
    ),
    _mutation(
        "restore",
        "project_budget_version",
        _PROJECT,
        {"project_id": _PROJECT},
        setup=("project:authority-project:active", "budget_tab:authority-project:deleted_revision_1"),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
        expected_revision=1,
    ),
    _mutation(
        "update_current",
        "project_budget_version",
        _PROJECT,
        {"project_id": _PROJECT, "budget_amount": "21000.00"},
        setup=("project:authority-project:active", "budget:authority-project:current_revision_1"),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
        expected_revision=1,
    ),
    _mutation(
        "hard_delete",
        "project_budget_version",
        _PROJECT,
        {"project_id": _PROJECT},
        setup=("project:authority-project:active", "budget_tab:authority-project:active_revision_1"),
        evidence=("tests/test_postgres_mutations_schema_compat.py",),
        expected_revision=1,
    ),
    _mutation(
        "rename",
        "project_budget_version",
        _PROJECT,
        {"project_id": _PROJECT, "new_project_id": _TARGET_PROJECT, "new_alias": "Renamed"},
        setup=(
            "project:authority-project:active",
            "project:authority-project-renamed:active",
            "budget:authority-project:current_revision_1",
            "budget:authority-project-renamed:absent",
        ),
        evidence=("tests/test_postgres_mutation_gap_closure.py",),
        expected_revision=1,
        guard_revisions={f"project_budget_version:{_TARGET_PROJECT}": 0},
    ),
]


def _validate_registry() -> None:
    mutation_keys = {
        (str(row.get("operation") or ""), str(row.get("entity_type") or ""))
        for row in _MUTATIONS
    }
    if len(_MUTATIONS) != len(mutation_keys) or mutation_keys != set(MUTATION_HANDLERS):
        raise RuntimeError("authority mutation scenario registry drift")


def mutation_scenarios() -> tuple[dict[str, Any], ...]:
    """Return isolated copies of the exact typed-mutation scenario matrix."""
    _validate_registry()
    return tuple(copy.deepcopy(_MUTATIONS))


def mutation_scenario_manifest() -> dict[str, Any]:
    """Return machine-readable requests without claiming terminal execution."""
    mutations = mutation_scenarios()
    unresolved = [
        {
            key: row[key]
            for key in ("operation", "entity_type", "reason")
            if key in row
        }
        for row in mutations
        if row.get("classification") == "UNRESOLVED"
    ]
    return {
        "schema": SCHEMA,
        "ready": False,
        "terminal_execution": "not_started",
        "cardinality": {"mutations": len(mutations)},
        "mutations": list(mutations),
        "unresolved": unresolved,
    }


_validate_registry()
