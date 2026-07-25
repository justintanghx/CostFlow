"""Tracked execution contract for semantic-parity evidence producers.

The scenario supplies data and runtime values only.  It cannot select modules,
HTTP paths, database queries, coverage, or output selectors; those are frozen in
this exact-H module so a caller cannot manufacture a green comparison.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import urllib.parse
from collections.abc import Mapping
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from typing import Any

from .semantic_parity import (
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_ORACLE_PROFILES,
    REQUIRED_RULE_IDS,
    REQUIRED_VIEW_KEYS,
    SEMANTIC_COMPARISON_FIELDS,
    composite_oracle_contract,
)

LEGACY_COMMIT = "08a6e0c0662752ee8797a8a0af288ae02d3932a2"
LEGACY_TREE = "4edf410f21026441a88e772648a331e3187629db"
CALCULATION_COMMIT = "265c93fef12035a72bce302b5893c74e7985a879"
CALCULATION_TREE = "bf7be04e6233a6638cdacbd2206dafef0a1e9759"
CALCULATION_TAG = "v2.2.0-phase9"

# Paths and methods are deliberately code-owned.  Values inside mutation bodies
# are supplied by the canonical scenario, but the caller cannot redirect them.
CLOUD_OPERATION_METHOD = "POST"
CLOUD_OPERATION_PATH = "/mutations"
CLOUD_OPERATION_ADAPTERS = {
    "create": {"operation": "upsert", "entity_type": "ai_cost_analysis"},
    "edit": {"operation": "upsert", "entity_type": "ai_cost_analysis"},
    "delete": {"operation": "delete", "entity_type": "ai_cost_analysis"},
    "restore": {"operation": "restore", "entity_type": "ai_cost_analysis"},
    "reimport": {"operation": "upsert", "entity_type": "source_version_record"},
    "dict_revision": {"operation": "upsert", "entity_type": "cost_code_dict"},
    "contract_attribution": {
        "operation": "upsert",
        "entity_type": "contract_row_override",
    },
    "offprocess_payments": {
        "operation": "upsert",
        "entity_type": "off_process_payment",
    },
    "job_retry": {"operation": "upsert", "entity_type": "cost_code_dict"},
    "concurrent_edit": {"operation": "upsert", "entity_type": "ai_cost_analysis"},
}
CLOUD_VIEW_PATHS = {
    "cost_summary": "/read-models/cost-summary?project_ids={project_id}",
    "project_info": "/read-models/project-info",
    "cost_code": "/read-models/analysis/cost_code?project_ids={project_id}",
    "flow": "/read-models/flow-projection?project_ids={project_id}",
    "supplier": "/read-models/analysis/supplier?project_ids={project_id}",
    "metrics": "/read-models/analysis/metrics?project_ids={project_id}",
    "fee_category": "/read-models/analysis/fee_category?project_ids={project_id}",
    "cost_code_dict": "/read-models/cost-code-dict",
    "project_budget": "/read-models/project-budgets/{project_id}",
    "contract_ledger": "/read-models/contract-ledger?project_ids={project_id}",
    "worker_roster": "/read-models/worker-roster",
    "payment": "/read-models/analysis/payment?project_ids={project_id}",
    "cost_report": "/read-models/cost-report?project_ids={project_id}",
    "off_process_cost": "/read-models/off-process-costs?project_ids={project_id}",
}
CLOUD_RUNTIME_SNAPSHOT_PATH = "/runtime/snapshots"
CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH = "/runtime/snapshots/manifest"

# The SQLite snapshot shared by both bound historical profiles and the
# disposable PostgreSQL restore contain this real project-budget version/tab.
# It is code-owned so scenario input cannot redirect parity to the unrelated
# runtime project (B001).
PROJECT_BUDGET_PARITY_PROJECT_ID = "S0014"

PROJECT_AREA_PARITY_FIELDS = (
    "project_type",
    "project_cost_owner",
    "project_latest_progress",
    "area_type",
    "house_type",
    "floor_count",
    "construction_type",
    "zone",
    "occupancy_group",
    "plot_area",
    "main_living_area",
    "main_floor_1_area",
    "main_floor_2_area",
    "main_floor_3_area",
    "main_garage_area",
    "main_porch_area",
    "main_balcony_deck_area",
    "main_exterior_wall_area",
    "main_roof_area",
    "adu_living_area",
    "adu_garage_area",
    "adu_porch_area",
    "adu_balcony_deck_area",
    "adu_exterior_wall_area",
    "adu_roof_area",
    "show_in_cost_summary",
    "main_building_area",
    "adu_building_area",
    "building_area",
    "living_area",
    "garage_area",
    "porch_balcony_deck_area",
    "exterior_wall_area",
    "roof_area",
)

# Each rule is tied to a concrete runtime receipt.  The cloud adapter resolves
# these selectors only from actual HTTP/PG results and hashes the selected value.
CLOUD_RULE_EVIDENCE = {
    "import.source_speed_lark": ("postgres", "source", "speed_lark"),
    "import.source_payment_lark": ("postgres", "source", "payment_lark"),
    "import.source_ramp": ("postgres", "source", "ramp"),
    "import.contract_ledger": ("view", "contract_ledger"),
    "import.cost_code_dict": ("view", "cost_code_dict"),
    "import.off_process_cost": ("view", "off_process_cost"),
    "import.project_area": ("view", "project_info"),
    "import.project_budget": ("view", "project_budget"),
    "import.project_master": ("view", "project_info"),
    "import.vendor_master": ("view", "supplier"),
    "import.worker_roster": ("view", "worker_roster"),
    "recognition.project": ("postgres", "leaf_rows"),
    "recognition.cost_code": ("postgres", "leaf_rows"),
    "recognition.vendor": ("view", "supplier"),
    "split.rebuild": ("postgres", "leaf_rows"),
    "contract.attribution": ("operation", "contract_attribution"),
    "finance.six_metrics": ("view", "cost_summary"),
    "finance.off_process": ("operation", "offprocess_payments"),
    "finance.summary_views": ("view", "cost_report"),
    "lifecycle.delete_restore": ("operation_pair", "delete", "restore"),
    "mutation.revision_idempotency": ("postgres", "mutations"),
    "ai.result_writeback": ("postgres", "ai_writeback"),
}

CLOUD_FIXTURE_EVIDENCE = {
    "import.contract_ledger.v1": ("view_details", "contract_ledger"),
    "import.cost_code_dict.v1": ("view_details", "cost_code_dict"),
    "import.off_process_cost.v1": ("view_details", "off_process_cost"),
    "import.project_area.v1": ("view_details", "project_info"),
    "import.project_budget.v1": ("view_details", "project_budget"),
    "import.project_master.v1": ("view_details", "project_info"),
    "import.vendor_master.v1": ("view_details", "supplier"),
    "import.worker_roster.v1": ("view_details", "worker_roster"),
    "recognition.vendor.v1": ("view_details", "supplier"),
    "contract.attribution.v1": ("operation", "contract_attribution"),
    "finance.complex_contract_off_process.v1": ("operation", "offprocess_payments"),
    "finance.off_process_parent_child.v1": ("view_details", "off_process_cost"),
}

_FORBIDDEN_CONTROL_KEYS = frozenset(
    {
        "actions",
        "candidate",
        "coverage",
        "evidence",
        "expected",
        "execution_plan",
        "legacy_execution_plan",
        "cloud_execution_plan",
        "outputs",
        "reference",
        "selectors",
        "targets",
        "view_paths",
    }
)


class ProducerInputError(ValueError):
    """Fail-closed producer input error."""

    def __init__(
        self,
        code: str,
        *,
        diagnostic: Mapping[str, Any] | None = None,
        first_failure_code_location: str = "",
    ) -> None:
        self.code = str(code)
        self.diagnostic = dict(diagnostic or {})
        self.first_failure_code_location = str(first_failure_code_location)
        super().__init__(self.code)


def is_effective_in_dynamic_cost(value: Any) -> bool:
    """Normalize the existing bilingual include-in-dynamic false values."""
    normalized = "" if value is None else str(value).strip().lower()
    return normalized not in {"0", "false", "no", "否"}


def canonical_hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def oracle_profile_contract_hash() -> str:
    """Hash the exact code-owned composite oracle profile contract."""
    return canonical_hash(composite_oracle_contract())


def tracked_execution_contract() -> dict[str, Any]:
    """Return the immutable 22-rule/10-operation/14-view exact-H contract."""
    if set(CLOUD_VIEW_PATHS) != set(REQUIRED_VIEW_KEYS):
        raise ProducerInputError("tracked_view_contract_incomplete")
    if set(CLOUD_RULE_EVIDENCE) != set(REQUIRED_RULE_IDS):
        raise ProducerInputError("tracked_rule_contract_incomplete")
    return {
        "operations": list(REQUIRED_OPERATION_SEQUENCE),
        "operation_method": CLOUD_OPERATION_METHOD,
        "operation_path": CLOUD_OPERATION_PATH,
        "operation_adapters": deepcopy(CLOUD_OPERATION_ADAPTERS),
        "views": dict(CLOUD_VIEW_PATHS),
        "runtime_snapshot_path": CLOUD_RUNTIME_SNAPSHOT_PATH,
        "runtime_snapshot_manifest_path": CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH,
        "rule_evidence": {key: list(value) for key, value in CLOUD_RULE_EVIDENCE.items()},
        "fixture_evidence": {key: list(value) for key, value in CLOUD_FIXTURE_EVIDENCE.items()},
    }


def build_cloud_operation_requests(
    abstract_operation: str,
    operation_input: Mapping[str, Any],
    *,
    runtime_scope: Mapping[str, Any],
    run_id: str,
    trusted_contract_row_id: str = "",
    trusted_base_revisions: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Translate one abstract replay step into fixed registered typed mutations."""
    if abstract_operation not in CLOUD_OPERATION_ADAPTERS:
        raise ProducerInputError("abstract_operation_unknown")
    reject_caller_control(operation_input)
    reject_caller_control(runtime_scope)
    project_id = str(runtime_scope.get("project_id") or "").strip()
    if not project_id:
        raise ProducerInputError("runtime_scope_project_id_missing")
    actor_session_id = str(runtime_scope.get("actor_session_id") or f"{run_id}:session")
    source = dict(operation_input.get("payload") or {})
    semantic = deepcopy(source)
    base_revisions = dict(trusted_base_revisions or {})
    typed = CLOUD_OPERATION_ADAPTERS[abstract_operation]
    lifecycle_id = f"{run_id}-lifecycle"
    unique_id = f"{run_id}-{abstract_operation.replace('_', '-')}"
    setup_requests: list[dict[str, Any]] = []

    if typed["entity_type"] == "ai_cost_analysis":
        entity_id = (
            lifecycle_id
            if abstract_operation in {"create", "edit", "delete", "restore"}
            else unique_id
        )
        payload = {
            "id": entity_id,
            "project_id": project_id,
            "status": abstract_operation,
            "reported_total": semantic.get("amount", 0),
            "rows_json": [semantic],
            "warnings_json": [],
            "semantic_parity": semantic,
        }
        base_revision = {"create": 0, "edit": 1, "delete": 2, "restore": 3}.get(
            abstract_operation, 0
        )
    elif typed["entity_type"] == "source_version_record":
        entity_id = f"speed_lark:{unique_id}"
        payload = {
            "source_key": "speed_lark",
            "version_id": unique_id,
            "row_count": 1,
            "semantic_parity": semantic,
        }
        base_revision = 0
    elif typed["entity_type"] == "cost_code_dict":
        entity_id = f"SEM-{canonical_hash(unique_id)[:12].upper()}"
        payload = {
            "code": entity_id,
            "description": abstract_operation,
            "source": "semantic_parity",
            "semantic_parity": semantic,
        }
        base_revision = 0
    elif typed["entity_type"] == "contract_row_override":
        entity_id = str(trusted_contract_row_id or "").strip()
        if not entity_id:
            raise ProducerInputError("contract_authoritative_row_missing")
        contract_ids = list(
            dict.fromkeys(
                str(item or "").strip()
                for item in semantic.get("contract_attribution") or []
                if str(item or "").strip()
            )
        )
        for index, contract_id in enumerate(contract_ids):
            contract_revision = int(
                base_revisions.get(f"contract_ledger:{contract_id}", 0)
            )
            if contract_revision > 0:
                continue
            setup_id = f"{run_id}:{abstract_operation}:contract:{index}:setup"
            setup_requests.append(
                {
                    "phase": "setup",
                    "abstract_operation": abstract_operation,
                    "operation_id": setup_id,
                    "body": {
                        "operation": "upsert",
                        "entity_type": "contract_ledger",
                        "entity_id": contract_id,
                        "base_revision": contract_revision,
                        "payload": {
                            "id": contract_id,
                            "project_id": project_id,
                            "contract_name": contract_id,
                        },
                        "client_mutation_id": setup_id,
                        "idempotency_key": setup_id,
                        "actor_session_id": actor_session_id,
                    },
                }
            )
        payload = {
            "row_id": entity_id,
            "project_id": project_id,
            "contract_ids": contract_ids,
            "source_window": "semantic_parity",
        }
        base_revision = int(base_revisions.get(f"contract_row_override:{entity_id}", 0))
    elif typed["entity_type"] == "off_process_payment":
        from costflow.services.off_process_cost import payment_id_for

        parent_id = f"{run_id}-off-process-parent"
        setup_id = f"{run_id}:{abstract_operation}:setup"
        setup_requests.append(
            {
                "phase": "setup",
                "abstract_operation": abstract_operation,
                "operation_id": setup_id,
                "body": {
                    "operation": "upsert",
                    "entity_type": "off_process_cost",
                    "entity_id": parent_id,
                    "base_revision": 0,
                    "payload": {
                        "row_id": parent_id,
                        "project_id": project_id,
                        "amount": semantic.get("incurred_cost", semantic.get("amount", 0)),
                        "include_in_dynamic": "yes",
                        "source_window": "semantic_parity",
                    },
                    "client_mutation_id": setup_id,
                    "idempotency_key": setup_id,
                    "actor_session_id": actor_session_id,
                },
            }
        )
        payment_idempotency_key = f"{run_id}:{abstract_operation}:payment"
        entity_id = payment_id_for(parent_id, payment_idempotency_key)
        payload = {
            "off_process_cost_id": parent_id,
            "amount": semantic.get("paid_amount", semantic.get("amount", 0)),
            "idempotency_key": payment_idempotency_key,
            "semantic_parity": semantic,
        }
        base_revision = 0
    else:  # pragma: no cover - tracked adapter corruption
        raise ProducerInputError("tracked_operation_adapter_invalid")

    primary_id = f"{run_id}:{abstract_operation}:primary"
    primary = {
        "phase": "primary",
        "abstract_operation": abstract_operation,
        "operation_id": primary_id,
        "body": {
            "operation": typed["operation"],
            "entity_type": typed["entity_type"],
            "entity_id": entity_id,
            "base_revision": base_revision,
            "payload": payload,
            "client_mutation_id": primary_id,
            "idempotency_key": primary_id,
            "actor_session_id": actor_session_id,
        },
    }
    return [*setup_requests, primary]


def reject_caller_control(value: Any, *, path: str = "$") -> None:
    """Reject any scenario attempt to choose the execution or expected output."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key) in _FORBIDDEN_CONTROL_KEYS:
                raise ProducerInputError(f"caller_execution_control_forbidden:{path}.{key}")
            reject_caller_control(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            reject_caller_control(child, path=f"{path}[{index}]")


def validate_operation_inputs(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, Mapping) or set(value) != set(REQUIRED_OPERATION_SEQUENCE):
        raise ProducerInputError("operation_inputs_incomplete")
    reject_caller_control(value)
    result: dict[str, dict[str, Any]] = {}
    for operation, payload in value.items():
        if not isinstance(payload, Mapping):
            raise ProducerInputError("operation_input_invalid")
        body = dict(payload)
        if str(body.get("operation") or "") != operation:
            raise ProducerInputError("operation_input_identity_mismatch")
        result[str(operation)] = body
    return result


def resolve_view_paths(runtime_scope: Any) -> dict[str, str]:
    if not isinstance(runtime_scope, Mapping):
        raise ProducerInputError("runtime_scope_missing")
    reject_caller_control(runtime_scope)
    project_id = str(runtime_scope.get("project_id") or "").strip()
    if not project_id:
        raise ProducerInputError("runtime_scope_project_id_missing")
    return {key: path.format(project_id=project_id) for key, path in CLOUD_VIEW_PATHS.items()}


def resolve_runtime_snapshot_paths(runtime_scope: Any, *, manifest: bool = False) -> dict[str, str]:
    """Bind all 14 UI views to the same shipping runtime-snapshot HTTP seam."""
    if not isinstance(runtime_scope, Mapping):
        raise ProducerInputError("runtime_scope_missing")
    reject_caller_control(runtime_scope)
    project_id = str(runtime_scope.get("project_id") or "").strip()
    if not project_id:
        raise ProducerInputError("runtime_scope_project_id_missing")
    endpoint = (
        CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH
        if manifest
        else CLOUD_RUNTIME_SNAPSHOT_PATH
    )
    paths: dict[str, str] = {}
    for view_key in CLOUD_VIEW_PATHS:
        scope_key = (
            PROJECT_BUDGET_PARITY_PROJECT_ID
            if view_key == "project_budget"
            else project_id
        )
        paths[view_key] = f"{endpoint}?{urllib.parse.urlencode(
            {'view_key': view_key, 'scope_key': scope_key}
        )}"
    return paths


def project_budget_parity_view_path() -> str:
    """Return the tracked actual-budget endpoint used by both parity sides."""
    return CLOUD_VIEW_PATHS["project_budget"].format(project_id=PROJECT_BUDGET_PARITY_PROJECT_ID)


def normalize_project_budget_view(
    *,
    project_id: str,
    versions: list[Mapping[str, Any]],
    tabs: list[Mapping[str, Any]],
) -> dict[str, Any]:
    """Normalize real budget versions/tabs into the semantic fixture contract.

    SQLite stores the JSON columns as text while the PostgreSQL read model
    returns parsed JSON.  This adapter is the only permitted difference: both
    sides must otherwise provide the same non-empty tracked project, version
    identities, snapshot content, tab evidence and revisions.
    """
    clean_project_id = str(project_id or "").strip()
    if clean_project_id != PROJECT_BUDGET_PARITY_PROJECT_ID:
        raise ProducerInputError("project_budget_parity_project_mismatch")
    if not versions:
        raise ProducerInputError("project_budget_parity_versions_empty")
    if len(tabs) != 1:
        raise ProducerInputError("project_budget_parity_tab_invalid")

    tab = dict(tabs[0])
    if str(tab.get("project_id") or clean_project_id).strip() != clean_project_id:
        raise ProducerInputError("project_budget_parity_tab_project_mismatch")
    tab_alias = str(tab.get("tab_alias") or "").strip()
    if not tab_alias:
        raise ProducerInputError("project_budget_parity_tab_alias_missing")
    tab_revision = _nonnegative_int(
        tab.get("revision"), error_code="project_budget_parity_tab_revision_invalid"
    )
    tab_order = _nonnegative_int(
        tab.get("tab_order"), error_code="project_budget_parity_tab_order_invalid"
    )

    seen_versions: set[str] = set()
    current_count = 0
    details: list[dict[str, Any]] = []
    for raw_version in sorted(
        (dict(value) for value in versions),
        key=lambda value: str(value.get("version_id") or ""),
    ):
        version_project_id = str(raw_version.get("project_id") or clean_project_id).strip()
        if version_project_id != clean_project_id:
            raise ProducerInputError("project_budget_parity_version_project_mismatch")
        version_id = str(raw_version.get("version_id") or "").strip()
        if not version_id or version_id in seen_versions:
            raise ProducerInputError("project_budget_parity_version_identity_invalid")
        seen_versions.add(version_id)
        is_current = bool(raw_version.get("is_current"))
        current_count += int(is_current)
        revision = _nonnegative_int(
            raw_version.get("revision"),
            error_code="project_budget_parity_version_revision_invalid",
        )
        snapshot = {
            "version_id": version_id,
            "imported_at": str(raw_version.get("imported_at") or ""),
            "imported_by": str(raw_version.get("imported_by") or ""),
            "source_file_name": str(raw_version.get("source_file_name") or ""),
            "source_sheet_name": str(raw_version.get("source_sheet_name") or ""),
            "header_row_number": _nonnegative_int(
                raw_version.get("header_row_number"),
                error_code="project_budget_parity_header_row_invalid",
            ),
            "summary_row_index": _nonnegative_int(
                raw_version.get("summary_row_index"),
                error_code="project_budget_parity_summary_row_invalid",
            ),
            "summary_row_manual": bool(raw_version.get("summary_row_manual")),
            "original_columns": _project_budget_json(
                raw_version.get("original_columns_json"),
                expected_type=list,
                error_code="project_budget_parity_original_columns_invalid",
            ),
            "snapshot": _project_budget_json(
                raw_version.get("snapshot_json"),
                expected_type=(list, dict),
                error_code="project_budget_parity_snapshot_invalid",
            ),
            "column_label_map": _project_budget_json(
                raw_version.get("column_label_map_json"),
                expected_type=dict,
                error_code="project_budget_parity_label_map_invalid",
            ),
            "recognized": _project_budget_json(
                raw_version.get("recognized_json"),
                expected_type=dict,
                error_code="project_budget_parity_recognized_invalid",
            ),
            "is_current": is_current,
            "tab_alias": tab_alias,
            "tab_order": tab_order,
            "tab_revision": tab_revision,
        }
        details.append(
            semantic_record_from_input(
                {
                    "record_identity": f"project_budget:{clean_project_id}:{version_id}",
                    "project": clean_project_id,
                    "amount": raw_version.get("budget_amount"),
                    "split_result": [snapshot],
                },
                revision=revision,
            )
        )
    if current_count != 1:
        raise ProducerInputError("project_budget_parity_current_version_invalid")

    summary = {
        "record_count": len(details),
        "budget_amount": _decimal_text(sum(Decimal(str(row["amount"])) for row in details)),
    }
    footer = {"budget_amount": summary["budget_amount"]}
    revision = f"{max(int(row['revision']) for row in details)}:{tab_revision}"
    content_hash = canonical_hash(
        {"details": details, "footer": footer, "summary": summary}
    )
    return {
        "details": details,
        "footer": footer,
        "summary": summary,
        "revision": revision,
        "content_hash": content_hash,
    }


def verify_oracle_root(root: Path, *, profile_id: str) -> dict[str, str]:
    """Require one exact historical oracle profile in a clean detached worktree."""
    profile = REQUIRED_ORACLE_PROFILES.get(profile_id)
    if not isinstance(profile, Mapping) or profile.get("source_kind") != "EXACT_GIT_SOURCE":
        raise ProducerInputError("oracle_profile_invalid")
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.strip()
        tree = subprocess.run(
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--short"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        symbolic = subprocess.run(
            ["git", "symbolic-ref", "-q", "HEAD"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
        tag = str(profile.get("tag") or "").strip()
        tag_commit = (
            subprocess.run(
                ["git", "rev-parse", f"{tag}^{{commit}}"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if tag
            else ""
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ProducerInputError("oracle_root_unreadable") from exc
    if (
        commit != profile.get("commit")
        or tree != profile.get("tree")
        or status
        or symbolic.returncode != 1
        or (tag and tag_commit != commit)
    ):
        raise ProducerInputError("oracle_root_identity_mismatch")
    identity = {
        "profile_id": profile_id,
        "version": str(profile["version"]),
        "commit": commit,
        "tree": tree,
    }
    if tag:
        identity["tag"] = tag
    return identity


def verify_legacy_root(root: Path) -> dict[str, str]:
    """Compatibility wrapper for the exact recognition-only 2.1.27 root."""
    identity = verify_oracle_root(root, profile_id="recognition_2_1_27")
    return {"commit": identity["commit"], "tree": identity["tree"]}


def semantic_record_from_input(
    value: Mapping[str, Any], *, revision: int, deleted: bool | None = None
) -> dict[str, Any]:
    """Normalize raw operation/source values without accepting expected output."""
    source = dict(value.get("payload") or value.get("canonical_fields") or value)
    identity = str(
        source.get("record_identity")
        or source.get("record_key")
        or source.get("entity_id")
        or value.get("entity_id")
        or value.get("record_key")
        or ""
    ).strip()
    if not identity:
        raise ProducerInputError("semantic_input_identity_missing")
    project = source.get("project") or source.get("project_id") or ""
    cost_code = source.get("cost_code") or source.get("recognized_cost_code") or ""
    amount = _decimal_text(
        source.get("amount", 0),
        item=identity,
        field="amount",
    )
    split_result = source.get("split_result")
    if split_result is None:
        split_result = source.get("leaf_rows") or []
    record = {
        "record_identity": identity,
        "project": project,
        "cost_code": cost_code,
        "amount": amount,
        "contract_attribution": source.get("contract_attribution")
        or source.get("contract_ids")
        or [],
        "split_result": deepcopy(split_result),
        "incurred_cost": _decimal_text(
            source.get("incurred_cost", 0),
            item=identity,
            field="incurred_cost",
        ),
        "paid_amount": _decimal_text(
            source.get("paid_amount", 0),
            item=identity,
            field="paid_amount",
        ),
        "pending_cost": _decimal_text(
            source.get("pending_cost", 0),
            item=identity,
            field="pending_cost",
        ),
        "dynamic_cost": _decimal_text(
            source.get("dynamic_cost", 0),
            item=identity,
            field="dynamic_cost",
        ),
        "remaining_unpaid": _decimal_text(
            source.get("remaining_unpaid", 0),
            item=identity,
            field="remaining_unpaid",
        ),
        "budget_overrun": _decimal_text(
            source.get("budget_overrun", 0),
            item=identity,
            field="budget_overrun",
        ),
        "deleted": bool(source.get("deleted", False) if deleted is None else deleted),
        "revision": int(revision),
    }
    if set(record) != set(SEMANTIC_COMPARISON_FIELDS):
        raise ProducerInputError("semantic_record_contract_corrupt")
    return record


def normalize_fixture_semantic_records(
    fixture_id: str,
    rows: list[Mapping[str, Any]],
    *,
    allow_empty: bool = False,
) -> list[dict[str, Any]]:
    """Bind actual DAO/API rows to the fixed semantic comparison contract.

    Callers must first adapt their side-specific row shape to the canonical
    semantic input keys.  This function intentionally does not infer identities
    or expected values: missing/duplicate identities and incomplete revisions
    fail closed before the terminal comparator runs.
    """
    if not rows and not allow_empty:
        raise ProducerInputError(f"semantic_fixture_rows_empty:{fixture_id}")
    normalized: list[dict[str, Any]] = []
    identities: set[str] = set()
    for raw in rows:
        row = dict(raw)
        revision = row.pop("revision", None)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ProducerInputError(f"semantic_fixture_revision_invalid:{fixture_id}")
        deleted = row.pop("deleted", None)
        record = semantic_record_from_input(row, revision=revision, deleted=deleted)
        identity = record["record_identity"]
        if identity in identities:
            raise ProducerInputError(f"semantic_fixture_identity_duplicate:{fixture_id}")
        identities.add(identity)
        normalized.append(record)
    return sorted(normalized, key=lambda item: item["record_identity"])


def apply_reference_operations(
    operation_inputs: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Fixed immutable ten-operation oracle; no I/O and no caller selectors."""
    inputs = validate_operation_inputs(operation_inputs)
    state: dict[str, dict[str, Any]] = {}
    revision_by_identity: dict[str, int] = {}
    outputs: dict[str, list[dict[str, Any]]] = {}
    for operation in REQUIRED_OPERATION_SEQUENCE:
        raw = inputs[operation]
        payload = dict(raw.get("payload") or {})
        identity = str(
            raw.get("entity_id") or payload.get("record_key") or payload.get("entity_id") or ""
        ).strip()
        if not identity:
            raise ProducerInputError(f"operation_entity_identity_missing:{operation}")
        revision_identity = (
            "ai_cost_analysis:lifecycle"
            if operation in {"create", "edit", "delete", "restore"}
            else f"{CLOUD_OPERATION_ADAPTERS[operation]['entity_type']}:{operation}"
        )
        current = deepcopy(state.get(revision_identity, payload))
        if operation in {"create", "reimport"}:
            current = deepcopy(payload)
        elif operation in {"edit", "dict_revision", "contract_attribution", "offprocess_payments"}:
            current.update(payload)
        elif operation == "delete":
            current["deleted"] = True
        elif operation == "restore":
            current["deleted"] = False
        elif operation == "concurrent_edit":
            expected = int(raw.get("expected_revision") or 0)
            actual = revision_by_identity.get(revision_identity, 0)
            if expected != actual:
                current = deepcopy(state.get(revision_identity, current))
            else:
                current.update(payload)
        elif operation == "job_retry":
            current = deepcopy(state.get(revision_identity, current))
        revision = revision_by_identity.get(revision_identity, 0) + 1
        revision_by_identity[revision_identity] = revision
        current["entity_id"] = identity
        state[revision_identity] = deepcopy(current)
        outputs[operation] = [
            semantic_record_from_input(current, revision=revision, deleted=current.get("deleted"))
        ]
    return outputs


def build_reference_views(
    records: list[dict[str, Any]], *, revision: int
) -> dict[str, dict[str, Any]]:
    """Project the same canonical semantic rows into the fixed fourteen view contracts."""
    if not records:
        raise ProducerInputError("reference_view_records_empty")
    details = [deepcopy(record) for record in records]
    summary = {
        "record_count": len(details),
        "amount": _decimal_text(sum(Decimal(str(row["amount"])) for row in details)),
        "incurred_cost": _decimal_text(sum(Decimal(str(row["incurred_cost"])) for row in details)),
        "paid_amount": _decimal_text(sum(Decimal(str(row["paid_amount"])) for row in details)),
        "pending_cost": _decimal_text(sum(Decimal(str(row["pending_cost"])) for row in details)),
        "dynamic_cost": _decimal_text(sum(Decimal(str(row["dynamic_cost"])) for row in details)),
        "remaining_unpaid": _decimal_text(
            sum(Decimal(str(row["remaining_unpaid"])) for row in details)
        ),
        "budget_overrun": _decimal_text(
            sum(Decimal(str(row["budget_overrun"])) for row in details)
        ),
    }
    footer = {
        field: value for field, value in summary.items() if field != "record_count"
    }
    content_hash = canonical_hash(
        {"details": details, "footer": footer, "summary": summary}
    )
    return {
        view: {
            # The fixed reference is immutable evidence shared by all view
            # contracts.  Copying the complete production payload fourteen
            # times exhausts memory before the terminal can compare a row.
            "details": details,
            "footer": footer,
            "summary": summary,
            "revision": str(revision),
            "content_hash": content_hash,
        }
        for view in REQUIRED_VIEW_KEYS
    }


def _decimal_text(
    value: Any,
    *,
    item: str = "",
    field: str = "numeric_value",
) -> str:
    try:
        return format(Decimal(str(value or 0)), "f")
    except (ArithmeticError, ValueError) as exc:
        raise ProducerInputError(
            "semantic_numeric_input_invalid",
            diagnostic={
                "item": item,
                "field": field,
                "expected": "finite canonical decimal string",
                "actual": value,
                "actual_type": type(value).__name__,
                "provenance": f"semantic_record_from_input.{field}",
                "blocked_by": [],
            },
            first_failure_code_location=(
                "business_api/semantic_parity_producers.py:_decimal_text"
            ),
        ) from exc


def _nonnegative_int(value: Any, *, error_code: str) -> int:
    if isinstance(value, bool):
        raise ProducerInputError(error_code)
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ProducerInputError(error_code) from exc
    if normalized < 0:
        raise ProducerInputError(error_code)
    return normalized


def _project_budget_json(
    value: Any,
    *,
    expected_type: type[Any] | tuple[type[Any], ...],
    error_code: str,
) -> list[Any] | dict[str, Any]:
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ProducerInputError(error_code) from exc
    if not isinstance(parsed, expected_type):
        raise ProducerInputError(error_code)
    return deepcopy(parsed)
