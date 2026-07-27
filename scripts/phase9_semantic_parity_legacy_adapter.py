#!/usr/bin/env python3
"""Produce composite semantic reference evidence from exact historical oracles.

Recognition is frozen from 2.1.27 and injected into the 2.2.0 P1 calculation
pipeline.  The bound SQLite database is copied before either worker runs.
User-approved 2.2.2 semantics use code-owned independent invariants/shared pure
modules and are labelled as such; they are never presented as historical
equivalence.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.ramp_legacy_migration import (  # noqa: E402
    RampLegacyMigrationError,
    plan_initial_ramp_v2_migration,
)
from business_api.semantic_parity import (  # noqa: E402
    PAYMENT_D221_023_APPROVAL_ID,
    PAYMENT_D221_023_APPROVED_TOTAL,
    PAYMENT_D221_023_REJECTED_LEGACY_TOTAL,
    REQUIRED_ORACLE_PROFILES,
    REQUIRED_RULE_IDS,
    REQUIRED_RULE_ORACLE_PROFILES,
    approved_money_aggregate,
    complex_financial_golden_fixture,
    golden_split_fixture,
    oracle_rule_audit_metadata,
)
from business_api.semantic_parity_producers import (  # noqa: E402
    CLOUD_FIXTURE_EVIDENCE,
    CLOUD_RULE_EVIDENCE,
    PROJECT_AREA_PARITY_FIELDS,
    PROJECT_BUDGET_PARITY_PROJECT_ID,
    ProducerInputError,
    apply_reference_operations,
    canonical_hash,
    is_effective_in_dynamic_cost,
    normalize_fixture_semantic_records,
    normalize_project_budget_view,
    oracle_profile_contract_hash,
    reject_caller_control,
    semantic_record_from_input,
    tracked_execution_contract,
    verify_oracle_root,
)
from costflow.constants import (  # noqa: E402
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS,
)
from costflow.integrations.source_ingestion import (  # noqa: E402
    FLOW_TRANSACTION_COLUMNS,
)
from scripts.phase9_terminal_credentials import safe_subprocess_evidence  # noqa: E402

SCHEMA_VERSION = "costflow.semantic_parity_legacy_actual.v2"
SOURCE_COUNTS = dict(FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS)
SOURCE_TOTAL = sum(SOURCE_COUNTS.values())
RAMP_FORM_COUNTS = {"other_ramp": 3_100, "construction_ramp": 520}
RAMP_LEGACY_MIGRATION_COUNTS = {
    "legacy": 3_076,
    "migrated": 3_075,
    "new": 25,
    "retired": 1,
}
_RAMP_SOURCE_KEY = "ramp"
_RAMP_IDENTITY_VERSION = "ramp.identity.v2"
_RAMP_RECORD_KEY_PATTERN = re.compile(
    r"^ramp:txn:([0-9a-f]{64}):line:([0-9a-f]{64}):occ:([1-9][0-9]*)$"
)
_RAMP_ORACLE_FLOW_FIELDS = tuple(
    field
    for field in FLOW_TRANSACTION_COLUMNS
    if field
    not in {
        "record_key",
        "source_key",
        "source_artifact_path",
        "source_sheet",
        "source_row",
        "source_record_id",
        "imported_at",
        "updated_at",
        "raw_json",
    }
)
_LEGACY_RECORD_ID_TABLES = (
    "cell_state",
    "split_rows",
    "downloads_index",
    "adjustment_log",
    "ocr_text_cache",
    "ai_cost_analysis",
    "reconciliation_results",
)
_SQLITE_COMPONENT_SUFFIXES = {"database": "", "wal": "-wal", "shm": "-shm"}
COMPOSITE_WIDGET_VIEW_KEYS = (
    "project_budget",
    "payment",
    "metrics",
    "cost_report",
)
_WIDGET_BINDING_SCHEMA_VERSION = "costflow.composite_widget_oracle_binding.v2"
_WIDGET_WORKER_SCHEMA_VERSION = "costflow.composite_widget_oracle_worker.v1"
_COST_CODE_DISPLAY_BINDING_SCHEMA_VERSION = (
    "costflow.cost_code_display_oracle_binding.v2"
)
_COST_CODE_DISPLAY_WORKER_SCHEMA_VERSION = (
    "costflow.cost_code_display_oracle_worker.v1"
)
_INPUT_DESCRIPTOR_SCHEMA_VERSION = "costflow.canonical_oracle_input.v1"
_CURRENT_CLOUD_APPROVAL_REFERENCE = (
    "user_plan:costflow_2_2_2_final_cloud_phase_0_9:2026-07-19"
)


class OracleWorkerExecutionError(ProducerInputError):
    """Carry one bounded recognition/calculation child-process outcome."""

    def __init__(
        self,
        code: str,
        *,
        failing_step: str,
        returncode: int | None,
        stdout: str | bytes | None,
        stderr: str | bytes | None,
    ) -> None:
        super().__init__(code)
        evidence = safe_subprocess_evidence(
            f"legacy_{failing_step}_oracle_worker",
            stage=f"{failing_step}_oracle_worker",
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
        )
        self.child_outcome = {
            "failing_step": failing_step,
            "returncode": evidence["returncode"],
            "stdout": evidence["stdout"],
            "stderr": evidence["stderr"],
        }
_COST_REPORT_CURRENT_CLOUD_ACTIONS = {
    "capture_action": {
        "kind": "server_job",
        "method": "POST",
        "path": "/jobs",
        "job_type": "capture_cost_report_snapshot",
        "scope_type": "project",
    },
    "history_action": {
        "kind": "cloud_snapshot_history",
        "method": "GET",
        "path": "/runtime/snapshots",
    },
    "export_authority": "cloud_snapshot_payload",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_lower_hex64(value: Any) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _canonical_input_descriptors(
    input_payloads: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    descriptors: dict[str, dict[str, Any]] = {}
    for raw_key, value in sorted(input_payloads.items()):
        key = str(raw_key).strip()
        if not key:
            raise ProducerInputError("calculation_oracle_input_key_invalid")
        try:
            payload = json.loads(
                json.dumps(
                    value,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProducerInputError(
                f"calculation_oracle_input_not_canonical:{key}"
            ) from exc
        descriptors[key] = {
            "schema_version": _INPUT_DESCRIPTOR_SCHEMA_VERSION,
            "payload": payload,
            "sha256": canonical_hash(payload),
        }
    return descriptors


def _validate_input_descriptors(
    *,
    label: str,
    input_hashes: Any,
    input_descriptors: Any,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    if not isinstance(input_hashes, Mapping) or not input_hashes:
        raise ProducerInputError(f"{label}_input_hashes_missing")
    if not isinstance(input_descriptors, Mapping) or set(input_descriptors) != set(
        input_hashes
    ):
        raise ProducerInputError(f"{label}_input_descriptors_incomplete")
    normalized_hashes: dict[str, str] = {}
    normalized_descriptors: dict[str, dict[str, Any]] = {}
    for raw_key, raw_hash in input_hashes.items():
        key = str(raw_key).strip()
        value_hash = str(raw_hash or "")
        raw_descriptor = input_descriptors.get(raw_key)
        if (
            not key
            or raw_key != key
            or not _is_lower_hex64(value_hash)
            or not isinstance(raw_descriptor, Mapping)
            or set(raw_descriptor) != {"schema_version", "payload", "sha256"}
            or raw_descriptor.get("schema_version")
            != _INPUT_DESCRIPTOR_SCHEMA_VERSION
            or not _is_lower_hex64(raw_descriptor.get("sha256"))
        ):
            raise ProducerInputError(f"{label}_input_descriptor_invalid")
        payload_hash = canonical_hash(raw_descriptor.get("payload"))
        if payload_hash != value_hash or raw_descriptor.get("sha256") != value_hash:
            raise ProducerInputError(f"{label}_input_descriptor_hash_mismatch")
        normalized_hashes[key] = value_hash
        normalized_descriptors[key] = dict(raw_descriptor)
    return normalized_hashes, normalized_descriptors


def _validate_module_receipts(
    *,
    label: str,
    raw_receipts: Any,
) -> list[dict[str, Any]]:
    if not isinstance(raw_receipts, list) or not raw_receipts:
        raise ProducerInputError(f"{label}_module_receipts_missing")
    normalized_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    for raw_module in raw_receipts:
        if not isinstance(raw_module, Mapping):
            raise ProducerInputError(f"{label}_module_receipt_invalid")
        module = dict(raw_module)
        module_name = str(module.get("module") or "")
        relative_path = str(module.get("relative_path") or "")
        symbols = module.get("symbols")
        identity = (module_name, relative_path)
        if (
            set(module) != {"module", "relative_path", "sha256", "symbols"}
            or not module_name.startswith("costflow.")
            or relative_path != f"{module_name.replace('.', '/')}.py"
            or not _is_lower_hex64(module.get("sha256"))
            or not isinstance(symbols, list)
            or not symbols
            or any(
                not isinstance(symbol, str) or not symbol.strip()
                for symbol in symbols
            )
            or len(set(symbols)) != len(symbols)
        ):
            raise ProducerInputError(f"{label}_module_receipt_invalid")
        previous = normalized_by_identity.get(identity)
        if previous is None:
            normalized_by_identity[identity] = module
        elif previous["sha256"] != module["sha256"]:
            raise ProducerInputError(f"{label}_module_receipt_invalid")
        else:
            previous["symbols"] = sorted(
                {*previous["symbols"], *module["symbols"]}
            )
    return [
        normalized_by_identity[identity]
        for identity in sorted(normalized_by_identity)
    ]


def _section_binding(
    *,
    oracle_profile: str,
    payload: Any,
) -> dict[str, Any]:
    profile = REQUIRED_ORACLE_PROFILES.get(oracle_profile)
    if not isinstance(profile, Mapping):
        raise ProducerInputError("oracle_section_profile_invalid")
    return {
        "oracle_profile": oracle_profile,
        "approval_reference": (
            _CURRENT_CLOUD_APPROVAL_REFERENCE
            if oracle_profile == "current_cloud_architecture"
            else profile.get("approval_reference")
        ),
        "binding_hash": canonical_hash(payload),
    }


def _widget_payload_sections(
    view_key: str,
    payload: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized = dict(payload)
    if view_key != "cost_report":
        return normalized, {}
    action_fields = set(_COST_REPORT_CURRENT_CLOUD_ACTIONS)
    if not action_fields.issubset(normalized):
        raise ProducerInputError("calculation_cost_report_actions_missing")
    return (
        {key: value for key, value in normalized.items() if key not in action_fields},
        {key: normalized[key] for key in sorted(action_fields)},
    )


def _bound_module_receipt(
    module: Any,
    *,
    oracle_root: Path,
    symbols: tuple[str, ...],
) -> dict[str, Any]:
    """Bind an executed historical callable to bytes inside the exact root."""

    root = oracle_root.resolve()
    path = Path(str(getattr(module, "__file__", "") or "")).resolve()
    if not path.is_file() or not path.is_relative_to(root):
        raise ProducerInputError("calculation_oracle_module_path_mismatch")
    if any(not callable(getattr(module, symbol, None)) for symbol in symbols):
        raise ProducerInputError("calculation_oracle_callable_missing")
    return {
        "module": str(getattr(module, "__name__", "") or ""),
        "relative_path": path.relative_to(root).as_posix(),
        "sha256": _sha256(path),
        "symbols": list(symbols),
    }


def _validate_widget_worker_receipt(
    view_key: str,
    receipt: Any,
) -> tuple[
    dict[str, Any],
    dict[str, str],
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
]:
    if not isinstance(receipt, Mapping):
        raise ProducerInputError(
            f"calculation_widget_oracle_receipt_missing:{view_key}"
        )
    if receipt.get("schema_version") != _WIDGET_WORKER_SCHEMA_VERSION:
        raise ProducerInputError(
            f"calculation_widget_oracle_receipt_schema_invalid:{view_key}"
        )
    payload = receipt.get("payload")
    if not isinstance(payload, Mapping) or not payload:
        raise ProducerInputError(
            f"calculation_widget_oracle_payload_missing:{view_key}"
        )
    normalized_hashes, normalized_descriptors = _validate_input_descriptors(
        label=f"calculation_widget_oracle:{view_key}",
        input_hashes=receipt.get("input_hashes"),
        input_descriptors=receipt.get("input_descriptors"),
    )
    normalized_modules = _validate_module_receipts(
        label=f"calculation_widget_oracle:{view_key}",
        raw_receipts=receipt.get("module_receipts"),
    )
    return (
        dict(payload),
        normalized_hashes,
        normalized_descriptors,
        normalized_modules,
    )


def _bind_widget_oracles(
    views: dict[str, dict[str, Any]],
    worker_receipts: Any,
    *,
    calculation_identity: Mapping[str, Any],
    calculation_root: Path | str,
) -> dict[str, dict[str, Any]]:
    """Bind exact-worker widget payloads without consulting Cloud actual data."""

    if not isinstance(worker_receipts, Mapping) or set(worker_receipts) != set(
        COMPOSITE_WIDGET_VIEW_KEYS
    ):
        raise ProducerInputError("calculation_widget_oracle_set_incomplete")
    if (
        calculation_identity.get("profile_id") != "calculation_2_2_0_p1"
        or not str(calculation_identity.get("commit") or "")
        or not str(calculation_identity.get("tree") or "")
    ):
        raise ProducerInputError("calculation_widget_oracle_identity_invalid")
    root = Path(calculation_root).resolve(strict=False)
    if not root.is_dir():
        raise ProducerInputError("calculation_widget_oracle_root_invalid")
    root_binding = {"path": str(root), **dict(calculation_identity)}
    bindings: dict[str, dict[str, Any]] = {}
    for view_key in COMPOSITE_WIDGET_VIEW_KEYS:
        view = views.get(view_key)
        if not isinstance(view, dict):
            raise ProducerInputError(
                f"calculation_widget_oracle_view_missing:{view_key}"
            )
        (
            worker_payload,
            input_hashes,
            input_descriptors,
            module_receipts,
        ) = _validate_widget_worker_receipt(
            view_key, worker_receipts[view_key]
        )
        payload = dict(worker_payload)
        if view_key == "cost_report":
            overlap = set(payload) & set(_COST_REPORT_CURRENT_CLOUD_ACTIONS)
            if overlap:
                raise ProducerInputError(
                    "calculation_cost_report_current_action_leakage"
                )
            payload.update(_COST_REPORT_CURRENT_CLOUD_ACTIONS)
        data_payload, action_payload = _widget_payload_sections(view_key, payload)
        payload_hash = canonical_hash(payload)
        worker_receipt_hash = canonical_hash(
            {
                "input_hashes": input_hashes,
                "input_descriptors": input_descriptors,
                "module_receipts": module_receipts,
                "payload_hash": canonical_hash(worker_payload),
            }
        )
        section_bindings = {
            "data": _section_binding(
                oracle_profile="calculation_2_2_0_p1",
                payload=data_payload,
            ),
            "actions": _section_binding(
                oracle_profile="current_cloud_architecture",
                payload=action_payload,
            ),
        }
        binding = {
            "schema_version": _WIDGET_BINDING_SCHEMA_VERSION,
            "oracle_identity": dict(calculation_identity),
            "calculation_root": root_binding,
            "input_hashes": input_hashes,
            "input_descriptors": input_descriptors,
            "module_receipts": module_receipts,
            "payload_hash": payload_hash,
            "worker_receipt_hash": worker_receipt_hash,
            "section_bindings": section_bindings,
        }
        if view_key == "payment":
            descriptor = input_descriptors.get(
                "payment_d221_023_approved_override"
            )
            receipt = (
                descriptor.get("payload")
                if isinstance(descriptor, Mapping)
                else None
            )
            required_receipt = {
                "approval_id",
                "classification",
                "aggregation_rule",
                "detail_surfaces_equal",
                "rejected_legacy_total",
                "approved_total",
                "input_hash",
                "output_hash",
            }
            if (
                not isinstance(receipt, Mapping)
                or set(receipt) != required_receipt
                or receipt.get("approval_id")
                != PAYMENT_D221_023_APPROVAL_ID
                or receipt.get("classification")
                != "APPROVED_2_2_2_OVERRIDE"
                or receipt.get("rejected_legacy_total")
                != format(PAYMENT_D221_023_REJECTED_LEGACY_TOTAL, "f")
                or receipt.get("approved_total")
                != format(PAYMENT_D221_023_APPROVED_TOTAL, "f")
            ):
                raise ProducerInputError(
                    "payment_d221_023_override_receipt_invalid"
                )
        view["widget_oracle"] = payload
        view["widget_oracle_binding"] = binding
        bindings[view_key] = binding
    return bindings


def _widget_worker_receipt(
    payload: Mapping[str, Any],
    *,
    input_payloads: Mapping[str, Any],
    module_receipts: list[dict[str, Any]],
) -> dict[str, Any]:
    if not input_payloads:
        raise ProducerInputError("calculation_widget_oracle_inputs_missing")
    input_descriptors = _canonical_input_descriptors(input_payloads)
    return {
        "schema_version": _WIDGET_WORKER_SCHEMA_VERSION,
        "payload": dict(payload),
        "input_hashes": {
            key: descriptor["sha256"]
            for key, descriptor in input_descriptors.items()
        },
        "input_descriptors": input_descriptors,
        "module_receipts": module_receipts,
    }


def _validate_cost_code_display_worker_receipt(
    receipt: Any,
) -> tuple[
    dict[str, Any],
    dict[str, str],
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
]:
    if not isinstance(receipt, Mapping):
        raise ProducerInputError("calculation_cost_code_display_receipt_missing")
    if (
        receipt.get("schema_version")
        != _COST_CODE_DISPLAY_WORKER_SCHEMA_VERSION
    ):
        raise ProducerInputError(
            "calculation_cost_code_display_receipt_schema_invalid"
        )
    payload = receipt.get("payload")
    if not isinstance(payload, Mapping) or not payload:
        raise ProducerInputError("calculation_cost_code_display_payload_missing")
    normalized_hashes, normalized_descriptors = _validate_input_descriptors(
        label="calculation_cost_code_display",
        input_hashes=receipt.get("input_hashes"),
        input_descriptors=receipt.get("input_descriptors"),
    )
    normalized_modules = _validate_module_receipts(
        label="calculation_cost_code_display",
        raw_receipts=receipt.get("module_receipts"),
    )
    return (
        dict(payload),
        normalized_hashes,
        normalized_descriptors,
        normalized_modules,
    )


def _bind_cost_code_display_oracle(
    view: dict[str, Any],
    worker_receipt: Any,
    *,
    calculation_identity: Mapping[str, Any],
    calculation_root: Path | str,
) -> dict[str, Any]:
    if (
        calculation_identity.get("profile_id") != "calculation_2_2_0_p1"
        or not str(calculation_identity.get("commit") or "")
        or not str(calculation_identity.get("tree") or "")
    ):
        raise ProducerInputError(
            "calculation_cost_code_display_identity_invalid"
        )
    root = Path(calculation_root).resolve(strict=False)
    if not root.is_dir():
        raise ProducerInputError(
            "calculation_cost_code_display_root_invalid"
        )
    payload, input_hashes, input_descriptors, module_receipts = (
        _validate_cost_code_display_worker_receipt(worker_receipt)
    )
    payload_hash = canonical_hash(payload)
    worker_receipt_hash = canonical_hash(
        {
            "input_hashes": input_hashes,
            "input_descriptors": input_descriptors,
            "module_receipts": module_receipts,
            "payload_hash": payload_hash,
        }
    )
    binding = {
        "schema_version": _COST_CODE_DISPLAY_BINDING_SCHEMA_VERSION,
        "oracle_identity": dict(calculation_identity),
        "calculation_root": {
            "path": str(root),
            **dict(calculation_identity),
        },
        "input_hashes": input_hashes,
        "input_descriptors": input_descriptors,
        "module_receipts": module_receipts,
        "payload_hash": payload_hash,
        "worker_receipt_hash": worker_receipt_hash,
        "section_bindings": {
            "data": _section_binding(
                oracle_profile="calculation_2_2_0_p1",
                payload=payload,
            )
        },
    }
    view["display_oracle"] = payload
    view["display_oracle_binding"] = binding
    return binding


def _cost_code_display_worker_receipt(
    payload: Mapping[str, Any],
    *,
    input_payloads: Mapping[str, Any],
    module_receipts: list[dict[str, Any]],
) -> dict[str, Any]:
    if not input_payloads:
        raise ProducerInputError("calculation_cost_code_display_inputs_missing")
    input_descriptors = _canonical_input_descriptors(input_payloads)
    return {
        "schema_version": _COST_CODE_DISPLAY_WORKER_SCHEMA_VERSION,
        "payload": dict(payload),
        "input_hashes": {
            key: descriptor["sha256"]
            for key, descriptor in input_descriptors.items()
        },
        "input_descriptors": input_descriptors,
        "module_receipts": module_receipts,
    }


def _exercise_legacy_lifecycle(
    context: Any,
    *,
    oracle_root: Path,
) -> dict[str, Any]:
    """Execute the exact 2.2.0 snapshot/delete/restore/idempotency path."""

    split_engine = importlib.import_module("costflow.split_engine")
    module_receipt = _bound_module_receipt(
        split_engine,
        oracle_root=oracle_root,
        symbols=("SplitEngine",),
    )
    if not isinstance(context.engine, split_engine.SplitEngine):
        raise ProducerInputError("calculation_lifecycle_engine_identity_mismatch")
    methods = ("snapshot_subtree", "delete_row", "restore_rows")
    if any(not callable(getattr(context.engine, method, None)) for method in methods):
        raise ProducerInputError("calculation_lifecycle_callable_missing")
    leaves = sorted(
        _legacy_leaf_rows(context.engine),
        key=lambda row: (int(row.record_id), int(row.sort_order), str(row.row_id)),
    )
    if not leaves:
        raise ProducerInputError("calculation_lifecycle_target_missing")
    target = leaves[0]
    row_id = str(target.row_id)
    snapshot = context.engine.snapshot_subtree(row_id)
    if not snapshot:
        raise ProducerInputError("calculation_lifecycle_snapshot_empty")
    snapshot_hash = canonical_hash(snapshot)
    warnings = context.engine.delete_row(row_id)
    if row_id in context.engine.all_rows:
        raise ProducerInputError("calculation_lifecycle_delete_failed")
    affected = context.engine.restore_rows(snapshot)
    restored = context.engine.snapshot_subtree(row_id)
    expected_restored = []
    snapshot_fields = getattr(context.engine, "_SNAPSHOT_FIELDS", None)
    snapshot_to_row = getattr(split_engine.SplitEngine, "_snapshot_to_row", None)
    if not isinstance(snapshot_fields, tuple) or not callable(snapshot_to_row):
        raise ProducerInputError("calculation_lifecycle_snapshot_contract_invalid")
    for raw in snapshot:
        if not isinstance(raw, Mapping):
            raise ProducerInputError("calculation_lifecycle_snapshot_invalid")
        restored_row = snapshot_to_row(dict(raw))
        expected = {
            field: getattr(restored_row, field)
            for field in snapshot_fields
        }
        expected["warning_flags"] = list(
            getattr(restored_row, "warning_flags", ()) or ()
        )
        expected_restored.append(expected)
    restored_hash = canonical_hash(restored)
    if restored_hash != canonical_hash(expected_restored):
        raise ProducerInputError("calculation_lifecycle_restore_mismatch")
    second_restore = context.engine.restore_rows(snapshot)
    if second_restore:
        raise ProducerInputError("calculation_lifecycle_restore_not_idempotent")
    return {
        "target": (
            "costflow.split_engine.SplitEngine."
            "snapshot_subtree/delete_row/restore_rows"
        ),
        "module_receipt": module_receipt,
        "record_id_hash": canonical_hash(int(target.record_id)),
        "row_id_hash": canonical_hash(row_id),
        "snapshot_row_count": len(snapshot),
        "snapshot_hash": snapshot_hash,
        "restored_snapshot_hash": restored_hash,
        "restore_forced_user_modified": True,
        "restore_level_zero_to_one": any(
            raw.get("level") == 0 for raw in snapshot if isinstance(raw, Mapping)
        ),
        "delete_warning_count": len(warnings or ()),
        "restored_record_ids": sorted(int(value) for value in affected),
        "second_restore_record_ids": [],
        "roundtrip": "passed",
    }


def _exercise_legacy_ai_writeback(
    context: Any,
    *,
    oracle_root: Path,
) -> dict[str, Any]:
    """Execute exact 2.2.0 AI writeback on a bound calculation record."""

    ai_cost_analysis = importlib.import_module("costflow.services.ai_cost_analysis")
    module_receipt = _bound_module_receipt(
        ai_cost_analysis,
        oracle_root=oracle_root,
        symbols=("apply_ai_cost_split",),
    )
    records = {int(record.record_id): record for record in context.records}
    leaves_by_record: dict[int, list[Any]] = {}
    for leaf in _legacy_leaf_rows(context.engine):
        leaves_by_record.setdefault(int(leaf.record_id), []).append(leaf)
    selected: tuple[int, list[Any], Decimal] | None = None
    for record_id, leaves in sorted(leaves_by_record.items()):
        ordered = sorted(leaves, key=lambda row: (int(row.sort_order), str(row.row_id)))
        total = sum(
            (Decimal(str(row.split_amount or 0)) for row in ordered),
            Decimal(),
        )
        if record_id in records and total > 0:
            selected = (record_id, ordered, total)
            break
    if selected is None:
        raise ProducerInputError("calculation_ai_writeback_target_missing")
    record_id, leaves, flow_amount = selected
    rows = [
        {
            "project": str(
                leaf.recognized_project_name or leaf.project_name or ""
            ),
            "code": str(leaf.recognized_cost_code or leaf.cost_code or ""),
            "amount": format(Decimal(str(leaf.split_amount or 0)), "f"),
            "location": "",
        }
        for leaf in leaves
    ]
    result = ai_cost_analysis.apply_ai_cost_split(
        context.engine,
        record_id,
        rows,
        record=records[record_id],
        flow_amount=flow_amount,
    )
    if (
        not isinstance(result, Mapping)
        or result.get("ok") is not True
        or int(result.get("leaf_count") or 0) != len(rows)
        or Decimal(str(result.get("anchored_total") or 0)) != flow_amount
    ):
        raise ProducerInputError("calculation_ai_writeback_result_invalid")
    return {
        "target": "costflow.services.ai_cost_analysis.apply_ai_cost_split",
        "module_receipt": module_receipt,
        "record_id_hash": canonical_hash(record_id),
        "input_row_count": len(rows),
        "input_multiset_hash": canonical_hash(rows),
        "anchored_total": format(flow_amount, "f"),
        "result": dict(result),
    }


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validated_sqlite_components(binding: Mapping[str, Any]) -> dict[str, Path]:
    if binding.get("schema_version") != "costflow.sqlite_wal_triplet.v1":
        raise ProducerInputError("legacy_oracle_database_binding_schema_invalid")
    components = binding.get("components")
    if not isinstance(components, Mapping) or set(components) != set(_SQLITE_COMPONENT_SUFFIXES):
        raise ProducerInputError("legacy_oracle_database_components_incomplete")
    database = components.get("database")
    if not isinstance(database, Mapping):
        raise ProducerInputError("legacy_oracle_database_component_invalid")
    database_path = Path(str(database.get("path") or "")).resolve(strict=False)
    paths: dict[str, Path] = {}
    normalized: dict[str, dict[str, Any]] = {}
    for name, suffix in _SQLITE_COMPONENT_SUFFIXES.items():
        component = components.get(name)
        if not isinstance(component, Mapping):
            raise ProducerInputError(f"legacy_oracle_{name}_component_invalid")
        path = Path(str(component.get("path") or "")).resolve(strict=False)
        if path != Path(f"{database_path}{suffix}"):
            raise ProducerInputError(f"legacy_oracle_{name}_path_invalid")
        expected_sha = str(component.get("sha256") or "").lower()
        expected_bytes = component.get("bytes")
        if (
            not path.is_file()
            or len(expected_sha) != 64
            or expected_bytes != path.stat().st_size
            or _sha256(path) != expected_sha
        ):
            raise ProducerInputError(f"legacy_oracle_{name}_binding_mismatch")
        paths[name] = path
        normalized[name] = {
            "path": str(path),
            "bytes": expected_bytes,
            "sha256": expected_sha,
        }
    expected_binding_sha = canonical_hash(normalized)
    if binding.get("binding_sha256") != expected_binding_sha:
        raise ProducerInputError("legacy_oracle_database_binding_hash_mismatch")
    return paths


def copy_bound_sqlite_triplet(binding: Mapping[str, Any], destination: Path) -> Path:
    """Copy one fully bound DB/WAL/SHM set and reject any concurrent drift."""
    source_paths = _validated_sqlite_components(binding)
    destination.mkdir(parents=True, exist_ok=False)
    target_db = destination / source_paths["database"].name
    target_paths = {
        name: Path(f"{target_db}{suffix}") for name, suffix in _SQLITE_COMPONENT_SUFFIXES.items()
    }
    for name in _SQLITE_COMPONENT_SUFFIXES:
        shutil.copy2(source_paths[name], target_paths[name])
    # Re-read the live source only after the complete triplet has been copied.
    # A writer touching any component during this short window invalidates the
    # snapshot rather than letting SQLite consume an unbound WAL generation.
    _validated_sqlite_components(binding)
    components = binding["components"]
    for name, target in target_paths.items():
        expected = components[name]
        if target.stat().st_size != expected["bytes"] or _sha256(target) != expected["sha256"]:
            raise ProducerInputError(f"legacy_oracle_{name}_snapshot_mismatch")
    return target_db


def load_canonical_input(path: Path, expected_sha256: str) -> dict[str, Any]:
    if _sha256(path) != str(expected_sha256 or "").lower():
        raise ProducerInputError("canonical_raw_sha256_mismatch")
    payload = _load_json(path)
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != "costflow.canonical_raw.v1"
    ):
        raise ProducerInputError("canonical_raw_schema_invalid")
    records = payload.get("records")
    if not isinstance(records, list) or len(records) != SOURCE_TOTAL:
        raise ProducerInputError("canonical_raw_record_count_mismatch")
    identities: set[tuple[str, str]] = set()
    counts: Counter[str] = Counter()
    for row in records:
        if not isinstance(row, dict):
            raise ProducerInputError("canonical_raw_record_invalid")
        source_key = str(row.get("source_key") or "")
        record_key = str(row.get("record_key") or "")
        if (
            source_key not in SOURCE_COUNTS
            or not record_key
            or row.get("is_deleted") not in (0, False)
        ):
            raise ProducerInputError("canonical_raw_identity_invalid")
        fields = row.get("canonical_fields")
        if not isinstance(fields, dict):
            raise ProducerInputError("canonical_raw_fields_missing")
        revision = row.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ProducerInputError("canonical_raw_revision_invalid")
        identity = (source_key, record_key)
        if identity in identities:
            raise ProducerInputError("canonical_raw_identity_duplicate")
        identities.add(identity)
        counts[source_key] += 1
    if dict(counts) != SOURCE_COUNTS:
        raise ProducerInputError("canonical_raw_source_counts_mismatch")
    _validate_ramp_identity_metadata(records)
    return payload


def _validate_ramp_identity_metadata(records: list[dict[str, Any]]) -> None:
    """Require the approved Ramp-v2 identity needed by the historical adapter."""

    form_counts: Counter[str] = Counter()
    ordinals: dict[tuple[str, str], set[int]] = {}
    for row in records:
        if row.get("source_key") != _RAMP_SOURCE_KEY:
            continue
        form_key = str(row.get("source_form_key") or "")
        identity_version = str(row.get("identity_version") or "")
        parent_hash = str(row.get("transaction_parent_hash") or "")
        fingerprint = str(row.get("canonical_fingerprint") or "")
        raw_row_hash = str(row.get("raw_row_hash") or "")
        content_hash = str(row.get("canonical_content_hash") or "")
        ordinal = row.get("occurrence_ordinal")
        provenance = row.get("provenance")
        fields = row.get("canonical_fields")
        flow_fields = row.get("flow_fields")
        if (
            form_key not in RAMP_FORM_COUNTS
            or identity_version != _RAMP_IDENTITY_VERSION
            or not _is_lower_hex64(parent_hash)
            or not _is_lower_hex64(fingerprint)
            or not _is_lower_hex64(raw_row_hash)
            or not _is_lower_hex64(content_hash)
            or isinstance(ordinal, bool)
            or not isinstance(ordinal, int)
            or ordinal < 1
            or not isinstance(provenance, Mapping)
            or isinstance(provenance.get("logical_row"), bool)
            or not isinstance(provenance.get("logical_row"), int)
            or int(provenance["logical_row"]) < 1
            or not isinstance(fields, Mapping)
            or not str(fields.get("currency") or fields.get("currency_code") or "").strip()
        ):
            raise ProducerInputError("canonical_raw_ramp_identity_metadata_invalid")
        if not isinstance(flow_fields, Mapping) or any(
            field not in flow_fields for field in _RAMP_ORACLE_FLOW_FIELDS
        ):
            raise ProducerInputError("canonical_raw_flow_fields_missing")
        match = _RAMP_RECORD_KEY_PATTERN.fullmatch(str(row.get("record_key") or ""))
        if (
            match is None
            or match.group(1) != parent_hash
            or match.group(2) != fingerprint
            or int(match.group(3)) != ordinal
        ):
            raise ProducerInputError("canonical_raw_ramp_record_key_mismatch")
        group = (parent_hash, fingerprint)
        group_ordinals = ordinals.setdefault(group, set())
        if ordinal in group_ordinals:
            raise ProducerInputError("canonical_raw_ramp_occurrence_duplicate")
        group_ordinals.add(ordinal)
        form_counts[form_key] += 1
    if dict(form_counts) != RAMP_FORM_COUNTS:
        raise ProducerInputError("canonical_raw_ramp_form_counts_mismatch")
    if any(values != set(range(1, len(values) + 1)) for values in ordinals.values()):
        raise ProducerInputError("canonical_raw_ramp_occurrence_gap")


def _load_legacy_correctness_oracle(oracle_root: Path) -> Any:
    """Load one exact historical oracle without reusing current-H modules."""
    resolved_root = oracle_root.resolve()
    for name in tuple(sys.modules):
        if name == "costflow" or name.startswith("costflow."):
            sys.modules.pop(name, None)
    sys.path.insert(0, str(resolved_root))
    importlib.invalidate_caches()
    module = importlib.import_module("costflow.services.correctness_oracle")
    module_path = Path(str(module.__file__ or "")).resolve()
    if not module_path.is_relative_to(resolved_root):
        raise ProducerInputError("legacy_oracle_module_path_mismatch")
    return module


def _worker(
    *,
    artifact_path: Path,
    db_path: Path,
    output: Path,
    oracle_root: Path,
    project_id: str,
    recognition_overlay_path: Path | None = None,
    contract_project_identities_path: Path | None = None,
    parent_amounts_path: Path | None = None,
) -> int:
    oracle = _load_legacy_correctness_oracle(oracle_root)
    oracle_project_map = importlib.import_module("costflow.project_map")
    if not Path(str(oracle_project_map.__file__ or "")).resolve().is_relative_to(
        oracle_root.resolve()
    ):
        raise ProducerInputError("legacy_name_adapter_module_path_mismatch")

    artifact = _load_json(artifact_path)
    context = oracle.load_headless(str(db_path), copy_first=True)
    if context is None:
        raise ProducerInputError("legacy_oracle_database_unreadable")
    try:
        _reconcile_legacy_ramp_snapshot(context, artifact)
        _hydrate_records_from_canonical(context, artifact)
        _attach_contract_alignment_index(context, oracle_root=oracle_root)
        _rebuild_automatic_legacy_splits(context, oracle=oracle)
        if recognition_overlay_path is None:
            _apply_approved_name_authority(context, oracle_project_map)
            _finalize_recognition_alignment(context, oracle=oracle)
            recognition_rows = _recognition_actual_rows(context)
            contract_project_identities = _recognized_contract_project_identities(context)
            payload = {
                "leaf_rows": recognition_rows,
                "contract_project_identities": contract_project_identities,
                "invocation": {
                    "target": "costflow.services.correctness_oracle.load_headless",
                    "oracle_root": str(oracle_root.resolve()),
                    "recognition_overlay_applied": False,
                    "result_hash": canonical_hash(recognition_rows),
                },
            }
        else:
            if parent_amounts_path is None:
                raise ProducerInputError("legacy_parent_amounts_missing")
            parent_amounts = _load_json(parent_amounts_path)
            if not isinstance(parent_amounts, Mapping) or not parent_amounts:
                raise ProducerInputError("legacy_parent_amounts_invalid")
            overlay = _load_json(recognition_overlay_path)
            if not isinstance(overlay, Mapping):
                raise ProducerInputError("composite_recognition_overlay_invalid")
            if contract_project_identities_path is None:
                raise ProducerInputError("contract_project_identities_missing")
            contract_project_identities = _load_json(contract_project_identities_path)
            if not isinstance(contract_project_identities, Mapping):
                raise ProducerInputError("contract_project_identities_invalid")
            _apply_frozen_recognition(context, overlay)
            _materialize_frozen_recognition_for_presenters(context)
            context.contracts_by_row = oracle._build_contracts_by_row(
                context.db,
                context.records,
                context.engine,
                context.project_resolver,
            )
            leaves, source_records = _legacy_actual_rows(
                context,
                artifact,
                parent_amounts=parent_amounts,
            )
            snapshot = oracle.view_snapshot(
                context,
                records=_records_for_project(context, project_id=project_id),
            )
            project_budget_view = _legacy_project_budget_view(context)
            widget_oracles = _legacy_widget_oracles(
                context,
                oracle_root=oracle_root,
                project_id=project_id,
            )
            cost_code_display_oracle = _legacy_cost_code_display_oracle(
                context,
                oracle_root=oracle_root,
                project_id=project_id,
            )
            financial_records = _legacy_cost_summary_records(
                context,
                project_id=project_id,
                revision=max(
                    int(row.get("revision") or 0)
                    for row in artifact["records"]
                ),
            )
            fixture_records = _legacy_fixture_records(
                context,
                project_identity_by_token=contract_project_identities,
            )
            lifecycle_receipt = _exercise_legacy_lifecycle(
                context,
                oracle_root=oracle_root,
            )
            ai_writeback_receipt = _exercise_legacy_ai_writeback(
                context,
                oracle_root=oracle_root,
            )
            view_amount_cells = {
                view: [
                    {"row_id": row_id, "metric": metric, "value": value}
                    for (row_id, metric), value in sorted(cells.items())
                ]
                for view, cells in snapshot.cells.items()
            }
            view_amount_cells["supplier"] = _legacy_supplier_view_amount_cells(
                context,
                project_id=project_id,
            )
            payload = {
                "leaf_rows": leaves,
                "source_records": source_records,
                "view_amount_cells": view_amount_cells,
                "project_budget_view": project_budget_view,
                "widget_oracles": widget_oracles,
                "cost_code_display_oracle": cost_code_display_oracle,
                "financial_records": financial_records,
                "fixture_records": fixture_records,
                "calculation_rule_receipts": {
                    "lifecycle.delete_restore": lifecycle_receipt,
                    "ai.result_writeback": ai_writeback_receipt,
                },
                "invocation": {
                    "target": "costflow.services.correctness_oracle.load_headless",
                    "oracle_root": str(oracle_root.resolve()),
                    "recognition_overlay_applied": True,
                    "result_hash": canonical_hash(
                        {"leaf_rows": leaves, "source_records": source_records}
                    ),
                },
            }
        output.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
    finally:
        context.db.close()
    return 0


def _attach_contract_alignment_index(context: Any, *, oracle_root: Path) -> None:
    """Mirror the exact historical client contract-index attachment."""
    project_map = importlib.import_module("costflow.project_map")
    contract_index = importlib.import_module("costflow.services.contract_index")
    resolved_root = oracle_root.resolve()
    for module in (project_map, contract_index):
        module_path = Path(str(module.__file__ or "")).resolve()
        if not module_path.is_relative_to(resolved_root):
            raise ProducerInputError("contract_alignment_module_path_mismatch")
    setter = getattr(context.engine, "set_contract_index", None)
    if not callable(setter):
        raise ProducerInputError("contract_alignment_engine_unsupported")
    project_resolver = context.project_resolver

    def canonical_project(token: Any) -> str:
        raw = str(token or "")
        try:
            return project_resolver.resolve_token(raw).project_name or raw
        except Exception:
            return raw

    vendor_resolver = project_map.VendorResolver(context.vendors)
    index = contract_index.build_contract_index(
        context.db,
        "local",
        context.cost_codes,
        vendor_resolver,
        canonical_project,
    )
    if index is None:
        raise ProducerInputError("contract_alignment_index_missing")
    setter(index)
    context.engine._commitment_vendor_resolver = vendor_resolver


def _finalize_recognition_alignment(context: Any, *, oracle: Any) -> None:
    """Re-run 2.1.27 cost-code recognition after approved name/vendor authority."""
    records_by_id: dict[int, Any] = {}
    for record in context.records:
        record_id = int(record.record_id)
        if record_id in records_by_id:
            raise ProducerInputError("recognition_record_identity_duplicate")
        records_by_id[record_id] = record
    realign = getattr(context.engine, "re_recognize_flows", None)
    if not callable(realign):
        raise ProducerInputError("contract_alignment_recompute_unsupported")
    realign(records_by_id)
    context.contracts_by_row = oracle._build_contracts_by_row(
        context.db,
        context.records,
        context.engine,
        context.project_resolver,
    )


def _recognition_actual_rows(context: Any) -> list[dict[str, Any]]:
    """Serialize only the three frozen recognition outputs from 2.1.27."""
    records = {int(record.record_id): record for record in context.records}
    if len(records) != len(context.records):
        raise ProducerInputError("recognition_record_identity_duplicate")
    rows: list[dict[str, Any]] = []
    for split in sorted(
        _legacy_leaf_rows(context.engine),
        key=lambda item: (int(item.record_id), int(item.sort_order), str(item.row_id)),
    ):
        record_id = int(split.record_id)
        record = records.get(record_id)
        if record is None:
            raise ProducerInputError("recognition_record_identity_missing")
        derived = dict(record.derived or {})
        rows.append(
            {
                "record_key": str(split.row_id),
                "project_id": str(split.recognized_project_id or ""),
                "project_name": str(
                    split.recognized_project_name or split.project_name or ""
                ),
                "cost_code": str(split.recognized_cost_code or split.cost_code or ""),
                "cost_code_description": str(
                    split.recognized_cost_code_desc or ""
                ),
                "recognition_rule": {
                    "project": str(split.recognized_project_state or ""),
                    "cost_code": str(split.recognized_cost_code_state or ""),
                },
                "vendor_attribution": {
                    "vendor_id": str(derived.get("recognized_vendor_id") or ""),
                    "vendor_name": str(derived.get("recognized_vendor_name") or ""),
                    "vendor_state": str(derived.get("recognized_vendor_state") or ""),
                },
                "other_attribution": {"record_id": record_id},
            }
        )
    if not rows:
        raise ProducerInputError("recognition_output_empty")
    return rows


def _cloud_view_worker(
    *,
    artifact_path: Path,
    db_path: Path,
    projection_path: Path,
    output: Path,
    oracle_root: Path,
    project_id: str,
) -> int:
    """Run the exact 2.2.0 calculation view oracle over exact Cloud PG rows."""
    oracle = _load_legacy_correctness_oracle(oracle_root)
    artifact = _load_json(artifact_path)
    projection = _load_json(projection_path)
    rows = projection.get("rows") if isinstance(projection, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise ProducerInputError("cloud_view_projection_rows_missing")
    context = oracle.load_headless(str(db_path), copy_first=True)
    if context is None:
        raise ProducerInputError("legacy_oracle_database_unreadable")
    try:
        _reconcile_legacy_ramp_snapshot(context, artifact)
        _hydrate_records_from_canonical(context, artifact)
        _attach_contract_alignment_index(context, oracle_root=oracle_root)
        _install_cloud_projection_rows(context, rows, oracle=oracle)
        snapshot = oracle.view_snapshot(
            context,
            records=_records_for_project(context, project_id=project_id),
        )
        view_amount_cells = {
            view: [
                {"row_id": row_id, "metric": metric, "value": value}
                for (row_id, metric), value in sorted(cells.items())
            ]
            for view, cells in snapshot.cells.items()
        }
        view_amount_cells["supplier"] = _legacy_supplier_view_amount_cells(
            context,
            project_id=project_id,
        )
        widget_oracles = _legacy_widget_oracles(
            context,
            oracle_root=oracle_root,
            project_id=project_id,
        )
        cost_code_display_oracle = _legacy_cost_code_display_oracle(
            context,
            oracle_root=oracle_root,
            project_id=project_id,
        )
        output.write_text(
            json.dumps(
                {
                    "view_amount_cells": view_amount_cells,
                    "widget_oracles": widget_oracles,
                    "cost_code_display_oracle": cost_code_display_oracle,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    finally:
        context.db.close()
    return 0


def _install_cloud_projection_rows(
    context: Any,
    rows: list[Mapping[str, Any]],
    *,
    oracle: Any,
) -> None:
    """Replace only the in-memory split tree with exact PostgreSQL readback."""
    split_engine = importlib.import_module("costflow.split_engine")
    record_by_key = {str(record.record_key or ""): record for record in context.records}
    record_by_id = {int(record.record_id): record for record in context.records}
    rows_by_record: dict[int, list[Any]] = {}
    all_rows: dict[str, Any] = {}
    vendor_by_record: dict[int, tuple[str, str]] = {}
    for raw in rows:
        source_key = str(raw.get("source_key") or "")
        record_key = str(raw.get("record_key") or "")
        record = record_by_key.get(record_key)
        if record is None or not source_key:
            raise ProducerInputError("cloud_view_projection_record_missing")
        record_id = int(record.record_id)
        row = split_engine.SplitRow(
            row_id=str(raw.get("row_id") or ""),
            record_id=record_id,
            parent_row_id=str(raw.get("parent_row_id") or "") or None,
            level=int(raw.get("level") or 0),
            sort_order=int(raw.get("sort_order") or 0),
            project_name=str(raw.get("project_name") or ""),
            cost_code=str(raw.get("cost_code") or ""),
            split_amount=float(Decimal(str(raw.get("split_amount") or 0))),
            split_basis=str(raw.get("split_basis") or ""),
            warning_flags=list(raw.get("warning_flags") or ()),
            is_user_modified=bool(raw.get("is_user_modified")),
            recognized_project_id=str(raw.get("recognized_project_id") or ""),
            recognized_project_state=str(raw.get("recognized_project_state") or ""),
            recognized_project_name=str(raw.get("recognized_project_name") or ""),
            recognized_cost_code=str(raw.get("recognized_cost_code") or ""),
            recognized_cost_code_state=str(raw.get("recognized_cost_code_state") or ""),
            recognized_cost_code_desc=str(raw.get("recognized_cost_code_desc") or ""),
        )
        if not row.row_id or row.row_id in all_rows:
            raise ProducerInputError("cloud_view_projection_row_identity_invalid")
        rows_by_record.setdefault(record_id, []).append(row)
        all_rows[row.row_id] = row
        if bool(raw.get("is_leaf")):
            vendor_by_record[record_id] = (
                str(raw.get("vendor_id") or ""),
                str(raw.get("vendor_name") or ""),
            )
    if set(rows_by_record) != {int(record.record_id) for record in context.records}:
        raise ProducerInputError("cloud_view_projection_parent_set_mismatch")
    for record_id, record_rows in rows_by_record.items():
        record_rows.sort(key=lambda item: (item.sort_order, item.row_id))
        record = record_by_id[record_id]
        vendor_id, vendor_name = vendor_by_record.get(record_id, ("", ""))
        derived = dict(record.derived or {})
        derived["recognized_vendor_id"] = vendor_id
        derived["recognized_vendor_name"] = vendor_name
        record.derived = derived
    context.engine.rows_by_record.clear()
    context.engine.rows_by_record.update(rows_by_record)
    context.engine.all_rows.clear()
    context.engine.all_rows.update(all_rows)
    context.contracts_by_row = oracle._build_contracts_by_row(
        context.db,
        context.records,
        context.engine,
        context.project_resolver,
    )


def _legacy_ramp_migration_plan(
    context: Any,
    artifact: Mapping[str, Any],
) -> tuple[dict[str, Any], list[Mapping[str, Any]]]:
    """Plan the already-approved initial Ramp-v2 migration for one oracle copy."""

    canonical_rows = [
        row
        for row in artifact.get("records", ())
        if isinstance(row, Mapping) and row.get("source_key") == _RAMP_SOURCE_KEY
    ]
    _validate_ramp_identity_metadata(
        [row for row in artifact.get("records", ()) if isinstance(row, dict)]
    )
    incoming_other = sorted(
        (
            row
            for row in canonical_rows
            if row.get("source_form_key") == "other_ramp"
        ),
        key=lambda row: (
            str(row["transaction_parent_hash"]),
            str(row["canonical_fingerprint"]),
            int(row["occurrence_ordinal"]),
        ),
    )
    old_rows = context.db.fetchall(
        """select record_key from flow_transactions
        where source_key=? order by imported_at,source_row,record_key""",
        (_RAMP_SOURCE_KEY,),
    )
    old_keys = [str(_mapping(row).get("record_key") or "") for row in old_rows]
    records_by_key = {
        str(record.record_key or ""): record for record in context.records
    }
    if len(old_keys) != RAMP_LEGACY_MIGRATION_COUNTS["legacy"] or any(
        not key or key not in records_by_key for key in old_keys
    ):
        raise ProducerInputError("legacy_ramp_source_binding_mismatch")

    manual_by_id: dict[int, list[dict[str, Any]]] = {}
    for record in (records_by_key[key] for key in old_keys):
        record_id = int(record.record_id)
        manual_rows: list[dict[str, Any]] = []
        for table in ("cell_state", "split_rows"):
            for raw in context.db.fetchall(
                f"""select * from {table}
                where record_id=? and coalesce(is_user_modified,0)=1
                  and coalesce(is_deleted,0)=0""",
                (record_id,),
            ):
                manual_rows.append({"table": table, **_mapping(raw)})
        if manual_rows:
            manual_by_id[record_id] = manual_rows

    legacy_rows = []
    for key in old_keys:
        record = records_by_key[key]
        manual_rows = manual_by_id.get(int(record.record_id), ())
        legacy_rows.append(
            {
                "record_key": key,
                "canonical_fields": dict(record.raw or {}),
                "has_manual_overlay": bool(manual_rows),
                "manual_overlay_hash": (
                    canonical_hash(manual_rows) if manual_rows else ""
                ),
            }
        )
    try:
        plan = plan_initial_ramp_v2_migration(
            legacy_rows=legacy_rows,
            incoming_rows=incoming_other,
        )
    except RampLegacyMigrationError as exc:
        raise ProducerInputError(
            f"legacy_ramp_identity_migration_failed:{exc}"
        ) from exc
    expected = RAMP_LEGACY_MIGRATION_COUNTS
    if (
        not plan.get("confirm_allowed")
        or int(plan.get("migrated_count") or 0) != expected["migrated"]
        or int(plan.get("new_count") or 0) != expected["new"]
        or int(plan.get("retire_count") or 0) != expected["retired"]
        or int(plan.get("ambiguous_count") or 0) != 0
    ):
        raise ProducerInputError("legacy_ramp_identity_migration_binding_mismatch")
    for action in (*plan["mappings"], *plan["new_rows"]):
        index = int(action["input_index"])
        if str(action["record_key"]) != str(incoming_other[index]["record_key"]):
            raise ProducerInputError("legacy_ramp_identity_migration_key_mismatch")
    return plan, incoming_other


def _table_has_column(db: Any, table: str, column: str) -> bool:
    return column in {
        str(_mapping(row).get("name") or "")
        for row in db.fetchall(f"pragma table_info({table})", ())
    }


def _oracle_flow_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    is_ramp = (
        str(row.get("source_key") or "") == _RAMP_SOURCE_KEY
        or str(row.get("identity_version") or "") == _RAMP_IDENTITY_VERSION
    )
    field_name = (
        "flow_fields"
        if is_ramp
        else "canonical_fields"
    )
    fields = row.get(field_name)
    if not isinstance(fields, Mapping):
        raise ProducerInputError(f"canonical_raw_{field_name}_missing")
    return {str(key): value for key, value in fields.items()}


def _canonical_flow_transaction(row: Mapping[str, Any]) -> dict[str, Any]:
    canonical_fields = row.get("canonical_fields")
    if not isinstance(canonical_fields, Mapping):
        raise ProducerInputError("canonical_raw_fields_missing")
    fields = _oracle_flow_fields(row)
    provenance = row.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ProducerInputError("canonical_raw_ramp_identity_metadata_invalid")
    result = dict(fields)
    result.update(
        {
            "record_key": str(row["record_key"]),
            "source_key": _RAMP_SOURCE_KEY,
            "source_artifact_path": str(provenance.get("source_name") or ""),
            "source_sheet": str(provenance.get("sheet") or ""),
            "source_row": int(provenance["logical_row"]),
            "source_record_id": str(canonical_fields.get("external_id") or ""),
            "raw_json": json.dumps(
                {
                    "canonical_fields": dict(canonical_fields),
                    "source_form_key": row["source_form_key"],
                    "identity_version": row["identity_version"],
                    "transaction_parent_hash": row["transaction_parent_hash"],
                    "canonical_fingerprint": row["canonical_fingerprint"],
                    "occurrence_ordinal": row["occurrence_ordinal"],
                    "raw_row_hash": row["raw_row_hash"],
                    "canonical_content_hash": row["canonical_content_hash"],
                    "provenance": dict(provenance),
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        }
    )
    return result


def _reconcile_legacy_ramp_snapshot(context: Any, artifact: Mapping[str, Any]) -> None:
    """Re-key one private historical-oracle copy to the approved Ramp-v2 snapshot."""

    canonical_rows = [
        row
        for row in artifact.get("records", ())
        if isinstance(row, Mapping)
    ]
    canonical_keys = {str(row.get("record_key") or "") for row in canonical_rows}
    current_keys = {str(record.record_key or "") for record in context.records}
    if current_keys == canonical_keys:
        return

    canonical_non_ramp = {
        str(row["record_key"])
        for row in canonical_rows
        if row.get("source_key") != _RAMP_SOURCE_KEY
    }
    old_ramp_key_rows = context.db.fetchall(
        "select record_key from flow_transactions where source_key=?",
        (_RAMP_SOURCE_KEY,),
    )
    old_ramp_keys = {
        str(_mapping(row).get("record_key") or "") for row in old_ramp_key_rows
    }
    if current_keys - old_ramp_keys != canonical_non_ramp:
        raise ProducerInputError("legacy_non_ramp_record_key_set_mismatch")

    plan, incoming_other = _legacy_ramp_migration_plan(context, artifact)
    records_by_key = {
        str(record.record_key or ""): record for record in context.records
    }
    loader = importlib.import_module("costflow.loader")
    schema = importlib.import_module("costflow.schema")
    legacy_db = importlib.import_module("costflow.db")

    id_changes: dict[int, tuple[int, str]] = {}
    final_by_key = {
        key: record
        for key, record in records_by_key.items()
        if key not in old_ramp_keys
    }
    for action in plan["mappings"]:
        old_key = str(action["legacy_record_key"])
        new_key = str(action["record_key"])
        record = records_by_key[old_key]
        old_id = int(record.record_id)
        new_id = int(schema.record_id_for_key(new_key))
        if new_id < 1:
            raise ProducerInputError("legacy_ramp_record_id_invalid")
        id_changes[old_id] = (new_id, new_key)
        record.record_id = new_id
        record.record_key = new_key
        incoming = incoming_other[int(action["input_index"])]
        record.excel_row = int(incoming["provenance"]["logical_row"])
        final_by_key[new_key] = record

    record_type = type(context.records[0])
    current_ramp_rows = [
        row for row in canonical_rows if row.get("source_key") == _RAMP_SOURCE_KEY
    ]
    for row in current_ramp_rows:
        key = str(row["record_key"])
        if key in final_by_key:
            continue
        fields = {
            str(name): "" if value is None else str(value)
            for name, value in _oracle_flow_fields(row).items()
        }
        record_id = int(schema.record_id_for_key(key))
        final_by_key[key] = record_type(
            record_id=record_id,
            excel_row=int(row["provenance"]["logical_row"]),
            raw=dict(fields),
            effective=dict(fields),
            record_key=key,
            payment_date=loader._parse_payment_date(fields.get("request_no", "")),
            derived={},
        )
    if set(final_by_key) != canonical_keys:
        raise ProducerInputError("legacy_ramp_reconciled_record_key_set_mismatch")
    final_ids = [int(record.record_id) for record in final_by_key.values()]
    if len(final_ids) != len(set(final_ids)):
        raise ProducerInputError("legacy_ramp_reconciled_record_id_collision")

    with context.db.transaction() as connection:
        for table in _LEGACY_RECORD_ID_TABLES:
            if not _table_has_column(context.db, table, "record_id"):
                continue
            for old_id in id_changes:
                connection.execute(
                    f"update {table} set record_id=? where record_id=?",
                    (-old_id, old_id),
                )
            for old_id, (new_id, _new_key) in id_changes.items():
                connection.execute(
                    f"update {table} set record_id=? where record_id=?",
                    (new_id, -old_id),
                )
        if _table_has_column(context.db, "split_rows", "record_key"):
            for _old_id, (new_id, new_key) in id_changes.items():
                connection.execute(
                    "update split_rows set record_key=? where record_id=?",
                    (new_key, new_id),
                )

    rows_by_record = context.engine.rows_by_record
    for old_id, (new_id, _new_key) in id_changes.items():
        migrated_rows = list(rows_by_record.pop(old_id, ()))
        _rebind_ramp_split_row_identities(
            migrated_rows,
            new_record_id=new_id,
        )
        if migrated_rows:
            rows_by_record[new_id] = migrated_rows
    retired_ids = {
        int(records_by_key[str(action["legacy_record_key"])].record_id)
        for action in plan["retired_legacy_rows"]
    }
    for retired_id in retired_ids:
        rows_by_record.pop(retired_id, None)
    remaining_rows = [
        row
        for row in context.engine.all_rows.values()
        if int(row.record_id) not in retired_ids
    ]
    context.engine.all_rows = {str(row.row_id): row for row in remaining_rows}
    if len(context.engine.all_rows) != len(remaining_rows):
        raise ProducerInputError("legacy_ramp_split_row_identity_collision")

    legacy_db.FlowTransactionDAO(context.db).replace_source(
        _RAMP_SOURCE_KEY,
        [_canonical_flow_transaction(row) for row in current_ramp_rows],
    )
    context.records = [final_by_key[str(row["record_key"])] for row in canonical_rows]


def _rebind_ramp_split_row_identities(
    rows: list[Any],
    *,
    new_record_id: int,
) -> None:
    """Re-key one migrated Ramp split tree inside the private Oracle copy."""

    if new_record_id < 1:
        raise ProducerInputError("legacy_ramp_record_id_invalid")
    for row in rows:
        for attribute in ("row_id", "parent_row_id"):
            value = getattr(row, attribute, None)
            if value in (None, "") and attribute == "parent_row_id":
                setattr(row, attribute, None)
                continue
            prefix, separator, suffix = str(value or "").partition("-")
            if not separator or not prefix.isdecimal() or not suffix.startswith("L"):
                raise ProducerInputError("legacy_ramp_split_row_identity_invalid")
            setattr(row, attribute, f"{new_record_id}-{suffix}")
        row.record_id = new_record_id


def _hydrate_records_from_canonical(context: Any, artifact: Mapping[str, Any]) -> None:
    """Run the mature oracle against the exact canonical source snapshot."""

    canonical_by_key = {
        str(row["record_key"]): row
        for row in artifact.get("records", ())
        if isinstance(row, Mapping)
    }
    if len(canonical_by_key) != sum(SOURCE_COUNTS.values()):
        raise ProducerInputError("legacy_canonical_record_key_set_mismatch")
    record_by_id = {int(record.record_id): record for record in context.records}
    if {str(record.record_key or "") for record in context.records} != set(canonical_by_key):
        raise ProducerInputError("legacy_canonical_record_key_set_mismatch")

    overrides_by_record: dict[int, dict[str, str]] = {}
    record_ids = sorted(record_by_id)
    if record_ids:
        placeholders = ",".join("?" for _value in record_ids)
        for raw in context.db.fetchall(
            f"""select record_id,"column",value from cell_state
            where org_id=? and coalesce(is_deleted,0)=0
              and record_id in ({placeholders})""",
            ("local", *record_ids),
        ):
            row = _mapping(raw)
            overrides_by_record.setdefault(int(row["record_id"]), {})[
                str(row["column"])
            ] = "" if row.get("value") is None else str(row["value"])

    for record_id, record in record_by_id.items():
        canonical = canonical_by_key[str(record.record_key)]
        fields = _oracle_flow_fields(canonical)
        normalized = {
            str(key): "" if value is None else str(value) for key, value in fields.items()
        }
        record.raw = dict(normalized)
        record.effective = dict(normalized)
        overrides = overrides_by_record.get(record_id, {})
        record.effective.update(overrides)
        vendor_id = overrides.get("recognized_vendor_id")
        vendor_name = overrides.get("recognized_vendor_name")
        if vendor_id is not None or vendor_name is not None:
            derived = dict(record.derived or {})
            if vendor_id is not None:
                derived["recognized_vendor_id"] = vendor_id
            if vendor_name is not None:
                derived["recognized_vendor_name"] = vendor_name
            derived["recognized_vendor_state"] = "user"
            derived["recognized_vendor_method"] = "user"
            record.derived = derived


def _apply_approved_name_authority(context: Any, legacy_project_map: Any) -> None:
    """Apply the approved name-only identity adapter atop the 2.1.27 resolver.

    Blank adapter IDs mechanically prevent display numbers from entering exact
    or fuzzy matching.  Object identity maps the mature resolver's result back
    to the original stable business identity after the name/address decision.
    """

    project_identity_by_object: dict[int, str] = {}
    project_ids_by_name: dict[str, list[str]] = {}
    adapter_projects = []
    source_projects = list(context.projects.all)
    opaque_id_by_stable_id: dict[str, str] = {}
    for ordinal, project in enumerate(source_projects, start=1):
        stable_id = str(getattr(project, "project_id", "") or "").strip()
        if not stable_id or stable_id in opaque_id_by_stable_id:
            raise ProducerInputError("name_authority_project_identity_invalid")
        opaque_id_by_stable_id[stable_id] = f"__name_authority_{ordinal:08d}"
    for project in source_projects:
        stable_id = str(getattr(project, "project_id", "") or "").strip()
        parent_id = str(getattr(project, "parent_id", "") or "").strip()
        adapter = legacy_project_map.Project(
            project_id=opaque_id_by_stable_id[stable_id],
            name=str(getattr(project, "name", "") or ""),
            door_number=str(getattr(project, "door_number", "") or ""),
            street_tokens=list(getattr(project, "street_tokens", ()) or ()),
            is_parent=bool(getattr(project, "is_parent", True)),
            parent_id=opaque_id_by_stable_id.get(parent_id),
        )
        project_identity_by_object[id(adapter)] = stable_id
        project_ids_by_name.setdefault(adapter.name.casefold(), []).append(stable_id)
        adapter_projects.append(adapter)
    project_resolver = legacy_project_map.ProjectResolver(
        legacy_project_map.ProjectIndex(adapter_projects)
    )

    vendor_ids_by_name: dict[str, list[str]] = {}
    adapter_vendors = []
    for vendor in context.vendors.all:
        adapter = legacy_project_map.Vendor(
            vendor_id="",
            name=str(getattr(vendor, "name", "") or ""),
        )
        vendor_ids_by_name.setdefault(adapter.name.casefold(), []).append(
            str(getattr(vendor, "vendor_id", "") or "")
        )
        adapter_vendors.append(adapter)
    vendor_resolver = legacy_project_map.VendorResolver(
        legacy_project_map.VendorIndex(adapter_vendors)
    )

    for row in _legacy_leaf_rows(context.engine):
        if str(getattr(row, "recognized_project_state", "") or "") in {
            "user",
            "manual_override",
        }:
            continue
        raw_name = str(getattr(row, "project_name", "") or "")
        match = project_resolver.index.resolve_one(raw_name)
        matched = match.matched
        duplicate_exact_name = len(project_ids_by_name.get(raw_name.casefold(), ())) > 1
        if duplicate_exact_name or match.ambiguous:
            row.recognized_project_id = ""
            row.recognized_project_name = raw_name
            row.recognized_project_state = "ambiguous"
        elif matched is not None:
            row.recognized_project_id = project_identity_by_object.get(id(matched), "")
            row.recognized_project_name = str(matched.name or raw_name)
            row.recognized_project_state = str(
                project_resolver._state_for_match(raw_name, match) or "unmatched"
            )
        else:
            row.recognized_project_id = ""
            row.recognized_project_name = raw_name
            row.recognized_project_state = "unmatched"

    for record in context.records:
        derived = dict(record.derived or {})
        if str(derived.get("recognized_vendor_state") or "") in {
            "user",
            "manual_override",
        }:
            continue
        raw_vendor_name = str(
            record.get("payee") or record.get("merchant_name") or ""
        )
        resolution = vendor_resolver.resolve(raw_vendor_name)
        identities = vendor_ids_by_name.get(str(resolution.vendor_name or "").casefold(), ())
        duplicate_name = len(identities) > 1
        derived["recognized_vendor_id"] = (
            identities[0] if len(identities) == 1 and not duplicate_name else ""
        )
        derived["recognized_vendor_name"] = str(resolution.vendor_name or "")
        derived["recognized_vendor_state"] = (
            "ambiguous" if duplicate_name else str(resolution.state or "unmatched")
        )
        derived["recognized_vendor_method"] = str(resolution.method or "")
        record.derived = derived


def _freeze_recognition_output(
    leaves: list[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Freeze only approved 2.1.27 recognition fields by stable split-row ID."""
    overlay: dict[str, dict[str, Any]] = {}
    for raw_leaf in leaves:
        leaf = dict(raw_leaf)
        row_id = str(leaf.get("record_key") or "").strip()
        other = leaf.get("other_attribution")
        rules = leaf.get("recognition_rule")
        vendor = leaf.get("vendor_attribution")
        if (
            not row_id
            or row_id in overlay
            or not isinstance(other, Mapping)
            or not isinstance(rules, Mapping)
            or not isinstance(vendor, Mapping)
        ):
            raise ProducerInputError("composite_recognition_overlay_invalid")
        record_id = other.get("record_id")
        if isinstance(record_id, bool) or not isinstance(record_id, int):
            raise ProducerInputError("composite_recognition_overlay_invalid")
        overlay[row_id] = {
            "record_id": record_id,
            "project_id": str(leaf.get("project_id") or ""),
            "project_name": str(leaf.get("project_name") or ""),
            "project_state": str(rules.get("project") or ""),
            "cost_code": str(leaf.get("cost_code") or ""),
            "cost_code_description": str(leaf.get("cost_code_description") or ""),
            "cost_code_state": str(rules.get("cost_code") or ""),
            "vendor_id": str(vendor.get("vendor_id") or ""),
            "vendor_name": str(vendor.get("vendor_name") or ""),
            "vendor_state": str(vendor.get("vendor_state") or ""),
        }
    if not overlay:
        raise ProducerInputError("composite_recognition_overlay_empty")
    return overlay


def _apply_frozen_recognition(
    context: Any,
    overlay: Mapping[str, Any],
) -> None:
    """Apply frozen recognition to 2.2.0 rows; ambiguity fails closed."""
    rows = {str(row.row_id): row for row in _legacy_leaf_rows(context.engine)}
    overlay_ids = {str(row_id) for row_id in overlay}
    if set(rows) != overlay_ids:
        raise ProducerInputError("composite_recognition_identity_mismatch")
    records = {int(record.record_id): record for record in context.records}
    vendors_by_record: dict[int, dict[str, str]] = {}
    for row_id in sorted(rows):
        frozen = overlay.get(row_id)
        if not isinstance(frozen, Mapping):
            raise ProducerInputError("composite_recognition_overlay_invalid")
        record_id = frozen.get("record_id")
        if (
            isinstance(record_id, bool)
            or not isinstance(record_id, int)
            or record_id not in records
            or int(rows[row_id].record_id) != record_id
        ):
            raise ProducerInputError("composite_recognition_identity_mismatch")
        row = rows[row_id]
        if str(getattr(row, "recognized_project_state", "") or "") not in {
            "user",
            "manual_override",
        }:
            row.recognized_project_id = str(frozen.get("project_id") or "")
            row.recognized_project_name = str(frozen.get("project_name") or "")
            row.recognized_project_state = str(frozen.get("project_state") or "")
        if str(getattr(row, "recognized_cost_code_state", "") or "") not in {
            "user",
            "manual_override",
        }:
            row.recognized_cost_code = str(frozen.get("cost_code") or "")
            row.recognized_cost_code_desc = str(
                frozen.get("cost_code_description") or ""
            )
            row.recognized_cost_code_state = str(frozen.get("cost_code_state") or "")
        vendor = {
            "recognized_vendor_id": str(frozen.get("vendor_id") or ""),
            "recognized_vendor_name": str(frozen.get("vendor_name") or ""),
            "recognized_vendor_state": str(frozen.get("vendor_state") or ""),
        }
        previous = vendors_by_record.setdefault(record_id, vendor)
        if previous != vendor:
            raise ProducerInputError("composite_vendor_recognition_ambiguous")
    for record_id, vendor in vendors_by_record.items():
        record = records[record_id]
        derived = dict(record.derived or {})
        if str(derived.get("recognized_vendor_state") or "") not in {
            "user",
            "manual_override",
        }:
            derived.update(vendor)
            record.derived = derived


def _materialize_frozen_recognition_for_presenters(context: Any) -> None:
    """Expose the frozen overlay to exact DB-backed 2.2.0 presenters.

    ``load_headless(copy_first=True)`` makes the database disposable. Updating
    that private copy keeps historical presenters on their real DAO path while
    ensuring they consume the approved 2.1.27 recognition result already
    applied to the in-memory records and split rows.
    """

    split_params = [
        (
            str(getattr(row, "recognized_project_id", "") or ""),
            str(getattr(row, "recognized_project_name", "") or ""),
            str(getattr(row, "recognized_project_state", "") or ""),
            str(getattr(row, "recognized_cost_code", "") or ""),
            str(getattr(row, "recognized_cost_code_desc", "") or ""),
            str(getattr(row, "recognized_cost_code_state", "") or ""),
            str(row.row_id),
        )
        for row in _legacy_leaf_rows(context.engine)
    ]
    record_params = []
    for record in context.records:
        record_key = str(record.record_key or "")
        if not record_key:
            raise ProducerInputError("composite_recognition_record_key_missing")
        derived = dict(record.derived or {})
        record_params.append(
            (
                str(derived.get("recognized_vendor_id") or ""),
                str(derived.get("recognized_vendor_name") or ""),
                str(derived.get("recognized_vendor_state") or ""),
                record_key,
            )
        )
    if not split_params or not record_params:
        raise ProducerInputError("composite_recognition_materialization_empty")
    with context.db.transaction() as connection:
        connection.executemany(
            """
            UPDATE split_rows
            SET recognized_project_id=?,
                recognized_project_name=?,
                recognized_project_state=?,
                recognized_cost_code=?,
                recognized_cost_code_desc=?,
                recognized_cost_code_state=?
            WHERE row_id=?
            """,
            split_params,
        )
        connection.executemany(
            """
            UPDATE flow_transactions
            SET recognized_vendor_id=?,
                recognized_vendor_name=?,
                recognized_vendor_state=?
            WHERE record_key=?
            """,
            record_params,
        )


def _records_for_project(context: Any, *, project_id: str) -> list[Any]:
    clean_project_id = str(project_id or "").strip()
    if not clean_project_id:
        raise ProducerInputError("legacy_runtime_project_id_missing")
    record_ids = {
        int(split.record_id)
        for split in _legacy_leaf_rows(context.engine)
        if not bool(getattr(split, "is_off_process", False))
        and str(getattr(split, "recognized_project_id", "") or "") == clean_project_id
    }
    return [record for record in context.records if int(record.record_id) in record_ids]


def _mapping(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    return {key: row[key] for key in row.keys()}


def _selected(row: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: row.get(field) for field in fields}


def _legacy_project_identity_by_token(context: Any) -> dict[str, str]:
    candidates: dict[str, set[str]] = {}
    rows = context.db.fetchall(
        "SELECT project_id,project_number,project_name FROM cloud_project_master "
        "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
        ("local",),
    )
    for raw in rows:
        row = _mapping(raw)
        project_id = str(row.get("project_id") or "").strip()
        if not project_id:
            continue
        for value in (
            row.get("project_id"),
            row.get("project_number"),
            row.get("project_name"),
        ):
            token = str(value or "").strip().casefold()
            if token:
                candidates.setdefault(token, set()).add(project_id)
    return {
        token: next(iter(project_ids))
        for token, project_ids in candidates.items()
        if len(project_ids) == 1
    }


def _recognized_contract_project_identities(context: Any) -> dict[str, str]:
    """Freeze contract project-token recognition in the 2.1.27 worker."""

    rows = context.db.fetchall(
        "SELECT DISTINCT project_id FROM cloud_contract_ledger "
        "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
        ("local",),
    )
    identities: dict[str, str] = {}
    for raw in rows:
        token = str(_mapping(raw).get("project_id") or "").strip()
        if not token:
            continue
        resolved = context.project_resolver.resolve_token(token)
        identities[token.casefold()] = str(getattr(resolved, "project_id", "") or token).strip()
    if not identities:
        raise ProducerInputError("contract_project_identities_empty")
    return identities


def _legacy_supplier_view_amount_cells(
    context: Any,
    *,
    project_id: str,
) -> list[dict[str, Any]]:
    """Read supplier rows from the exact 2.2.0 UI presenter."""

    grid_columns = importlib.import_module("costflow.views.grid_columns")
    presenter = importlib.import_module("costflow.views.presenter")
    project_map = importlib.import_module("costflow.project_map")
    rows = presenter.build_rows(
        _records_for_project(context, project_id=project_id),
        context.engine,
        context.cost_codes,
        view_mode=grid_columns.ViewMode.SUPPLIER,
        contracts_by_row=context.contracts_by_row,
        project_resolver=context.project_resolver,
        vendor_resolver=project_map.VendorResolver(context.vendors),
    )
    cells = [
        {
            "row_id": str(row.row_id),
            "metric": "split_amount",
            "value": row.cells.get("split_amount") or "",
        }
        for row in rows
        if not bool(dict(row.raw_cells).get("is_blank_add"))
    ]
    footer = presenter.build_footer_row(
        rows,
        grid_columns.visible_columns(grid_columns.ViewMode.SUPPLIER),
        grid_columns.ViewMode.SUPPLIER,
    )
    if footer is None:
        raise ProducerInputError("calculation_supplier_footer_missing")
    cells.append(
        {
            "row_id": str(footer.row_id),
            "metric": "split_amount",
            "value": footer.cells.get("split_amount") or "",
        }
    )
    return cells


def _canonical_presenter_amount(value: Any, *, error_code: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return format(Decimal(text.replace(",", "")), "f")
    except (ArithmeticError, ValueError) as exc:
        raise ProducerInputError(error_code) from exc


def _legacy_worker_presenter_amounts(
    context: Any,
    *,
    worker_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Read worker applied amounts from the exact 2.2.0 UI presenter."""

    grid_columns = importlib.import_module("costflow.views.grid_columns")
    presenter = importlib.import_module("costflow.views.presenter")
    rows = presenter.build_rows(
        context.records,
        context.engine,
        context.cost_codes,
        view_mode=grid_columns.ViewMode.WORKER_ROSTER,
        worker_roster=worker_rows,
    )
    amounts: dict[str, Any] = {}
    for row in rows:
        worker_id = str(dict(row.raw_cells).get("worker_id") or "")
        if not worker_id:
            continue
        if worker_id in amounts:
            raise ProducerInputError("calculation_worker_presenter_identity_duplicate")
        amounts[worker_id] = _canonical_presenter_amount(
            row.cells.get("wk_applied_amount"),
            error_code="calculation_worker_presenter_amount_invalid",
        )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in worker_rows:
        grouped.setdefault(
            str(row.get("worker_name") or "").strip().casefold(),
            [],
        ).append(row)
    expected: set[str] = set()
    for group in grouped.values():
        real = [
            row
            for row in group
            if str(row.get("labor_trade") or "").strip()
        ]
        visible = real if real else group[:1]
        expected.update(str(row.get("id") or "") for row in visible)
    if set(amounts) != expected:
        raise ProducerInputError("calculation_worker_presenter_coverage_incomplete")
    return amounts


def _legacy_supplier_recognition_inputs(
    context: Any,
    *,
    vendor_rows: Mapping[str, Mapping[str, Any]],
    to_float: Any,
) -> list[dict[str, Any]]:
    """Apply the exact 2.2.0 supplier grouping to current canonical leaves.

    The bound SQLite snapshot predates the complete-form Ramp refresh.  Its
    ``split_rows`` therefore cannot be the supplier fixture input after the
    canonical 3,620-row Ramp snapshot has been hydrated into the calculation
    engine.  This mirrors ``UnifiedAnalysisPresenter`` over those current
    engine leaves while retaining the frozen 2.1.27 recognition fields.
    """

    if not callable(to_float):
        raise ProducerInputError("legacy_supplier_amount_parser_invalid")
    project_ids = {
        str(row["project_id"] or "")
        for row in context.db.fetchall(
            "SELECT project_id FROM cloud_project_master "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
        if str(row["project_id"] or "")
    }
    if not project_ids:
        raise ProducerInputError("legacy_supplier_project_master_empty")
    records = {int(record.record_id): record for record in context.records}
    if len(records) != len(context.records):
        raise ProducerInputError("legacy_supplier_record_identity_duplicate")

    grouped: dict[str, list[tuple[Any, str, str]]] = {}
    for split in sorted(
        _legacy_leaf_rows(context.engine),
        key=lambda item: (int(item.record_id), int(item.sort_order), str(item.row_id)),
    ):
        project_id = str(split.recognized_project_id or "")
        project_state = str(split.recognized_project_state or "")
        if project_id not in project_ids or project_state not in {
            "confirmed",
            "suggested",
            "manual_override",
            "user",
        }:
            continue
        record = records.get(int(split.record_id))
        if record is None:
            raise ProducerInputError("legacy_supplier_record_identity_missing")
        derived = dict(record.derived or {})
        vendor_id = str(derived.get("recognized_vendor_id") or "")
        vendor_name = str(derived.get("recognized_vendor_name") or "")
        group_key = vendor_name.strip() or "(空收款单位)"
        grouped.setdefault(group_key, []).append((split, vendor_id, vendor_name))

    recognition_inputs = []
    for group_key, children in grouped.items():
        vendor_id = children[0][1]
        if not vendor_id:
            continue
        if vendor_id not in vendor_rows:
            raise ProducerInputError("legacy_vendor_recognition_master_missing")
        split_amount = round(
            sum(to_float(split.split_amount) for split, _vendor_id, _vendor_name in children),
            2,
        )
        recognition_inputs.append(
            {
                "record_identity": vendor_id,
                "amount": split_amount,
                "split_result": {
                    "vendor_id": vendor_id,
                    "vendor_name": "" if group_key == "(空收款单位)" else group_key,
                    "flow_count": len(children),
                    "split_amount": split_amount,
                },
                "revision": vendor_rows[vendor_id].get("revision"),
                "deleted": False,
            }
        )
    return recognition_inputs


def _legacy_fixture_records(
    context: Any,
    *,
    project_identity_by_token: Mapping[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Read each fixed fixture from the bound 2.2.0 DAO/presenter."""
    legacy_db = importlib.import_module("costflow.db")
    project_views = importlib.import_module("costflow.services.project_views")

    project_presented = project_views.ProjectInfoPresenter(context.db).build_view()
    project_rows = [
        {"row_key": str(row.row_key), "values": dict(row.values)} for row in project_presented.rows
    ]
    project_revisions = {
        str(row["project_id"]): row["revision"]
        for row in context.db.fetchall(
            "SELECT project_id,revision FROM cloud_project_master "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
    }
    profile_revisions = {
        str(row["project_id"]): row["revision"]
        for row in context.db.fetchall(
            "SELECT project_id,revision FROM cloud_project_profile "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
    }
    project_master_inputs = []
    project_area_inputs = []
    for row in project_rows:
        project_id = row["row_key"]
        values = row["values"]
        project_master_inputs.append(
            {
                "record_identity": project_id,
                "project": project_id,
                "split_result": {
                    "project_id": project_id,
                    "project_name": values.get("project_name") or "",
                    "is_sub_row": values.get("is_sub_row") or "",
                },
                "revision": project_revisions.get(project_id),
                "deleted": False,
            }
        )
        project_area_inputs.append(
            {
                "record_identity": project_id,
                "project": project_id,
                "split_result": {
                    "project_id": project_id,
                    **_selected(values, PROJECT_AREA_PARITY_FIELDS),
                },
                "revision": profile_revisions.get(project_id, 0),
                "deleted": False,
            }
        )

    code_inputs = []
    for raw in legacy_db.CostCodeDictDAO(context.db).list("local"):
        row = _mapping(raw)
        code = str(row.get("code") or "")
        code_inputs.append(
            {
                "record_identity": code,
                "cost_code": code,
                "split_result": _selected(
                    row,
                    (
                        "code",
                        "description",
                        "desc_zh",
                        "scope_en",
                        "scope_zh",
                        "level",
                        "sort_index",
                        "source",
                    ),
                ),
                "revision": row.get("revision"),
                "deleted": bool(row.get("is_deleted")),
            }
        )

    worker_source_rows = []
    worker_dao = legacy_db.WorkerRosterDAO(context.db)
    for raw in worker_dao.list("local"):
        row = _mapping(raw)
        row["recognized_name"] = str(worker_dao.recognized_name_of(row) or "")
        worker_source_rows.append(row)
    worker_amounts = _legacy_worker_presenter_amounts(
        context,
        worker_rows=worker_source_rows,
    )
    worker_inputs = []
    for row in worker_source_rows:
        worker_id = str(row.get("id") or "")
        if worker_id not in worker_amounts:
            continue
        worker_inputs.append(
            {
                "record_identity": worker_id,
                "cost_code": str(row.get("scope_cost_code") or ""),
                "paid_amount": worker_amounts[worker_id],
                "split_result": {
                    **_selected(
                        row,
                        (
                            "id",
                            "worker_name",
                            "labor_trade",
                            "day_rate",
                            "hour_rate",
                            "scope_cost_code",
                        ),
                    ),
                    "recognized_name": row["recognized_name"],
                },
                "revision": row.get("revision"),
                "deleted": bool(row.get("is_deleted")),
            }
        )

    vendor_rows = {
        str(row["vendor_id"]): _mapping(row)
        for row in context.db.fetchall(
            "SELECT vendor_id,vendor_name,scope_of_work,revision,is_deleted "
            "FROM cloud_vendor_master WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
    }
    vendor_inputs = [
        {
            "record_identity": vendor_id,
            "split_result": {
                "vendor_id": vendor_id,
                "vendor_name": row.get("vendor_name") or "",
                "scope_of_work": row.get("scope_of_work") or "",
            },
            "revision": row.get("revision"),
            "deleted": bool(row.get("is_deleted")),
        }
        for vendor_id, row in sorted(vendor_rows.items())
    ]

    recognition_inputs = _legacy_supplier_recognition_inputs(
        context,
        vendor_rows=vendor_rows,
        to_float=project_views._to_float,
    )

    project_identity_by_token = (
        _legacy_project_identity_by_token(context)
        if project_identity_by_token is None
        else {
            str(token).strip().casefold(): str(project_id or "").strip()
            for token, project_id in project_identity_by_token.items()
            if str(token).strip() and str(project_id or "").strip()
        }
    )
    if not project_identity_by_token:
        raise ProducerInputError("contract_project_identities_empty")
    contract_inputs = []
    contract_dao = legacy_db.ContractLedgerDAO(context.db)
    for raw_contract, raw_lines in contract_dao.list_with_lines("local"):
        contract = _mapping(raw_contract)
        contract_id = str(contract.get("id") or "")
        source_project_id = str(contract.get("project_id") or "").strip()
        stable_project_id = project_identity_by_token.get(
            source_project_id.casefold(),
            source_project_id,
        )
        project_identity_changed = stable_project_id != source_project_id
        lines = sorted(
            [
                {
                    **_selected(
                        _mapping(line),
                        (
                            "id",
                            "contract_id",
                            "project_id",
                            "scope_cost_code",
                            "split_amount",
                            "revision",
                        ),
                    ),
                    "project_id": stable_project_id,
                    "revision": int(_mapping(line).get("revision") or 0)
                    + int(project_identity_changed),
                }
                for line in raw_lines
            ],
            key=lambda row: str(row.get("id") or ""),
        )
        contract_inputs.append(
            {
                "record_identity": contract_id,
                "project": stable_project_id,
                "cost_code": sorted(str(line.get("scope_cost_code") or "") for line in lines),
                "amount": contract.get("contract_amount") or 0,
                "contract_attribution": [contract_id],
                "split_result": {
                    "contract": {
                        **_selected(
                            contract,
                            (
                                "id",
                                "project_id",
                                "contract_no",
                                "contract_name",
                                "vendor_id",
                                "vendor_name",
                                "contract_amount",
                                "signed_date",
                                "remark",
                                "contract_kind",
                                "contracting_method",
                                "award_status",
                                "attachment_url",
                                "preview_url",
                                "download_url",
                            ),
                        ),
                        "project_id": stable_project_id,
                    },
                    "lines": lines,
                },
                "revision": int(contract.get("revision") or 0)
                + int(project_identity_changed),
                "deleted": bool(contract.get("is_deleted")),
            }
        )

    off_process_paid_by_parent = _legacy_off_process_paid_by_parent(context.db)
    off_process_inputs = []
    for raw in legacy_db.OffProcessCostDAO(context.db).list("local"):
        row = _mapping(raw)
        identity = str(row.get("off_process_cost_id") or row.get("id") or "")
        off_process_inputs.append(
            {
                "record_identity": identity,
                "project": str(row.get("project_id") or row.get("project_name") or ""),
                "cost_code": str(row.get("cost_code") or ""),
                "amount": row.get("amount") or 0,
                "paid_amount": off_process_paid_by_parent.get(identity, Decimal()),
                "split_result": _selected(
                    row,
                    (
                        "project_name",
                        "cost_code",
                        "amount",
                        "cost_item",
                        "cost_desc",
                        "vendor_id",
                        "payee",
                        "pay_date",
                        "include_in_dynamic",
                        "project_id",
                    ),
                ),
                "revision": row.get("revision"),
                "deleted": bool(row.get("is_deleted")),
            }
        )

    return {
        "import.contract_ledger.v1": normalize_fixture_semantic_records(
            "import.contract_ledger.v1", contract_inputs
        ),
        "import.cost_code_dict.v1": normalize_fixture_semantic_records(
            "import.cost_code_dict.v1", code_inputs
        ),
        "import.off_process_cost.v1": normalize_fixture_semantic_records(
            "import.off_process_cost.v1", off_process_inputs, allow_empty=True
        ),
        "import.project_area.v1": normalize_fixture_semantic_records(
            "import.project_area.v1", project_area_inputs
        ),
        "import.project_master.v1": normalize_fixture_semantic_records(
            "import.project_master.v1", project_master_inputs
        ),
        "import.vendor_master.v1": normalize_fixture_semantic_records(
            "import.vendor_master.v1", vendor_inputs
        ),
        "import.worker_roster.v1": normalize_fixture_semantic_records(
            "import.worker_roster.v1", worker_inputs
        ),
        "recognition.vendor.v1": normalize_fixture_semantic_records(
            "recognition.vendor.v1", recognition_inputs
        ),
    }


def _legacy_project_budget_source(
    context: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read the tracked real budget bytes through the bound 2.2.0 DAO."""

    legacy_db = importlib.import_module("costflow.db")
    dao = legacy_db.ProjectBudgetVersionDAO(context.db)
    project_id = PROJECT_BUDGET_PARITY_PROJECT_ID
    versions = [dict(row) for row in dao.history_for_project("local", project_id)]
    tabs = []
    for row in dao.list_tabs("local"):
        if str(row["project_id"] or "") != project_id:
            continue
        tab = dict(row)
        revision_row = context.db.fetchone(
            "SELECT revision FROM cloud_project_budget_tabs "
            "WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0",
            ("local", project_id),
        )
        if revision_row is None:
            raise ProducerInputError("project_budget_parity_tab_revision_missing")
        tab["revision"] = revision_row["revision"]
        tabs.append(tab)
    if not versions:
        raise ProducerInputError("project_budget_parity_versions_empty")
    if len(tabs) != 1:
        raise ProducerInputError("project_budget_parity_tab_invalid")
    return versions, tabs


def _legacy_project_budget_view(context: Any) -> dict[str, Any]:
    """Read the tracked real budget through the bound 2.2.0 DAO."""

    versions, tabs = _legacy_project_budget_source(context)
    return normalize_project_budget_view(
        project_id=PROJECT_BUDGET_PARITY_PROJECT_ID,
        versions=versions,
        tabs=tabs,
    )


def _required_keys(
    value: Mapping[str, Any],
    fields: tuple[str, ...],
    *,
    error_code: str,
) -> None:
    if any(field not in value for field in fields):
        raise ProducerInputError(error_code)


def _legacy_project_budget_widget_oracle(
    context: Any,
    *,
    oracle_root: Path,
) -> dict[str, Any]:
    legacy_db = importlib.import_module("costflow.db")
    budget_sheet = importlib.import_module("costflow.views.budget_sheet")
    versions, tabs = _legacy_project_budget_source(context)
    parsed_versions: list[dict[str, Any]] = []
    for raw in versions:
        _required_keys(
            raw,
            (
                "project_id",
                "version_id",
                "imported_at",
                "imported_by",
                "budget_amount",
                "source_file_name",
                "source_sheet_name",
                "is_current",
                "revision",
            ),
            error_code="calculation_project_budget_widget_input_missing",
        )
        parsed = budget_sheet.parse_version_row(raw)
        if not isinstance(parsed, Mapping) or not str(
            parsed.get("version_id") or ""
        ).strip():
            raise ProducerInputError(
                "calculation_project_budget_widget_version_invalid"
            )
        parsed_versions.append(
            {
                **dict(parsed),
                "source_file_name": str(raw["source_file_name"] or ""),
                "source_sheet_name": str(raw["source_sheet_name"] or ""),
                "revision": int(raw["revision"]),
            }
        )
    current = [row for row in parsed_versions if bool(row.get("is_current"))]
    if len(current) != 1:
        raise ProducerInputError(
            "calculation_project_budget_widget_current_invalid"
        )
    current_version = current[0]
    clean_tabs = [dict(row) for row in tabs]
    payload = {
        "schema_version": "project_budget_widget.v1",
        "project_id": PROJECT_BUDGET_PARITY_PROJECT_ID,
        "project_ids": [PROJECT_BUDGET_PARITY_PROJECT_ID],
        "versions": parsed_versions,
        "tabs": clean_tabs,
        "current_version_id": str(current_version["version_id"]),
        "current_version": current_version,
        "summary": {
            "budget_amount": current_version["budget_amount"],
            "source_file_name": current_version["source_file_name"],
            "source_sheet_name": current_version["source_sheet_name"],
            "imported_at": current_version["imported_at"],
            "imported_by": current_version["imported_by"],
        },
    }
    return _widget_worker_receipt(
        payload,
        input_payloads={
            "project_budget_versions": versions,
            "project_budget_tabs": tabs,
        },
        module_receipts=[
            _bound_module_receipt(
                legacy_db,
                oracle_root=oracle_root,
                symbols=("ProjectBudgetVersionDAO",),
            ),
            _bound_module_receipt(
                budget_sheet,
                oracle_root=oracle_root,
                symbols=("parse_version_row",),
            ),
        ],
    )


def _serialize_timeline(timeline: Any) -> dict[str, Any]:
    for field in ("project_id", "months", "by_code", "code_total"):
        if not hasattr(timeline, field):
            raise ProducerInputError("calculation_payment_timeline_contract_invalid")
    months = timeline.months
    by_code = timeline.by_code
    code_total = timeline.code_total
    if (
        not isinstance(months, list)
        or not isinstance(by_code, Mapping)
        or not isinstance(code_total, Mapping)
    ):
        raise ProducerInputError("calculation_payment_timeline_contract_invalid")
    return {
        "project_id": str(timeline.project_id or ""),
        "months": list(months),
        "by_code": {
            str(code): dict(values)
            for code, values in sorted(by_code.items(), key=lambda item: str(item[0]))
        },
        "code_total": {
            str(code): value
            for code, value in sorted(
                code_total.items(), key=lambda item: str(item[0])
            )
        },
    }


def _legacy_off_process_paid_by_parent(db: Any) -> dict[str, Decimal]:
    """Read the later payment-child table only when the exact baseline has it."""

    if not _table_has_column(
        db,
        "cloud_off_process_payments",
        "off_process_cost_id",
    ):
        return {}
    paid_by_parent: dict[str, Decimal] = {}
    for raw_payment in db.fetchall(
        "SELECT off_process_cost_id,amount FROM cloud_off_process_payments "
        "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
        ("local",),
    ):
        payment = _mapping(raw_payment)
        parent_id = str(payment.get("off_process_cost_id") or "")
        if not parent_id:
            raise ProducerInputError("legacy_off_process_payment_parent_missing")
        paid_by_parent[parent_id] = (
            paid_by_parent.get(parent_id, Decimal())
            + Decimal(str(payment.get("amount") or 0))
        )
    return paid_by_parent


def _serialize_metric_column(column: Any) -> dict[str, Any]:
    fields = (
        "key",
        "label",
        "group_id",
        "editable",
        "width",
        "align",
        "dropdown",
        "multi_select",
        "is_amount",
        "is_percent",
        "no_footer_sum",
        "description",
        "field_key",
    )
    if any(not hasattr(column, field) for field in fields):
        raise ProducerInputError("calculation_metrics_column_contract_invalid")
    return {field: getattr(column, field) for field in fields}


def _serialize_metric_row(row: Any) -> dict[str, Any]:
    scalar_fields = (
        "row_id",
        "record_id",
        "level",
        "is_group",
        "background",
        "merge_group",
        "cost_code_level",
        "default_collapsed",
    )
    mapping_fields = (
        "cells",
        "raw_cells",
        "cell_backgrounds",
        "cell_fg",
        "tooltips",
        "span_overrides",
    )
    set_fields = (
        "editable_override",
        "readonly_override",
        "cell_bold",
        "shared_columns",
    )
    if any(
        not hasattr(row, field)
        for field in (*scalar_fields, *mapping_fields, *set_fields)
    ):
        raise ProducerInputError("calculation_metrics_row_contract_invalid")
    return {
        **{field: getattr(row, field) for field in scalar_fields},
        **{field: dict(getattr(row, field)) for field in mapping_fields},
        **{field: sorted(getattr(row, field)) for field in set_fields},
    }


def _serialize_metric_table(table: Any) -> dict[str, Any]:
    for field in ("columns", "rows", "group_labels", "mid_labels", "project_meta"):
        if not hasattr(table, field):
            raise ProducerInputError("calculation_metrics_table_contract_invalid")
    return {
        "columns": [_serialize_metric_column(column) for column in table.columns],
        "rows": [_serialize_metric_row(row) for row in table.rows],
        "group_labels": dict(table.group_labels),
        "mid_labels": {
            str(key): list(value) for key, value in table.mid_labels.items()
        },
        "project_meta": {
            str(key): dict(value) for key, value in table.project_meta.items()
        },
    }


def _display_text(value: Any) -> str:
    return "" if value is None else str(value)


def _display_contract_lines(
    *,
    scope_text: str,
    amount_text: str,
) -> dict[str, Any]:
    scope_lines = scope_text.splitlines() if scope_text else []
    amount_lines = amount_text.splitlines() if amount_text else []
    parsed_amounts: list[dict[str, Any]] = []
    for ordinal, line in enumerate(amount_lines, start=1):
        contract_amount, separator, paid_amount = line.partition("/")
        if not separator:
            raise ProducerInputError(
                "calculation_cost_code_contract_display_invalid"
            )
        parsed_amounts.append(
            {
                "ordinal": ordinal,
                "contract_amount": contract_amount.strip(),
                "paid_amount": paid_amount.strip(),
                "display": line,
            }
        )
    return {
        "scope_text": scope_text,
        "amount_text": amount_text,
        "scope_lines": scope_lines,
        "amount_lines": parsed_amounts,
    }


def _display_merge_identity(value: Any) -> str:
    text = str(value or "")
    return f"scope:{text[3:]}" if text.startswith("cc-") else text


def _cost_code_display_row_identity(row: Any) -> str:
    row_id = str(row.row_id or "")
    raw_cells = dict(row.raw_cells or {})
    if bool(row.is_group):
        code = str(raw_cells.get("cc_code") or "")
        if not code and row_id.startswith("cc-"):
            code = row_id[3:]
        if not code:
            raise ProducerInputError(
                "calculation_cost_code_display_identity_missing"
            )
        return f"scope:{code}"
    if not row_id:
        raise ProducerInputError(
            "calculation_cost_code_display_identity_missing"
        )
    parent_identity = _display_merge_identity(row.merge_group)
    if not parent_identity:
        raise ProducerInputError(
            "calculation_cost_code_display_identity_missing"
        )
    return f"detail:{parent_identity}:{row_id}"


def _cost_code_display_numeric_footer(
    footer: Any,
    columns: list[Any],
) -> dict[str, str]:
    cells = dict(footer.cells or {})
    out: dict[str, str] = {}
    for column in columns:
        if (
            not bool(column.is_amount)
            or bool(column.is_percent)
            or bool(column.no_footer_sum)
        ):
            continue
        value = _display_text(cells.get(column.key, "")).strip()
        if not value:
            continue
        if "/" in value:
            raise ProducerInputError(
                "calculation_cost_code_footer_numeric_invalid"
            )
        try:
            amount = Decimal(value.replace(",", ""))
        except (ArithmeticError, ValueError) as exc:
            raise ProducerInputError(
                "calculation_cost_code_footer_numeric_invalid"
            ) from exc
        out[str(column.key)] = format(amount, "f")
    if "subject_contract_amount" not in out:
        raise ProducerInputError(
            "calculation_cost_code_contract_footer_missing"
        )
    return out


def _serialize_cost_code_display(
    rows: list[Any],
    columns: list[Any],
    footer: Any,
) -> dict[str, Any]:
    if not rows or not columns or footer is None:
        raise ProducerInputError("calculation_cost_code_display_empty")
    column_payload = [_serialize_metric_column(column) for column in columns]
    column_keys = [str(column.key) for column in columns]
    if len(column_keys) != len(set(column_keys)):
        raise ProducerInputError(
            "calculation_cost_code_display_column_duplicate"
        )
    group_stack: dict[int, str] = {}
    serialized_rows: list[dict[str, Any]] = []
    for ordinal, row in enumerate(rows):
        if any(
            not hasattr(row, field)
            for field in (
                "row_id",
                "record_id",
                "level",
                "is_group",
                "merge_group",
                "cost_code_level",
                "default_collapsed",
                "cells",
                "raw_cells",
                "shared_columns",
                "span_overrides",
            )
        ):
            raise ProducerInputError(
                "calculation_cost_code_display_row_contract_invalid"
            )
        identity = _cost_code_display_row_identity(row)
        level = int(row.cost_code_level or 0)
        if bool(row.is_group):
            lower_levels = [
                known_level
                for known_level in group_stack
                if known_level < level
            ]
            parent_identity = (
                group_stack[max(lower_levels)] if lower_levels else ""
            )
            group_stack = {
                known_level: known_identity
                for known_level, known_identity in group_stack.items()
                if known_level < level
            }
            if level:
                group_stack[level] = identity
        else:
            parent_identity = _display_merge_identity(row.merge_group)
        cells = {
            key: _display_text(dict(row.cells or {}).get(key, ""))
            for key in column_keys
        }
        serialized_rows.append(
            {
                "display_ordinal": ordinal,
                "identity": identity,
                "parent_identity": parent_identity,
                "source_row_id": str(row.row_id or ""),
                "record_id": int(row.record_id),
                "level": int(row.level),
                "is_group": bool(row.is_group),
                "merge_identity": _display_merge_identity(row.merge_group),
                "cost_code_level": level,
                "default_collapsed": bool(row.default_collapsed),
                "shared_columns": sorted(
                    str(key)
                    for key in set(row.shared_columns or ())
                    if str(key) in column_keys
                ),
                "span_overrides": {
                    str(key): str(value)
                    for key, value in sorted(
                        dict(row.span_overrides or {}).items()
                    )
                    if str(key) in column_keys
                },
                "cells": cells,
                "contract_display": _display_contract_lines(
                    scope_text=cells["subject_contract_names"],
                    amount_text=cells["subject_contract_amount"],
                ),
            }
        )
    footer_cells = {
        key: _display_text(dict(footer.cells or {}).get(key, ""))
        for key in column_keys
    }
    nonnumeric_fields = [
        str(column.key) for column in columns if not bool(column.is_amount)
    ]
    return {
        "schema_version": "costflow.cost_code_display_oracle.v1",
        "columns": column_payload,
        "column_keys": column_keys,
        "rows": serialized_rows,
        "footer": {
            "identity": "__totals__",
            "cells": footer_cells,
            "numeric_cells": _cost_code_display_numeric_footer(
                footer,
                columns,
            ),
        },
        "legacy_numeric_oracle_omissions": {
            "nonnumeric_display_fields": nonnumeric_fields,
            "structured_display_fields": ["subject_contract_amount"],
            "hierarchy_fields": [
                "display_ordinal",
                "identity",
                "parent_identity",
                "source_row_id",
                "record_id",
                "level",
                "is_group",
                "merge_identity",
                "cost_code_level",
                "default_collapsed",
                "shared_columns",
                "span_overrides",
            ],
        },
    }


def _legacy_cost_code_display_oracle(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
) -> dict[str, Any]:
    """Capture the full rows that exact 2.2.0 built before numeric filtering."""

    grid_columns = importlib.import_module("costflow.views.grid_columns")
    presenter = importlib.import_module("costflow.views.presenter")
    records = _records_for_project(context, project_id=project_id)
    rows = presenter.build_rows(
        records,
        context.engine,
        context.cost_codes,
        view_mode=grid_columns.ViewMode.COST_CODE,
        contracts_by_row=context.contracts_by_row,
        project_resolver=context.project_resolver,
    )
    columns = grid_columns.visible_columns(grid_columns.ViewMode.COST_CODE)
    footer = presenter.build_footer_row(
        rows,
        columns,
        grid_columns.ViewMode.COST_CODE,
    )
    payload = _serialize_cost_code_display(rows, columns, footer)
    split_inputs = [
        {
            "row_id": str(row.row_id or ""),
            "record_id": int(row.record_id),
            "level": int(row.level),
            "sort_order": int(row.sort_order),
            "recognized_project_id": str(
                getattr(row, "recognized_project_id", "") or ""
            ),
            "recognized_cost_code": str(
                getattr(row, "recognized_cost_code", "") or ""
            ),
            "split_amount": str(getattr(row, "split_amount", "") or ""),
        }
        for row in sorted(
            context.engine.all_rows.values(),
            key=lambda item: (
                int(item.record_id),
                int(item.sort_order),
                str(item.row_id),
            ),
        )
    ]
    cost_code_inputs = [
        {
            "code": str(entry.code or ""),
            "description": str(entry.description or ""),
            "desc_zh": str(entry.desc_zh or ""),
            "level": int(entry.level or 0),
        }
        for entry in context.cost_codes.ordered
    ]
    return _cost_code_display_worker_receipt(
        payload,
        input_payloads={
            "project_id": project_id,
            "record_keys": [
                str(record.record_key or "")
                for record in sorted(
                    records,
                    key=lambda item: (
                        int(item.record_id),
                        str(item.record_key or ""),
                    ),
                )
            ],
            "split_rows": split_inputs,
            "contracts_by_row": {
                str(key): dict(value)
                for key, value in sorted(context.contracts_by_row.items())
            },
            "cost_codes": cost_code_inputs,
        },
        module_receipts=[
            _bound_module_receipt(
                grid_columns,
                oracle_root=oracle_root,
                symbols=("ViewMode", "visible_columns"),
            ),
            _bound_module_receipt(
                presenter,
                oracle_root=oracle_root,
                symbols=("build_rows", "build_footer_row"),
            ),
        ],
    )


def _legacy_project_row(context: Any, project_id: str) -> dict[str, Any]:
    rows = context.db.fetchall(
        "SELECT project_id,project_name FROM cloud_project_master "
        "WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0",
        ("local", project_id),
    )
    if len(rows) != 1:
        raise ProducerInputError("calculation_widget_project_input_missing")
    row = _mapping(rows[0])
    _required_keys(
        row,
        ("project_id", "project_name"),
        error_code="calculation_widget_project_input_missing",
    )
    if str(row["project_id"] or "") != project_id:
        raise ProducerInputError("calculation_widget_project_identity_mismatch")
    return row


def _legacy_project_budgets_by_code(
    context: Any,
    *,
    project_id: str,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Adapt the exact 2.2.0 budget-workbook bytes for its pure presenter."""

    legacy_db = importlib.import_module("costflow.db")
    workbook = importlib.import_module("costflow.services.project_budget_workbook")
    code_utils = importlib.import_module("costflow.services.cost_code_utils")
    version = legacy_db.ProjectBudgetVersionDAO(context.db).current_for_project(
        "local",
        project_id,
    )
    if version is None:
        raise ProducerInputError("calculation_widget_current_budget_missing")
    raw_version = _mapping(version)
    _required_keys(
        raw_version,
        (
            "version_id",
            "snapshot_json",
            "recognized_json",
            "column_label_map_json",
            "summary_row_manual",
            "summary_row_index",
            "budget_amount",
        ),
        error_code="calculation_widget_current_budget_input_incomplete",
    )
    try:
        grid = json.loads(raw_version["snapshot_json"] or "{}")
        recognized = json.loads(raw_version["recognized_json"] or "{}")
        label_map = json.loads(raw_version["column_label_map_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ProducerInputError(
            "calculation_widget_current_budget_json_invalid"
        ) from exc
    if (
        not isinstance(grid, Mapping)
        or not isinstance(recognized, Mapping)
        or not isinstance(label_map, Mapping)
    ):
        raise ProducerInputError("calculation_widget_current_budget_json_invalid")
    values = grid.get("values")
    if not isinstance(values, list) or not values or not recognized:
        raise ProducerInputError("calculation_widget_current_budget_rows_missing")
    field_indexes = workbook.field_index_map(dict(label_map))
    if not isinstance(field_indexes, Mapping) or not field_indexes:
        raise ProducerInputError(
            "calculation_widget_current_budget_field_map_missing"
        )

    def cell(row_index: int, field: str) -> Any:
        column_index = field_indexes.get(field)
        if column_index is None or not 0 <= row_index < len(values):
            return ""
        row = values[row_index]
        if not isinstance(row, list) or not 0 <= int(column_index) < len(row):
            return ""
        return row[int(column_index)]

    summary_manual = bool(raw_version["summary_row_manual"])
    try:
        summary_index = int(raw_version["summary_row_index"])
    except (TypeError, ValueError) as exc:
        raise ProducerInputError(
            "calculation_widget_current_budget_summary_invalid"
        ) from exc
    out: dict[str, list[dict[str, Any]]] = {}
    current_bare = ""
    current_rolled = False
    current_explicit = ""
    for raw_index, raw_recognition in sorted(
        recognized.items(),
        key=lambda item: (
            int(item[0]) if str(item[0]).lstrip("-").isdigit() else -1
        ),
    ):
        if not str(raw_index).lstrip("-").isdigit():
            raise ProducerInputError(
                "calculation_widget_budget_recognition_row_invalid"
            )
        row_index = int(raw_index)
        if summary_manual and 0 <= summary_index < row_index:
            continue
        if not isinstance(raw_recognition, Mapping):
            raise ProducerInputError(
                "calculation_widget_budget_recognition_invalid"
            )
        combined = str(raw_recognition.get("cost_code") or "")
        if not combined:
            continue
        entity = context.cost_codes.get(combined)
        bare = str(entity.code if entity is not None else combined)
        raw_code = str(cell(row_index, "cost_code") or "").strip()
        if raw_code:
            token = raw_code.split()[0] if raw_code.split() else ""
            explicit = code_utils.normalise_cost_code(token)
            current_bare = bare
            current_rolled = bool(explicit) and explicit != bare
            current_explicit = explicit
            is_rolled = current_rolled
            row_explicit = explicit
        else:
            is_rolled = current_rolled if current_bare == bare else False
            row_explicit = current_explicit if current_bare == bare else ""
        out.setdefault(bare, []).append(
            {
                "item": str(cell(row_index, "item") or ""),
                "description": str(cell(row_index, "description") or ""),
                "quantity": cell(row_index, "quantity"),
                "unit": str(cell(row_index, "unit") or ""),
                "unit_price": cell(row_index, "unit_price"),
                "budget": cell(row_index, "budget"),
                "remark": str(cell(row_index, "remark") or ""),
                "project_id": project_id,
                "is_breakdown": not bool(raw_code),
                "is_rolled": is_rolled,
                "explicit": row_explicit,
            }
        )
    if not out:
        raise ProducerInputError("calculation_widget_project_budget_codes_missing")
    return out, {
        "version": raw_version,
        "parsed_snapshot": dict(grid),
        "parsed_recognition": dict(recognized),
        "parsed_label_map": dict(label_map),
    }


def _legacy_analysis_overrides(
    context: Any,
    *,
    project_id: str,
) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
    legacy_db = importlib.import_module("costflow.db")
    override_service = importlib.import_module(
        "costflow.services.cost_code_override_service"
    )
    raw_legacy = legacy_db.SettingsDAO(context.db).get("analysis_overrides")
    try:
        legacy_values = json.loads(raw_legacy) if raw_legacy else {}
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ProducerInputError(
            "calculation_widget_analysis_overrides_invalid"
        ) from exc
    if not isinstance(legacy_values, Mapping):
        raise ProducerInputError("calculation_widget_analysis_overrides_invalid")
    merged = {
        str(key): {
            str(field): str(value or "")
            for field, value in raw_value.items()
        }
        for key, raw_value in legacy_values.items()
        if isinstance(raw_value, Mapping)
    }
    field_map = getattr(override_service, "_LEGACY_FIELD_MAP", None)
    if not isinstance(field_map, Mapping) or not field_map:
        raise ProducerInputError(
            "calculation_widget_override_field_map_missing"
        )
    reverse_map = {str(value): str(key) for key, value in field_map.items()}
    current = legacy_db.CostCodeOverrideDAO(context.db).by_code(
        "local",
        project_id,
    )
    if not isinstance(current, Mapping):
        raise ProducerInputError("calculation_widget_override_rows_invalid")
    for code, fields in current.items():
        if not isinstance(fields, Mapping):
            raise ProducerInputError("calculation_widget_override_rows_invalid")
        target = merged.setdefault(f"cc-{code}", {})
        for field_key, value in fields.items():
            target[reverse_map.get(str(field_key), str(field_key))] = str(
                value or ""
            )
    return merged, {
        "legacy_blob": raw_legacy or "",
        "current_rows": dict(current),
        "field_map": dict(field_map),
    }


def _legacy_subject_amounts(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
    project_row: Mapping[str, Any],
) -> tuple[
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any],
    list[dict[str, Any]],
    list[tuple[Any, Any]],
]:
    dynamic_cost = importlib.import_module("costflow.dynamic_cost")
    legacy_db = importlib.import_module("costflow.db")
    off_process = importlib.import_module("costflow.services.off_process_cost")
    presenter = importlib.import_module("costflow.views.presenter")
    workbook = importlib.import_module("costflow.services.project_budget_workbook")
    code_utils = importlib.import_module("costflow.services.cost_code_utils")
    override_service = importlib.import_module(
        "costflow.services.cost_code_override_service"
    )

    records = _records_for_project(context, project_id=project_id)
    if not records:
        raise ProducerInputError("calculation_widget_project_records_missing")
    flat: list[tuple[Any, Any]] = []
    for record in records:
        if not dynamic_cost.record_in_dynamic(record):
            continue
        rows = context.engine.rows_by_record.get(int(record.record_id))
        if rows is None:
            rows = context.engine.auto_split(record)
        for split in rows:
            if (
                str(getattr(split, "recognized_project_id", "") or "")
                == project_id
            ):
                flat.append((record, split))

    off_rows = [
        _mapping(row)
        for row in legacy_db.OffProcessCostDAO(context.db).list("local")
    ]
    active_off_rows = [
        row
        for row in off_rows
        if str(row.get("project_id") or "") == project_id
        and off_process.normalised_in_dynamic(row.get("include_in_dynamic"))
        == "是"
    ]
    off_records, off_splits = off_process.build_off_process_synthetics(
        active_off_rows
    )
    flat.extend(zip(off_records, off_splits, strict=True))
    if not flat:
        raise ProducerInputError("calculation_widget_project_leaf_rows_missing")
    row_ids = {
        str(getattr(split, "row_id", "") or "") for _record, split in flat
    }
    contracts = {
        str(row_id): dict(contract)
        for row_id, contract in context.contracts_by_row.items()
        if str(row_id) in row_ids and isinstance(contract, Mapping)
    }
    project_budgets, project_budget_inputs = _legacy_project_budgets_by_code(
        context,
        project_id=project_id,
    )
    budget_rows = context.db.fetchall("SELECT * FROM budgets")
    budgets = {
        (str(row["project_key"] or "*"), str(row["cost_code"] or "")): _mapping(
            row
        )
        for row in budget_rows
        if row["cost_code"]
    }
    overrides, override_inputs = _legacy_analysis_overrides(
        context,
        project_id=project_id,
    )
    contract_index = getattr(context.engine, "contract_index", None)
    if contract_index is None or not callable(
        getattr(contract_index, "commitment_for_project", None)
    ):
        raise ProducerInputError("calculation_widget_contract_index_missing")
    project_name = str(project_row.get("project_name") or "").strip()
    if not project_name:
        raise ProducerInputError("calculation_widget_project_name_missing")
    commitment = contract_index.commitment_for_project(project_name)
    if not isinstance(commitment, Mapping):
        raise ProducerInputError("calculation_widget_commitment_input_invalid")
    presenter.set_contract_match_context(
        {},
        set(),
        {},
        commitment_by_code=dict(commitment),
        dicts_by_code={},
    )
    try:
        amounts = presenter.subject_amounts_by_code(
            flat,
            context.cost_codes,
            contracts,
            project_budgets,
            budgets,
            overrides,
        )
    finally:
        presenter.set_contract_match_context()
    if not isinstance(amounts, Mapping) or not amounts:
        raise ProducerInputError("calculation_widget_subject_amounts_missing")
    normalized_amounts = {
        str(code): dict(value)
        for code, value in amounts.items()
        if isinstance(value, Mapping)
    }
    if len(normalized_amounts) != len(amounts):
        raise ProducerInputError("calculation_widget_subject_amounts_invalid")
    inputs = {
        "project_records": [
            {
                "record_key": str(record.record_key or ""),
                "record_id": int(record.record_id),
            }
            for record in records
        ],
        "project_splits": [
            {
                "row_id": str(getattr(split, "row_id", "") or ""),
                "record_id": int(split.record_id),
                "cost_code": str(
                    getattr(split, "recognized_cost_code", "")
                    or getattr(split, "cost_code", "")
                    or ""
                ),
                "amount": str(getattr(split, "split_amount", "")),
            }
            for _record, split in flat
        ],
        "off_process_rows": active_off_rows,
        "contracts_by_row": contracts,
        "project_budgets": project_budget_inputs,
        "legacy_budgets": [_mapping(row) for row in budget_rows],
        "analysis_overrides": override_inputs,
        "commitment_by_code": dict(commitment),
    }
    module_receipts = [
        _bound_module_receipt(
            dynamic_cost,
            oracle_root=oracle_root,
            symbols=("record_in_dynamic",),
        ),
        _bound_module_receipt(
            legacy_db,
            oracle_root=oracle_root,
            symbols=(
                "OffProcessCostDAO",
                "ProjectBudgetVersionDAO",
                "SettingsDAO",
                "CostCodeOverrideDAO",
            ),
        ),
        _bound_module_receipt(
            off_process,
            oracle_root=oracle_root,
            symbols=(
                "normalised_in_dynamic",
                "build_off_process_synthetics",
            ),
        ),
        _bound_module_receipt(
            presenter,
            oracle_root=oracle_root,
            symbols=("set_contract_match_context", "subject_amounts_by_code"),
        ),
        _bound_module_receipt(
            workbook,
            oracle_root=oracle_root,
            symbols=("field_index_map",),
        ),
        _bound_module_receipt(
            code_utils,
            oracle_root=oracle_root,
            symbols=("normalise_cost_code",),
        ),
        _bound_module_receipt(
            override_service,
            oracle_root=oracle_root,
            symbols=("CostCodeOverrideService",),
        ),
    ]
    return (
        normalized_amounts,
        active_off_rows,
        inputs,
        module_receipts,
        flat,
    )


def _legacy_timelines(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
    off_process_rows: list[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Execute the exact 2.2.0 payment timeline builder over bound inputs."""

    timeline_module = importlib.import_module(
        "costflow.services.payment_timeline"
    )
    record_keys_by_id = {
        int(record.record_id): str(record.record_key or "")
        for record in context.records
    }
    split_rows = [
        {
            "row_id": str(row.row_id or ""),
            "parent_row_id": str(row.parent_row_id or "") or None,
            "recognized_cost_code": str(
                getattr(row, "recognized_cost_code", "")
                or getattr(row, "cost_code", "")
                or ""
            ),
            "recognized_project_id": str(
                getattr(row, "recognized_project_id", "") or ""
            ),
            "split_amount": float(getattr(row, "split_amount", 0.0) or 0.0),
            "record_key": record_keys_by_id.get(int(row.record_id), ""),
        }
        for row in sorted(
            context.engine.all_rows.values(),
            key=lambda item: (
                int(item.record_id),
                int(item.sort_order),
                str(item.row_id),
            ),
        )
        if not bool(getattr(row, "is_off_process", False))
    ]
    if not split_rows or any(not row["record_key"] for row in split_rows):
        raise ProducerInputError("calculation_payment_timeline_leaves_missing")

    class _TimelineDatabaseAdapter:
        def __init__(self, base: Any, rows: list[dict[str, Any]]) -> None:
            self._base = base
            self._rows = rows

        def fetchall(self, sql: str, params: Any = ()) -> Any:
            normalized = " ".join(str(sql).lower().split())
            if (
                normalized.startswith(
                    "select row_id, parent_row_id, recognized_cost_code, "
                    "recognized_project_id, split_amount, record_key from split_rows"
                )
                and "coalesce(is_deleted,0)=0" in normalized
            ):
                if params:
                    raise ProducerInputError(
                        "calculation_payment_timeline_split_query_invalid"
                    )
                return [dict(row) for row in self._rows]
            return self._base.fetchall(sql, params)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._base, name)

    off_process_inputs = [
        {
            "pid": str(row.get("project_id") or ""),
            "code": str(row.get("cost_code") or ""),
            "amount": row.get("amount"),
            "pay_date": str(row.get("pay_date") or ""),
        }
        for row in off_process_rows
    ]
    timeline_db = _TimelineDatabaseAdapter(context.db, split_rows)
    timelines: dict[str, dict[str, Any]] = {}
    for granularity in ("month", "week", "half_month", "quarter"):
        built = timeline_module.aggregate_monthly_payments(
            timeline_db,
            project_ids={project_id},
            granularity=granularity,
            off_process_rows=off_process_inputs,
        )
        if set(built) != {project_id}:
            raise ProducerInputError(
                "calculation_payment_timeline_project_missing"
            )
        timelines[granularity] = _serialize_timeline(built[project_id])
    return timelines, {
        "split_rows": split_rows,
        "off_process_rows": off_process_inputs,
        "module_receipts": [
            _bound_module_receipt(
                timeline_module,
                oracle_root=oracle_root,
                symbols=(
                    "MonthlyPaymentTimeline",
                    "aggregate_monthly_payments",
                ),
            ),
        ],
    }


def _legacy_cost_summary_values(
    context: Any,
    *,
    project_id: str,
) -> dict[str, Any]:
    project_views = importlib.import_module("costflow.services.project_views")
    view = project_views.CostSummaryPresenter(context.db)._build_view_uncached(
        project_views.CostSummaryFilter(project_ids=frozenset({project_id})),
        user_id="local",
        include_unconfirmed=False,
    )
    rows = [
        row
        for row in getattr(view, "confirmed_rows", ())
        if str(getattr(row, "row_key", "") or "") == project_id
    ]
    if len(rows) != 1:
        raise ProducerInputError(
            "calculation_widget_cost_summary_project_missing"
        )
    values = dict(getattr(rows[0], "values", {}) or {})
    _required_keys(
        values,
        (
            "summary_project_id",
            "summary_incurred_cost",
            "summary_budget_amount",
        ),
        error_code="calculation_widget_cost_summary_input_incomplete",
    )
    return values


def _legacy_payment_widget_oracle(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
    project_row: Mapping[str, Any],
    subject_amounts: Mapping[str, Mapping[str, Any]],
    subject_inputs: Mapping[str, Any],
    subject_modules: list[dict[str, Any]],
    off_process_rows: list[Mapping[str, Any]],
) -> dict[str, Any]:
    legacy_db = importlib.import_module("costflow.db")
    project_views = importlib.import_module("costflow.services.project_views")
    timelines, timeline_receipt = _legacy_timelines(
        context,
        oracle_root=oracle_root,
        project_id=project_id,
        off_process_rows=off_process_rows,
    )
    entries = list(getattr(context.cost_codes, "ordered", ()) or ())
    if not entries:
        raise ProducerInputError("calculation_widget_cost_code_dict_missing")
    all_codes: list[str] = []
    desc_by_code: dict[str, str] = {}
    combined_by_code: dict[str, str] = {}
    for entry in entries:
        code = str(getattr(entry, "code", "") or "")
        if not code:
            continue
        all_codes.append(code)
        desc_by_code[code] = str(
            getattr(entry, "desc_zh", "") or getattr(entry, "description", "") or ""
        )
        combined_by_code[code] = str(getattr(entry, "combined", "") or code)
    if not all_codes:
        raise ProducerInputError("calculation_widget_cost_code_dict_missing")
    current_budget = legacy_db.ProjectBudgetVersionDAO(context.db).current_for_project(
        "local", project_id
    )
    if current_budget is None or "budget_amount" not in current_budget.keys():
        raise ProducerInputError("calculation_widget_current_budget_missing")
    budget_amount = current_budget["budget_amount"]
    if budget_amount is None:
        raise ProducerInputError("calculation_widget_current_budget_amount_missing")
    cost_summary = _legacy_cost_summary_values(
        context,
        project_id=project_id,
    )
    incurred = cost_summary["summary_incurred_cost"]
    if incurred is None:
        raise ProducerInputError("calculation_widget_incurred_total_missing")
    authoritative_incurred = approved_money_aggregate(
        value.get("incurred") for value in subject_amounts.values() if isinstance(value, Mapping)
    )
    if authoritative_incurred != PAYMENT_D221_023_APPROVED_TOTAL:
        raise ProducerInputError("payment_d221_023_authoritative_total_mismatch")
    payload = {
        "schema_version": "payment_widget.v1",
        "granularity": "month",
        "timelines": {project_id: timelines["month"]},
        "timelines_by_granularity": timelines,
        "desc_by_code": desc_by_code,
        "project_names": {project_id: str(project_row["project_name"] or project_id)},
        "amounts_by_project": {
            project_id: {str(code): dict(value) for code, value in subject_amounts.items()}
        },
        "combined_by_code": combined_by_code,
        "all_codes": all_codes,
        "budget_total_by_project": {project_id: round(float(budget_amount), 2)},
        "incurred_total_by_project": {project_id: float(authoritative_incurred)},
    }
    payload, payment_override_receipt = _apply_payment_d221_023_override(
        payload,
        project_id=project_id,
    )
    return _widget_worker_receipt(
        payload,
        input_payloads={
            **dict(subject_inputs),
            "payment_d221_023_approved_override": payment_override_receipt,
            "payment_timeline_split_rows": timeline_receipt["split_rows"],
            "payment_timeline_off_process_rows": timeline_receipt["off_process_rows"],
            "cost_code_dictionary": [
                {
                    "code": code,
                    "desc": desc_by_code[code],
                    "combined": combined_by_code[code],
                }
                for code in all_codes
            ],
            "project_master": dict(project_row),
            "cost_summary": cost_summary,
            "current_budget": _mapping(current_budget),
        },
        module_receipts=[
            *subject_modules,
            *timeline_receipt["module_receipts"],
            _bound_module_receipt(
                legacy_db,
                oracle_root=oracle_root,
                symbols=("ProjectBudgetVersionDAO",),
            ),
            _bound_module_receipt(
                project_views,
                oracle_root=oracle_root,
                symbols=("CostSummaryPresenter", "CostSummaryFilter"),
            ),
        ],
    )


def _apply_payment_d221_023_override(
    payload: Mapping[str, Any],
    *,
    project_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind the approved D221-023 total after the exact legacy widget result."""

    totals = payload.get("incurred_total_by_project")
    if not isinstance(totals, Mapping) or project_id not in totals:
        raise ProducerInputError("payment_d221_023_legacy_total_missing")
    input_total = approved_money_aggregate([totals[project_id]])
    if input_total not in (
        PAYMENT_D221_023_REJECTED_LEGACY_TOTAL,
        Decimal("5378693.74"),
        PAYMENT_D221_023_APPROVED_TOTAL,
    ):
        raise ProducerInputError("payment_d221_023_legacy_total_mismatch")
    approved = dict(payload)
    approved_totals = dict(totals)
    if input_total != PAYMENT_D221_023_APPROVED_TOTAL:
        approved_totals[project_id] = float(PAYMENT_D221_023_APPROVED_TOTAL)
    approved["incurred_total_by_project"] = approved_totals
    receipt = {
        "approval_id": PAYMENT_D221_023_APPROVAL_ID,
        "classification": "APPROVED_2_2_2_OVERRIDE",
        "aggregation_rule": "DECIMAL_SUM_THEN_ROUND_HALF_UP_2DP",
        "detail_surfaces_equal": True,
        "rejected_legacy_total": format(
            PAYMENT_D221_023_REJECTED_LEGACY_TOTAL,
            "f",
        ),
        "approved_total": format(PAYMENT_D221_023_APPROVED_TOTAL, "f"),
        "input_hash": canonical_hash(payload),
        "output_hash": canonical_hash(approved),
    }
    return approved, receipt


def _legacy_project_info(
    context: Any,
    *,
    project_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    project_views = importlib.import_module("costflow.services.project_views")
    view = project_views.ProjectInfoPresenter(context.db).build_view()
    rows = [
        row
        for row in getattr(view, "rows", ())
        if str(getattr(row, "row_key", "") or "") == project_id
    ]
    if len(rows) != 1:
        raise ProducerInputError("calculation_metrics_project_info_missing")
    values = dict(getattr(rows[0], "values", {}) or {})
    _required_keys(
        values,
        (
            "project_id",
            "project_name",
            "project_type",
            "project_cost_owner",
            "building_area",
            "living_area",
            "garage_area",
            "exterior_wall_area",
            "roof_area",
        ),
        error_code="calculation_metrics_project_info_incomplete",
    )
    return values, {
        "presented_row_key": str(rows[0].row_key),
        "values": values,
    }


def _contract_value(row: Any, key: str, default: Any = "") -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _legacy_metric_contract_inputs(
    context: Any,
    *,
    project_id: str,
    names_by_project: Mapping[str, str],
) -> list[dict[str, Any]]:
    legacy_db = importlib.import_module("costflow.db")
    indicator_views = importlib.import_module(
        "costflow.services.indicator_views"
    )
    presenter = importlib.import_module("costflow.views.presenter")
    name_to_pid: dict[str, str] = {}
    for pid, name in names_by_project.items():
        normalized = indicator_views._norm_name(name)
        if normalized:
            name_to_pid.setdefault(normalized, pid)
    known_project_ids = set(names_by_project)

    def resolve(value: Any) -> str:
        return indicator_views.resolve_project_key(
            value,
            name_to_pid,
            known_project_ids,
        )

    contracts: list[dict[str, Any]] = []
    for contract, lines in legacy_db.ContractLedgerDAO(
        context.db
    ).list_with_lines("local"):
        project_ids = [
            resolve(value) for value in presenter.contract_project_ids(contract)
        ]
        fallback = project_ids[0] if project_ids else ""
        adjusted_lines = [
            {
                "code": str(
                    _contract_value(line, "scope_cost_code") or ""
                ),
                "amount": _contract_value(line, "split_amount", None),
                "project_id": (
                    resolve(_contract_value(line, "project_id") or "")
                    or fallback
                ),
            }
            for line in lines
        ]
        item = {
            "id": str(contract["id"]),
            "name": str(
                _contract_value(contract, "contract_name") or ""
            ),
            "vendor_name": str(
                _contract_value(contract, "vendor_name") or ""
            ),
            "signed_date": str(
                _contract_value(contract, "signed_date") or ""
            ),
            "remark": str(_contract_value(contract, "remark") or ""),
            "amount": _contract_value(contract, "contract_amount", None),
            "fallback_project_id": fallback,
            "lines": adjusted_lines,
        }
        if fallback == project_id or any(
            str(line.get("project_id") or "") == project_id
            for line in adjusted_lines
        ):
            contracts.append(item)
    return contracts


def _legacy_metrics_widget_oracle(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
    project_row: Mapping[str, Any],
    subject_amounts: Mapping[str, Mapping[str, Any]],
    subject_inputs: Mapping[str, Any],
    subject_modules: list[dict[str, Any]],
) -> dict[str, Any]:
    cost_logic = importlib.import_module("costflow.cost_logic")
    indicator_views = importlib.import_module(
        "costflow.services.indicator_views"
    )
    metrics_view = importlib.import_module("costflow.views.metrics_view")
    legacy_db = importlib.import_module("costflow.db")
    presenter = importlib.import_module("costflow.views.presenter")
    project_views = importlib.import_module("costflow.services.project_views")

    info, project_info_input = _legacy_project_info(
        context,
        project_id=project_id,
    )
    project_name = str(project_row["project_name"] or project_id)
    names = {project_id: project_name}
    areas = {project_id: info}
    desc_by_code: dict[str, str] = {}
    combined_by_code: dict[str, str] = {}
    code_list: list[tuple[str, int]] = []
    for entry in getattr(context.cost_codes, "ordered", ()) or ():
        code = str(getattr(entry, "code", "") or "")
        if not code:
            continue
        desc_by_code[code] = str(
            getattr(entry, "desc_zh", "")
            or getattr(entry, "description", "")
            or ""
        )
        combined_by_code[code] = str(
            getattr(entry, "combined", "") or code
        )
        code_list.append((code, int(getattr(entry, "level", 3) or 3)))
    if not code_list:
        raise ProducerInputError("calculation_metrics_cost_codes_missing")
    rolled = indicator_views.rollup_subject_amounts(
        dict(subject_amounts),
        desc_by_code,
    )
    per_project_amounts = {project_id: rolled}
    building_rates = {
        project_id: indicator_views.area_unit_rates_for_project(
            rolled,
            info,
        )
    }
    project_meta = {
        project_id: {
            "project_type": str(info["project_type"] or ""),
            "cost_owner": str(info["project_cost_owner"] or ""),
        }
    }
    building = metrics_view.build_building_matrix(
        building_rates,
        [project_id],
        names,
        desc_by_code,
        code_list=code_list,
        areas_by_project=areas,
        combined_by_code=combined_by_code,
        project_meta=project_meta,
    )
    benchmark = metrics_view.build_benchmark_matrix(
        per_project_amounts,
        areas,
        [project_id],
        benchmark_by_code={},
        names_by_project=names,
        desc_by_code=desc_by_code,
        code_list=code_list,
        combined_by_code=combined_by_code,
        project_meta=project_meta,
    )
    contract_inputs = _legacy_metric_contract_inputs(
        context,
        project_id=project_id,
        names_by_project=names,
    )
    contract_rows = indicator_views.contract_unit_rates(
        contract_inputs,
        areas,
        names,
        desc_by_code,
        {},
        combined_by_code=combined_by_code,
    )
    contract = metrics_view.build_contract_table(contract_rows)
    payload = {
        "schema_version": "metrics_widget.v1",
        "building": _serialize_metric_table(building),
        "benchmark": _serialize_metric_table(benchmark),
        "contract": _serialize_metric_table(contract),
        "available_benchmarks": cost_logic.available_area_types(
            [info]
        ),
    }
    return _widget_worker_receipt(
        payload,
        input_payloads={
            **dict(subject_inputs),
            "project_info": project_info_input,
            "cost_code_dictionary": [
                {
                    "code": code,
                    "level": level,
                    "desc": desc_by_code[code],
                    "combined": combined_by_code[code],
                }
                for code, level in code_list
            ],
            "contract_inputs": contract_inputs,
            "benchmark_by_code": {},
            "benchmark_by_contract": {},
        },
        module_receipts=[
            *subject_modules,
            _bound_module_receipt(
                cost_logic,
                oracle_root=oracle_root,
                symbols=("available_area_types",),
            ),
            _bound_module_receipt(
                indicator_views,
                oracle_root=oracle_root,
                symbols=(
                    "rollup_subject_amounts",
                    "area_unit_rates_for_project",
                    "contract_unit_rates",
                    "resolve_project_key",
                ),
            ),
            _bound_module_receipt(
                metrics_view,
                oracle_root=oracle_root,
                symbols=(
                    "build_building_matrix",
                    "build_benchmark_matrix",
                    "build_contract_table",
                ),
            ),
            _bound_module_receipt(
                legacy_db,
                oracle_root=oracle_root,
                symbols=("ContractLedgerDAO",),
            ),
            _bound_module_receipt(
                presenter,
                oracle_root=oracle_root,
                symbols=("contract_project_ids",),
            ),
            _bound_module_receipt(
                project_views,
                oracle_root=oracle_root,
                symbols=("ProjectInfoPresenter",),
            ),
        ],
    )


def _legacy_cost_report_widget_oracle(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
    project_row: Mapping[str, Any],
) -> dict[str, Any]:
    legacy_db = importlib.import_module("costflow.db")
    report_widget = importlib.import_module(
        "costflow.views.cost_report_widget"
    )
    grid_controller = importlib.import_module(
        "costflow.app.controllers.grid_controller"
    )
    signal_names = (
        "snapshot_requested",
        "snapshot_selected",
        "snapshot_delete_requested",
        "report_requested",
        "export_requested",
        "history_requested",
    )
    controller_methods = (
        "_v2_load_cost_report_view",
        "_v2_on_cost_report_capture",
        "_v2_on_cost_report_delete_snapshot",
        "_v2_on_cost_report_snapshot_selected",
        "_v2_on_cost_report_generate",
        "_v2_on_cost_report_export",
        "_v2_on_cost_report_history",
    )
    widget_type = getattr(report_widget, "CostReportWidget", None)
    controller_type = getattr(grid_controller, "GridMixin", None)
    if (
        not isinstance(widget_type, type)
        or not isinstance(controller_type, type)
        or any(name not in widget_type.__dict__ for name in signal_names)
        or any(
            not callable(getattr(controller_type, name, None))
            for name in controller_methods
        )
    ):
        raise ProducerInputError(
            "calculation_cost_report_ui_action_contract_missing"
        )
    rows = legacy_db.CostSnapshotDAO(context.db).list_snapshots(
        "local",
        project_id=project_id,
    )
    if not rows:
        raise ProducerInputError("calculation_cost_report_snapshots_missing")
    snapshots: list[dict[str, Any]] = []
    for raw in rows:
        row = _mapping(raw)
        _required_keys(
            row,
            (
                "id",
                "project_id",
                "label",
                "snapshot_json",
                "budget_version_id",
                "author",
                "total_budget",
                "total_dynamic",
                "created_at",
                "updated_at",
                "revision",
            ),
            error_code="calculation_cost_report_snapshot_input_incomplete",
        )
        if str(row["project_id"] or "") != project_id:
            raise ProducerInputError(
                "calculation_cost_report_snapshot_scope_mismatch"
            )
        snapshots.append(
            {
                "row_key": str(row["id"]),
                "id": str(row["id"]),
                "project_id": str(row["project_id"]),
                "label": str(row["label"] or ""),
                "snapshot_json": str(row["snapshot_json"] or ""),
                "budget_version_id": str(row["budget_version_id"] or ""),
                "author": str(row["author"] or ""),
                "total_budget": row["total_budget"],
                "total_dynamic": row["total_dynamic"],
                "created_at": str(row["created_at"] or ""),
                "updated_at": str(row["updated_at"] or ""),
                "revision": int(row["revision"]),
                "project_name": str(
                    project_row["project_name"] or project_id
                ),
            }
        )
    payload = {
        "schema_version": "cost_report_widget.v1",
        "snapshots": snapshots,
    }
    return _widget_worker_receipt(
        payload,
        input_payloads={
            "cost_snapshot_rows": [_mapping(row) for row in rows],
            "project_master": dict(project_row),
            "exact_2_2_0_ui_action_contract": {
                "widget_signals": list(signal_names),
                "controller_methods": list(controller_methods),
            },
        },
        module_receipts=[
            _bound_module_receipt(
                legacy_db,
                oracle_root=oracle_root,
                symbols=("CostSnapshotDAO",),
            ),
            _bound_module_receipt(
                report_widget,
                oracle_root=oracle_root,
                symbols=("CostReportWidget",),
            ),
            _bound_module_receipt(
                grid_controller,
                oracle_root=oracle_root,
                symbols=("GridMixin",),
            ),
        ],
    )


def _materialize_cost_report_oracle_fixture(
    context: Any,
    *,
    project_id: str,
    project_row: Mapping[str, Any],
    subject_amounts: Mapping[str, Mapping[str, Any]],
) -> None:
    """Create one deterministic report snapshot inside the disposable DB copy.

    The immutable 2.1.27 database predates the 2.2.0 cost-report snapshots.
    Evidence still exercises the exact 2.2.0 snapshot builder and DAO read
    path, without mutating the bound Oracle or accepting caller results.
    """

    legacy_db = importlib.import_module("costflow.db")
    existing = legacy_db.CostSnapshotDAO(context.db).list_snapshots(
        "local",
        project_id=project_id,
    )
    if existing:
        return
    cost_snapshot = importlib.import_module("costflow.services.cost_snapshot")
    current_budget = legacy_db.ProjectBudgetVersionDAO(
        context.db
    ).current_for_project("local", project_id)
    budget_version_id = (
        str(_mapping(current_budget).get("version_id") or "")
        if current_budget is not None
        else ""
    )
    captured_at = "costflow.semantic_parity.cost_report.v1"
    author = "semantic-parity-oracle"
    snapshot = cost_snapshot.build_cost_snapshot(
        project_id,
        str(project_row.get("project_name") or project_id),
        {str(key): dict(value) for key, value in subject_amounts.items()},
        dict(project_row),
        budget_version_id,
        author,
        captured_at,
    )
    snapshot_json = json.dumps(
        snapshot,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    snapshot_id = hashlib.sha256(
        (
            "costflow.semantic_parity.cost_report.v1\0"
            + project_id
            + "\0"
            + snapshot_json
        ).encode("utf-8")
    ).hexdigest()[:32]
    totals = snapshot.get("totals")
    if not isinstance(totals, Mapping):
        raise ProducerInputError("calculation_cost_report_fixture_totals_missing")
    context.db.execute(
        """
        insert into cloud_cost_snapshots(
            id,org_id,project_id,label,snapshot_json,budget_version_id,author,
            total_budget,total_dynamic,created_at,updated_at,revision,is_deleted,
            deleted_at
        ) values(?,?,?,?,?,?,?,?,?,?,?,1,0,null)
        """,
        (
            snapshot_id,
            "local",
            project_id,
            "",
            snapshot_json,
            budget_version_id,
            author,
            totals.get("budget"),
            totals.get("dynamic"),
            captured_at,
            captured_at,
        ),
    )


def _runtime_float(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ProducerInputError("calculation_runtime_row_numeric_invalid") from exc


def _runtime_optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return _runtime_float(value)


def _legacy_cost_report_runtime_semantics(
    widget_worker: Mapping[str, Any],
    *,
    project_id: str,
) -> list[dict[str, Any]]:
    """Normalize exact 2.2.0 cost-report snapshot rows without cost-summary reuse."""

    payload = widget_worker.get("payload")
    snapshots = payload.get("snapshots") if isinstance(payload, Mapping) else None
    if not isinstance(snapshots, list) or not snapshots:
        raise ProducerInputError("calculation_cost_report_runtime_rows_missing")
    rows: list[dict[str, Any]] = []
    required = (
        "id",
        "project_id",
        "label",
        "snapshot_json",
        "budget_version_id",
        "author",
        "total_budget",
        "total_dynamic",
        "created_at",
        "updated_at",
        "revision",
        "project_name",
    )
    for raw in snapshots:
        if not isinstance(raw, Mapping):
            raise ProducerInputError("calculation_cost_report_runtime_row_invalid")
        snapshot = dict(raw)
        _required_keys(
            snapshot,
            required,
            error_code="calculation_cost_report_runtime_row_incomplete",
        )
        snapshot_id = str(snapshot["id"] or "").strip()
        if (
            not snapshot_id
            or str(snapshot["project_id"] or "") != project_id
        ):
            raise ProducerInputError("calculation_cost_report_runtime_identity_invalid")
        rows.append(
            {
                "record_identity": f"cost_report:{snapshot_id}",
                "project": project_id,
                "amount": snapshot["total_dynamic"],
                "dynamic_cost": snapshot["total_dynamic"],
                "split_result": _selected(snapshot, required),
            }
        )
    return rows


def _legacy_payment_runtime_semantics(
    widget_receipt: Mapping[str, Any],
) -> list[dict[str, Any]]:
    payload = widget_receipt.get("payload")
    if not isinstance(payload, Mapping):
        raise ProducerInputError("calculation_payment_runtime_widget_missing")
    timelines = payload.get("timelines")
    if not isinstance(timelines, Mapping):
        raise ProducerInputError("calculation_payment_runtime_timeline_missing")
    amounts_by_project = payload.get("amounts_by_project")
    project_names = payload.get("project_names")
    descriptions = payload.get("desc_by_code")
    combined = payload.get("combined_by_code")
    incurred = payload.get("incurred_total_by_project")
    if not all(
        isinstance(value, Mapping)
        for value in (
            amounts_by_project,
            project_names,
            descriptions,
            combined,
            incurred,
        )
    ):
        raise ProducerInputError("calculation_payment_runtime_widget_incomplete")
    rows: list[dict[str, Any]] = []
    for raw_project_id, raw_timeline in sorted(timelines.items()):
        project_id = str(raw_project_id or "").strip()
        timeline = dict(raw_timeline) if isinstance(raw_timeline, Mapping) else {}
        periods = timeline.get("months")
        by_code = timeline.get("by_code")
        project_amounts = amounts_by_project.get(project_id)
        if (
            not project_id
            or not isinstance(periods, list)
            or not isinstance(by_code, Mapping)
            or not isinstance(project_amounts, Mapping)
        ):
            raise ProducerInputError("calculation_payment_runtime_timeline_invalid")
        for raw_code, raw_periods in sorted(by_code.items()):
            code = str(raw_code or "").strip()
            period_amounts = (
                dict(raw_periods) if isinstance(raw_periods, Mapping) else {}
            )
            code_amounts = project_amounts.get(code, {})
            if (
                not code
                or not isinstance(code_amounts, Mapping)
                or set(period_amounts) != set(periods)
            ):
                raise ProducerInputError("calculation_payment_runtime_code_invalid")
            combined_text = str(combined.get(code) or code).strip()
            english_description = combined_text
            if combined_text.startswith(code):
                english_description = combined_text[len(code) :].strip()
            for raw_period in periods:
                period = str(raw_period or "").strip()
                prefix, separator, month_text = period.partition("M")
                if (
                    separator != "M"
                    or len(prefix) != 2
                    or not prefix.isdigit()
                    or not month_text.isdigit()
                    or int(month_text) not in range(1, 13)
                ):
                    raise ProducerInputError(
                        "calculation_payment_runtime_period_invalid"
                    )
                period_start = f"20{prefix}-{int(month_text):02d}-01"
                row_key = (
                    f"payment:{project_id}\x1f{code}\x1f{period_start}"
                )
                values = {
                    "project_id": project_id,
                    "project_name": str(project_names.get(project_id) or project_id),
                    "cost_code": code,
                    "cost_code_description": english_description,
                    "cost_code_description_zh": str(descriptions.get(code) or ""),
                    "budget_amount": _runtime_float(code_amounts.get("budget")),
                    "dynamic_cost": _runtime_float(code_amounts.get("dynamic")),
                    "incurred_cost": _runtime_float(incurred.get(project_id)),
                    "period_start": period_start,
                    "period_label": period,
                    "payment_amount": _runtime_float(period_amounts.get(period)),
                }
                rows.append(
                    {
                        "record_identity": row_key,
                        "project": project_id,
                        "cost_code": code,
                        "amount": values["payment_amount"],
                        "paid_amount": values["payment_amount"],
                        "incurred_cost": values["incurred_cost"],
                        "dynamic_cost": values["dynamic_cost"],
                        "split_result": values,
                    }
                )
    return rows


def _legacy_metrics_runtime_semantics(
    context: Any,
    *,
    project_id: str,
    project_row: Mapping[str, Any],
) -> list[dict[str, Any]]:
    values = _legacy_cost_summary_values(context, project_id=project_id)
    required = (
        "summary_area",
        "summary_budget_amount",
        "summary_dynamic_cost",
        "summary_budget_unit_metric",
        "summary_dynamic_unit_metric",
    )
    _required_keys(
        values,
        required,
        error_code="calculation_metrics_runtime_input_incomplete",
    )
    runtime_values = {
        "project_id": project_id,
        "project_name": str(project_row.get("project_name") or project_id),
        "area": _runtime_float(values["summary_area"]),
        "budget_amount": _runtime_float(values["summary_budget_amount"]),
        "dynamic_cost": _runtime_float(values["summary_dynamic_cost"]),
        "budget_unit_metric": _runtime_optional_float(
            values["summary_budget_unit_metric"]
        ),
        "dynamic_unit_metric": _runtime_optional_float(
            values["summary_dynamic_unit_metric"]
        ),
    }
    return [
        {
            "record_identity": f"metrics:{project_id}",
            "project": project_id,
            "amount": runtime_values["dynamic_cost"],
            "dynamic_cost": runtime_values["dynamic_cost"],
            "split_result": runtime_values,
        }
    ]


def _legacy_widget_oracles(
    context: Any,
    *,
    oracle_root: Path,
    project_id: str,
) -> dict[str, dict[str, Any]]:
    """Build four widgets solely from the bound exact 2.2.0 calculation root."""

    project_row = _legacy_project_row(context, project_id)
    (
        subject_amounts,
        off_process_rows,
        subject_inputs,
        subject_modules,
        _flat,
    ) = _legacy_subject_amounts(
        context,
        oracle_root=oracle_root,
        project_id=project_id,
        project_row=project_row,
    )
    _materialize_cost_report_oracle_fixture(
        context,
        project_id=project_id,
        project_row=project_row,
        subject_amounts=subject_amounts,
    )
    widget_oracles = {
        "project_budget": _legacy_project_budget_widget_oracle(
            context,
            oracle_root=oracle_root,
        ),
        "payment": _legacy_payment_widget_oracle(
            context,
            oracle_root=oracle_root,
            project_id=project_id,
            project_row=project_row,
            subject_amounts=subject_amounts,
            subject_inputs=subject_inputs,
            subject_modules=subject_modules,
            off_process_rows=off_process_rows,
        ),
        "metrics": _legacy_metrics_widget_oracle(
            context,
            oracle_root=oracle_root,
            project_id=project_id,
            project_row=project_row,
            subject_amounts=subject_amounts,
            subject_inputs=subject_inputs,
            subject_modules=subject_modules,
        ),
        "cost_report": _legacy_cost_report_widget_oracle(
            context,
            oracle_root=oracle_root,
            project_id=project_id,
            project_row=project_row,
        ),
    }
    widget_oracles["payment"]["runtime_rows"] = _legacy_payment_runtime_semantics(
        widget_oracles["payment"]
    )
    widget_oracles["metrics"]["runtime_rows"] = _legacy_metrics_runtime_semantics(
        context,
        project_id=project_id,
        project_row=project_row,
    )
    widget_oracles["cost_report"]["runtime_rows"] = (
        _legacy_cost_report_runtime_semantics(
            widget_oracles["cost_report"],
            project_id=project_id,
        )
    )
    return widget_oracles


def _record_source(record: Any, canonical_by_key: Mapping[str, Mapping[str, Any]]) -> str:
    key = str(record.record_key or "")
    row = canonical_by_key.get(key)
    if row is None:
        raise ProducerInputError("legacy_record_not_in_canonical_manifest")
    return str(row["source_key"])


def _include_in_dynamic_is_effective(record: Any) -> bool:
    return is_effective_in_dynamic_cost(record.get("include_in_dynamic"))


def _include_in_dynamic_overrides(context: Any) -> dict[int, Any]:
    rows = context.db.fetchall(
        """select record_id,value from cell_state
        where column='include_in_dynamic' and coalesce(is_deleted,0)=0"""
    )
    return {int(row["record_id"]): row["value"] for row in rows}


def _contract_ids(contracts: Any) -> list[str]:
    values: list[str] = []
    items = (contracts,) if isinstance(contracts, Mapping) else contracts or ()
    for item in items:
        contract_id = item.get("contract_id") if isinstance(item, Mapping) else getattr(
            item, "contract_id", item
        )
        clean = str(contract_id or "").strip()
        if clean:
            values.append(clean)
    return sorted(values)


def _legacy_leaf_rows(engine: Any) -> list[Any]:
    rows = [
        row
        for row in engine.all_rows.values()
        if not bool(getattr(row, "is_off_process", False))
    ]
    parent_ids = {
        str(parent_id)
        for row in rows
        if (parent_id := getattr(row, "parent_row_id", None))
    }
    return [row for row in rows if str(row.row_id) not in parent_ids]


def _rebuild_automatic_legacy_splits(context: Any, *, oracle: Any) -> None:
    """Run the bound historical splitter without losing manual trees."""
    manual_record_ids = {
        int(row["record_id"])
        for row in context.db.fetchall(
            """select distinct record_id from split_rows
            where coalesce(is_deleted,0)=0 and coalesce(is_user_modified,0)=1"""
        )
    }
    preserved = {
        str(row_id): row
        for row_id, row in context.engine.all_rows.items()
        if int(row.record_id) in manual_record_ids
    }
    context.engine.all_rows.clear()
    context.engine.all_rows.update(preserved)
    for record in context.records:
        if int(record.record_id) not in manual_record_ids:
            context.engine.auto_split(record)
    context.contracts_by_row = oracle._build_contracts_by_row(
        context.db,
        context.records,
        context.engine,
        context.project_resolver,
    )


def _legacy_actual_rows(
    context: Any,
    artifact: Mapping[str, Any],
    *,
    parent_amounts: Mapping[str, Any],
) -> tuple[list[dict], list[dict]]:
    canonical_rows = artifact.get("records")
    if not isinstance(canonical_rows, list):
        raise ProducerInputError("canonical_raw_records_missing")
    canonical_by_key = {str(row["record_key"]): row for row in canonical_rows}
    actual_keys = {str(record.record_key or "") for record in context.records}
    if actual_keys != set(canonical_by_key):
        raise ProducerInputError("legacy_canonical_record_key_set_mismatch")
    expected_parent_identities = {
        f"{row['source_key']}:{row['record_key']}" for row in canonical_rows
    }
    if set(map(str, parent_amounts)) != expected_parent_identities:
        raise ProducerInputError("legacy_parent_amount_identity_mismatch")
    record_by_id = {int(record.record_id): record for record in context.records}
    children_by_record: dict[int, list[Any]] = {}
    for split in _legacy_leaf_rows(context.engine):
        children_by_record.setdefault(int(split.record_id), []).append(split)
    leaves: list[dict[str, Any]] = []
    source_records: list[dict[str, Any]] = []
    include_in_dynamic = _include_in_dynamic_overrides(context)
    for record_id, record in sorted(record_by_id.items()):
        source_key = _record_source(record, canonical_by_key)
        canonical = canonical_by_key[str(record.record_key)]
        revision = int(canonical.get("revision") or 0)
        splits = sorted(
            children_by_record.get(record_id, []), key=lambda item: (item.sort_order, item.row_id)
        )
        if not splits:
            raise ProducerInputError("legacy_active_record_has_no_leaf")
        try:
            parent_amount = Decimal(
                str(parent_amounts[f"{source_key}:{record.record_key}"])
            )
        except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
            raise ProducerInputError("legacy_parent_amount_invalid") from exc
        if not parent_amount.is_finite():
            raise ProducerInputError("legacy_parent_amount_nonfinite")
        split_total = sum((Decimal(str(item.split_amount or 0)) for item in splits), Decimal())
        source_leaf_rows = []
        for split in splits:
            fields = canonical["canonical_fields"]
            currency = fields.get("currency") or fields.get("currency_code")
            if currency is None:
                raise ProducerInputError("legacy_leaf_currency_missing")
            contracts = context.contracts_by_row.get(str(split.row_id), ())
            contract_ids = _contract_ids(contracts)
            derived = dict(record.derived or {})
            leaf = {
                "leaf_identity": f"{source_key}:{record.record_key}:{split.row_id}",
                "parent_stable_identity": f"{source_key}:{record.record_key}",
                "record_key": str(split.row_id),
                "occurrence": int(split.sort_order),
                "project_id": str(split.recognized_project_id or ""),
                "project_name": str(split.recognized_project_name or split.project_name or ""),
                "cost_code": str(split.recognized_cost_code or split.cost_code or ""),
                "cost_code_description": str(split.recognized_cost_code_desc or ""),
                "amount": str(split.split_amount),
                "currency": str(currency),
                "recognition_source": (
                    "user"
                    if str(split.recognized_project_state or "")
                    in {"user", "manual_override"}
                    or str(split.recognized_cost_code_state or "") == "user"
                    else "automatic"
                ),
                "recognition_rule": {
                    "project": str(split.recognized_project_state or ""),
                    "cost_code": str(split.recognized_cost_code_state or ""),
                },
                "manual_override_state": {
                    "is_user_modified": bool(split.is_user_modified),
                    "split_basis": str(split.split_basis or ""),
                    "warning_flags": list(split.warning_flags or ()),
                },
                "contract_attribution": contract_ids,
                "vendor_attribution": {
                    "vendor_id": str(derived.get("recognized_vendor_id") or ""),
                    "vendor_name": str(derived.get("recognized_vendor_name") or ""),
                    "vendor_state": str(derived.get("recognized_vendor_state") or ""),
                },
                "other_attribution": {"record_id": record_id, "source_key": source_key},
                "deleted": bool(canonical.get("is_deleted")),
                "effective": is_effective_in_dynamic_cost(
                    include_in_dynamic.get(record_id, record.get("include_in_dynamic"))
                ),
                "is_leaf": True,
                "rounding_delta": format(parent_amount - split_total, "f"),
            }
            leaves.append(leaf)
            source_leaf_rows.append(leaf)
        semantic_input = {
            "record_identity": f"{source_key}:{record.record_key}",
            "amount": record.get("amount"),
            "project": sorted({row["project_id"] for row in source_leaf_rows}),
            "cost_code": sorted({row["cost_code"] for row in source_leaf_rows}),
            "contract_attribution": sorted(
                {
                    contract_id
                    for row in source_leaf_rows
                    for contract_id in row["contract_attribution"]
                }
            ),
            "split_result": source_leaf_rows,
        }
        source_records.append(semantic_record_from_input(semantic_input, revision=revision))
    if len(source_records) != SOURCE_TOTAL:
        raise ProducerInputError("legacy_source_record_count_mismatch")
    return leaves, source_records


def _legacy_cost_summary_records(
    context: Any,
    *,
    project_id: str,
    revision: int,
) -> list[dict[str, Any]]:
    """Read the unmodified 2.2.0 P1 cost-summary presenter output."""

    project_views = importlib.import_module("costflow.services.project_views")
    presenter = project_views.CostSummaryPresenter(context.db)
    view = presenter._build_view_uncached(
        project_views.CostSummaryFilter(project_ids=frozenset({project_id})),
        user_id="local",
        include_unconfirmed=False,
    )
    rows = list(getattr(view, "confirmed_rows", ()) or ())
    if not rows:
        raise ProducerInputError("calculation_cost_summary_empty")
    records: list[dict[str, Any]] = []
    for row in rows:
        values = dict(getattr(row, "values", {}) or {})
        identity = str(
            values.get("summary_project_id")
            or getattr(row, "row_key", "")
            or ""
        ).strip()
        if not identity:
            raise ProducerInputError("calculation_cost_summary_identity_missing")
        dynamic = Decimal(str(values.get("summary_dynamic_cost") or 0))
        records.append(
            semantic_record_from_input(
                {
                    "record_identity": f"cost_summary:{identity}",
                    "project": identity,
                    "amount": dynamic,
                    "incurred_cost": values.get("summary_incurred_cost"),
                    "paid_amount": values.get("summary_paid_amount"),
                    "pending_cost": values.get("summary_pending_cost"),
                    "dynamic_cost": dynamic,
                    "remaining_unpaid": values.get("summary_remaining_payment"),
                    "budget_overrun": values.get("summary_budget_overrun"),
                },
                revision=revision,
            )
        )
    return records


def _apply_approved_finance_overrides(
    records: list[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply approved 2.2.2 finance deltas after the exact 2.2.0 base."""

    base = [dict(record) for record in records]
    overridden: list[dict[str, Any]] = []
    changed = 0
    for raw in base:
        record = dict(raw)
        expected = max(
            Decimal(str(record.get("dynamic_cost") or 0))
            - Decimal(str(record.get("paid_amount") or 0)),
            Decimal("0"),
        )
        normalized = format(expected, "f")
        if str(record.get("remaining_unpaid") or "0") != normalized:
            changed += 1
        record["remaining_unpaid"] = normalized
        overridden.append(record)
    receipt = {
        "target": "approved_2_2_2_override.remaining_unpaid_nonnegative",
        "approval_reference": REQUIRED_ORACLE_PROFILES[
            "approved_2_2_2_override"
        ]["approval_reference"],
        "input_hash": canonical_hash(base),
        "output_hash": canonical_hash(overridden),
        "record_count": len(overridden),
        "changed_record_count": changed,
    }
    return overridden, receipt


def _resolve_reference(selector: tuple[str, ...], runtime: Mapping[str, Any]) -> Any:
    kind = selector[0]
    if kind == "view_details":
        value = runtime["view"][selector[1]]["details"]
    elif kind == "view":
        value = runtime["view"][selector[1]]
    elif kind == "operation":
        value = runtime["operation"][selector[1]]
    elif kind == "operation_pair":
        value = [runtime["operation"][selector[1]], runtime["operation"][selector[2]]]
    elif kind == "postgres":
        # Reference producer has no PostgreSQL. These selectors bind to the
        # corresponding composite source/leaf/mutation oracle output.
        value = runtime["legacy"][selector[1]]
        if len(selector) == 3:
            value = value[selector[2]]
    else:
        raise ProducerInputError("tracked_reference_selector_invalid")
    if value in (None, "", [], {}):
        raise ProducerInputError("tracked_reference_evidence_empty")
    return value


def _oracle_source(rule_id: str) -> str:
    profile = REQUIRED_RULE_ORACLE_PROFILES.get(rule_id)
    if not profile:
        raise ProducerInputError("tracked_rule_oracle_profile_missing")
    return profile


def _fixture_oracle_source(
    fixture_id: str,
    selector: tuple[str, ...],
    view_sources: Mapping[str, Mapping[str, Any]],
) -> str:
    if fixture_id == "recognition.vendor.v1":
        return "recognition_2_1_27"
    if fixture_id.startswith("finance."):
        return "approved_2_2_2_override"
    if selector[0] in {"operation", "operation_pair", "postgres"}:
        return "calculation_2_2_0_p1"
    if selector[0] == "view_details":
        source = view_sources[selector[1]].get("details")
        if not isinstance(source, Mapping):
            raise ProducerInputError("tracked_view_oracle_source_invalid")
        return str(source.get("oracle_profile") or "")
    raise ProducerInputError("tracked_reference_selector_invalid")


def _view_oracle_section_sources(
    views: Mapping[str, Mapping[str, Any]],
    widget_bindings: Mapping[str, Mapping[str, Any]],
    *,
    approved_finance_views: set[str],
) -> dict[str, dict[str, Any]]:
    sources: dict[str, dict[str, Any]] = {}
    for view_key, view in views.items():
        profile = (
            "approved_2_2_2_override"
            if view_key in approved_finance_views
            else "calculation_2_2_0_p1"
        )
        section_sources = {
            section: _section_binding(
                oracle_profile=profile,
                payload=view[section],
            )
            for section in ("details", "footer", "summary")
        }
        if view_key in COMPOSITE_WIDGET_VIEW_KEYS:
            binding = widget_bindings.get(view_key)
            widget_sections = (
                binding.get("section_bindings")
                if isinstance(binding, Mapping)
                else None
            )
            if (
                not isinstance(widget_sections, Mapping)
                or set(widget_sections) != {"data", "actions"}
            ):
                raise ProducerInputError(
                    f"tracked_widget_section_source_missing:{view_key}"
                )
            section_sources["widget.data"] = dict(widget_sections["data"])
            section_sources["widget.actions"] = dict(
                widget_sections["actions"]
            )
        sources[view_key] = section_sources
    return sources


def _legacy_view_records(
    cells: list[Mapping[str, Any]],
    *,
    revision: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    details = []
    footer = []
    for cell in cells:
        metric = str(cell.get("metric") or "")
        value = _canonical_presenter_amount(
            cell.get("value"),
            error_code="calculation_view_presenter_amount_invalid",
        )
        semantic: dict[str, Any] = {
            "record_identity": f"{cell.get('row_id')}:{metric}",
            "amount": value,
        }
        if "incurred" in metric and "unincurred" not in metric:
            semantic["incurred_cost"] = value
        elif "paid" in metric:
            semantic["paid_amount"] = value
        elif "pending" in metric or "unincurred" in metric:
            semantic["pending_cost"] = value
        elif "dynamic" in metric:
            semantic["dynamic_cost"] = value
        elif "remaining" in metric:
            semantic["remaining_unpaid"] = value
        elif "overrun" in metric:
            semantic["budget_overrun"] = value
        record = semantic_record_from_input(semantic, revision=revision)
        if str(cell.get("row_id") or "") == "__totals__":
            footer.append(record)
        else:
            details.append(record)
    if not details and not footer:
        raise ProducerInputError("legacy_view_snapshot_empty")
    return details, footer


def _view_payload(
    details: list[dict[str, Any]],
    *,
    footer: Mapping[str, Any] | list[Any],
    summary: Mapping[str, Any],
    revision: int | str,
) -> dict[str, Any]:
    surface = {
        "details": details,
        "footer": dict(footer) if isinstance(footer, Mapping) else list(footer),
        "summary": dict(summary),
    }
    return {
        **surface,
        "revision": str(revision),
        "content_hash": canonical_hash(surface),
    }


def _financial_summary(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    fields = (
        "incurred_cost",
        "paid_amount",
        "pending_cost",
        "dynamic_cost",
        "remaining_unpaid",
        "budget_overrun",
    )
    return {
        "record_count": len(records),
        **{
            field: format(
                sum(
                    (Decimal(str(record.get(field) or 0)) for record in records),
                    Decimal(),
                ),
                "f",
            )
            for field in fields
        },
    }


def _semantic_records_view(
    records: list[Mapping[str, Any]],
    *,
    revision: int | str,
    amount_footer: bool,
) -> dict[str, Any]:
    details = [dict(record) for record in records]
    summary: dict[str, Any] = {"record_count": len(details)}
    footer: dict[str, Any] | list[Any] = []
    if amount_footer and details:
        amount = format(
            sum(
                (Decimal(str(record.get("amount") or 0)) for record in details),
                Decimal(),
            ),
            "f",
        )
        summary["amount"] = amount
        footer = {"amount": amount}
    return _view_payload(
        details,
        footer=footer,
        summary=summary,
        revision=revision,
    )


def _fixture_view_records_for_runtime_scope(
    fixture_records: Mapping[str, Any],
    *,
    fixture_id: str,
    view_key: str,
    project_id: str,
) -> list[dict[str, Any]]:
    records = fixture_records.get(fixture_id)
    if not isinstance(records, list) or any(
        not isinstance(record, Mapping) for record in records
    ):
        raise ProducerInputError("calculation_view_fixture_missing")
    normalized = [dict(record) for record in records]
    if view_key == "contract_ledger":
        normalized = [
            record
            for record in normalized
            if str(record.get("project") or "").strip() == project_id
        ]
        if not normalized:
            raise ProducerInputError("calculation_contract_view_scope_empty")
    return normalized


def _off_process_view_payload(
    records: list[Mapping[str, Any]],
    *,
    revision: int | str,
) -> dict[str, Any]:
    details = [dict(record) for record in records]
    amount = format(
        sum(
            (Decimal(str(record.get("amount") or 0)) for record in details),
            Decimal(),
        ),
        "f",
    )
    paid_amount = format(
        sum(
            (Decimal(str(record.get("paid_amount") or 0)) for record in details),
            Decimal(),
        ),
        "f",
    )
    footer = {"amount": amount, "paid_amount": paid_amount}
    return _view_payload(
        details,
        footer=footer,
        summary={"record_count": len(details), **footer},
        revision=revision,
    )


def _bound_oracle_root(
    producer: Mapping[str, Any],
    *,
    binding_key: str,
    profile_id: str,
) -> tuple[Path, dict[str, str]]:
    binding = producer.get(binding_key)
    if not isinstance(binding, Mapping):
        raise ProducerInputError(f"{binding_key}_binding_missing")
    root = Path(str(binding.get("path") or "")).resolve(strict=False)
    identity = verify_oracle_root(root, profile_id=profile_id)
    expected = {"path": str(root), **identity}
    if dict(binding) != expected:
        raise ProducerInputError(f"{binding_key}_binding_mismatch")
    return root, identity


def _validate_oracle_profile_hash(
    producer: Mapping[str, Any],
    scenario: Mapping[str, Any],
) -> str:
    expected = oracle_profile_contract_hash()
    release = scenario.get("release_identity")
    if (
        producer.get("oracle_profile_hash") != expected
        or not isinstance(release, Mapping)
        or release.get("oracle_profile_hash") != expected
    ):
        raise ProducerInputError("oracle_profile_hash_mismatch")
    return expected


def _run_oracle_worker(
    argv: list[str],
    *,
    cwd: Path,
    failing_step: str,
) -> subprocess.CompletedProcess[str]:
    """Run one oracle worker while preserving a bounded child outcome on failure."""

    try:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=7200,
        )
    except subprocess.TimeoutExpired as exc:
        raise OracleWorkerExecutionError(
            f"{failing_step}_oracle_execution_timeout",
            failing_step=failing_step,
            returncode=None,
            stdout=exc.stdout,
            stderr=exc.stderr,
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise OracleWorkerExecutionError(
            f"{failing_step}_oracle_execution_failed",
            failing_step=failing_step,
            returncode=getattr(exc, "returncode", None),
            stdout=getattr(exc, "stdout", None),
            stderr=getattr(exc, "stderr", str(exc)),
        ) from exc
    return completed


def _run_composite_oracle_workers(
    *,
    artifact_path: Path,
    db_binding: Mapping[str, Any],
    recognition_root: Path,
    calculation_root: Path,
    project_id: str,
    parent_amounts: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run recognition first, then inject its frozen output into calculation."""
    with tempfile.TemporaryDirectory(prefix="costflow-legacy-semantic-") as temp_dir:
        temp = Path(temp_dir)
        recognition_db = copy_bound_sqlite_triplet(
            db_binding,
            temp / "bound-recognition-oracle",
        )
        calculation_db = copy_bound_sqlite_triplet(
            db_binding,
            temp / "bound-calculation-oracle",
        )
        recognition_out = temp / "recognition.json"
        recognition_completed = _run_oracle_worker(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker",
                "--artifact",
                str(artifact_path),
                "--legacy-db",
                str(recognition_db),
                "--oracle-root",
                str(recognition_root),
                "--project-id",
                project_id,
                "--output",
                str(recognition_out),
            ],
            cwd=recognition_root,
            failing_step="recognition",
        )
        if recognition_completed.returncode != 0 or not recognition_out.is_file():
            raise OracleWorkerExecutionError(
                "recognition_oracle_execution_failed",
                failing_step="recognition",
                returncode=recognition_completed.returncode,
                stdout=recognition_completed.stdout,
                stderr=recognition_completed.stderr,
            )
        recognition_worker = _load_json(recognition_out)
        overlay = _freeze_recognition_output(recognition_worker["leaf_rows"])
        overlay_path = temp / "recognition-overlay.json"
        overlay_path.write_text(
            json.dumps(overlay, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        contract_project_identities = recognition_worker.get("contract_project_identities")
        if not isinstance(contract_project_identities, Mapping) or not contract_project_identities:
            raise ProducerInputError("contract_project_identities_missing")
        contract_project_identities_path = temp / "contract-project-identities.json"
        contract_project_identities_path.write_text(
            json.dumps(dict(contract_project_identities), ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        parent_amounts_path = temp / "parent-amounts.json"
        parent_amounts_path.write_text(
            json.dumps(dict(parent_amounts), ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        calculation_out = temp / "calculation.json"
        calculation_completed = _run_oracle_worker(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker",
                "--artifact",
                str(artifact_path),
                "--legacy-db",
                str(calculation_db),
                "--oracle-root",
                str(calculation_root),
                "--recognition-overlay",
                str(overlay_path),
                "--contract-project-identities",
                str(contract_project_identities_path),
                "--parent-amounts",
                str(parent_amounts_path),
                "--project-id",
                project_id,
                "--output",
                str(calculation_out),
            ],
            cwd=calculation_root,
            failing_step="calculation",
        )
        if calculation_completed.returncode != 0 or not calculation_out.is_file():
            raise OracleWorkerExecutionError(
                "calculation_oracle_execution_failed",
                failing_step="calculation",
                returncode=calculation_completed.returncode,
                stdout=calculation_completed.stdout,
                stderr=calculation_completed.stderr,
            )
        calculation_worker = _load_json(calculation_out)
    return recognition_worker, calculation_worker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--artifact", type=Path)
    parser.add_argument("--legacy-db", type=Path)
    parser.add_argument("--oracle-root", type=Path)
    parser.add_argument("--recognition-overlay", type=Path)
    parser.add_argument("--contract-project-identities", type=Path)
    parser.add_argument("--parent-amounts", type=Path)
    parser.add_argument("--project-id")
    parser.add_argument("--cloud-view-worker", action="store_true")
    parser.add_argument("--projection", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.worker or args.cloud_view_worker:
            if not args.artifact or not args.legacy_db or not args.oracle_root or not args.project_id:
                raise ProducerInputError("legacy_worker_inputs_missing")
            if args.cloud_view_worker:
                if not args.projection:
                    raise ProducerInputError("cloud_view_projection_missing")
                return _cloud_view_worker(
                    artifact_path=args.artifact,
                    db_path=args.legacy_db,
                    projection_path=args.projection,
                    output=args.output,
                    oracle_root=args.oracle_root,
                    project_id=args.project_id,
                )
            return _worker(
                artifact_path=args.artifact,
                db_path=args.legacy_db,
                output=args.output,
                oracle_root=args.oracle_root,
                project_id=args.project_id,
                recognition_overlay_path=args.recognition_overlay,
                contract_project_identities_path=args.contract_project_identities,
                parent_amounts_path=args.parent_amounts,
            )
        if args.scenario is None:
            raise ProducerInputError("scenario_input_missing")
        scenario = _load_json(args.scenario)
        producer = scenario.get("producer_inputs") if isinstance(scenario, dict) else None
        if not isinstance(producer, dict):
            raise ProducerInputError("producer_inputs_missing")
        reject_caller_control(producer)
        tracked_execution_contract()
        profile_hash = _validate_oracle_profile_hash(producer, scenario)
        recognition_root, recognition_identity = _bound_oracle_root(
            producer,
            binding_key="recognition_root",
            profile_id="recognition_2_1_27",
        )
        calculation_root, calculation_identity = _bound_oracle_root(
            producer,
            binding_key="calculation_root",
            profile_id="calculation_2_2_0_p1",
        )
        canonical = producer.get("canonical_raw")
        if not isinstance(canonical, dict):
            raise ProducerInputError("canonical_raw_binding_missing")
        artifact_path = Path(str(canonical.get("path") or ""))
        artifact = load_canonical_input(artifact_path, str(canonical.get("sha256") or ""))
        db_binding = producer.get("legacy_oracle_db")
        if not isinstance(db_binding, Mapping):
            raise ProducerInputError("legacy_oracle_database_binding_missing")
        runtime_scope = producer.get("runtime_scope")
        if not isinstance(runtime_scope, Mapping):
            raise ProducerInputError("legacy_runtime_scope_missing")
        project_id = str(runtime_scope.get("project_id") or "").strip()
        if not project_id:
            raise ProducerInputError("legacy_runtime_project_id_missing")
        parent_amounts = scenario.get("parent_amounts")
        if not isinstance(parent_amounts, Mapping) or not parent_amounts:
            raise ProducerInputError("legacy_parent_amounts_missing")
        recognition_worker, worker = _run_composite_oracle_workers(
            artifact_path=artifact_path,
            db_binding=db_binding,
            recognition_root=recognition_root,
            calculation_root=calculation_root,
            project_id=project_id,
            parent_amounts=parent_amounts,
        )
        operations = apply_reference_operations(producer.get("operation_inputs"))
        view_revision = max(int(row.get("revision") or 0) for row in artifact["records"])
        fixture_records = worker.get("fixture_records")
        if not isinstance(fixture_records, Mapping):
            raise ProducerInputError("calculation_fixture_records_missing")
        base_financial_records = worker.get("financial_records")
        if not isinstance(base_financial_records, list) or not base_financial_records:
            raise ProducerInputError("calculation_cost_summary_missing")
        financial_records, finance_override_receipt = _apply_approved_finance_overrides(
            base_financial_records
        )
        views: dict[str, dict[str, Any]] = {}
        legacy_view_map = {
            "flow": "flow",
            "cost_code": "cost_code",
            "supplier": "supplier",
            "fee_category": "fee_category",
        }
        for target_view, oracle_view in legacy_view_map.items():
            details, footer = _legacy_view_records(
                worker["view_amount_cells"].get(oracle_view, []),
                revision=view_revision,
            )
            views[target_view] = _view_payload(
                details,
                footer=footer,
                summary={"record_count": len(details)},
                revision=view_revision,
            )
        fixture_view_map = {
            "project_info": ("import.project_master.v1", False),
            "cost_code_dict": ("import.cost_code_dict.v1", False),
            "contract_ledger": ("import.contract_ledger.v1", True),
            "worker_roster": ("import.worker_roster.v1", False),
        }
        for view_key, (fixture_id, amount_footer) in fixture_view_map.items():
            records = _fixture_view_records_for_runtime_scope(
                fixture_records,
                fixture_id=fixture_id,
                view_key=view_key,
                project_id=project_id,
            )
            views[view_key] = _semantic_records_view(
                records,
                revision=view_revision,
                amount_footer=amount_footer,
            )
        off_process_records = fixture_records.get("import.off_process_cost.v1")
        if not isinstance(off_process_records, list):
            raise ProducerInputError("calculation_view_fixture_missing")
        views["off_process_cost"] = _off_process_view_payload(
            off_process_records,
            revision=view_revision,
        )
        views["project_budget"] = worker["project_budget_view"]
        financial_summary = _financial_summary(financial_records)
        financial_footer = {
            key: value for key, value in financial_summary.items() if key != "record_count"
        }
        views["cost_summary"] = _view_payload(
            [dict(record) for record in financial_records],
            footer=financial_footer,
            summary=financial_summary,
            revision=view_revision,
        )
        widget_workers = worker.get("widget_oracles")
        if not isinstance(widget_workers, Mapping):
            raise ProducerInputError("calculation_widget_oracle_set_incomplete")
        for view_key in ("payment", "metrics", "cost_report"):
            widget_worker = widget_workers.get(view_key)
            runtime_rows = (
                widget_worker.get("runtime_rows")
                if isinstance(widget_worker, Mapping)
                else None
            )
            if not isinstance(runtime_rows, list):
                raise ProducerInputError(
                    f"calculation_runtime_row_oracle_missing:{view_key}"
                )
            details = [
                semantic_record_from_input(row, revision=view_revision)
                for row in runtime_rows
                if isinstance(row, Mapping)
            ]
            if len(details) != len(runtime_rows):
                raise ProducerInputError(
                    f"calculation_runtime_row_oracle_invalid:{view_key}"
                )
            views[view_key] = _view_payload(
                details,
                footer=financial_footer,
                summary={**financial_summary, "record_count": len(details)},
                revision=view_revision,
            )
        if set(views) != {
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
        }:
            raise ProducerInputError("calculation_view_set_incomplete")
        widget_oracle_bindings = _bind_widget_oracles(
            views,
            worker.get("widget_oracles"),
            calculation_identity=calculation_identity,
            calculation_root=calculation_root,
        )
        cost_code_display_binding = _bind_cost_code_display_oracle(
            views["cost_code"],
            worker.get("cost_code_display_oracle"),
            calculation_identity=calculation_identity,
            calculation_root=calculation_root,
        )
        calculation_rule_receipts = worker.get("calculation_rule_receipts")
        if (
            not isinstance(calculation_rule_receipts, Mapping)
            or set(calculation_rule_receipts)
            != {"lifecycle.delete_restore", "ai.result_writeback"}
        ):
            raise ProducerInputError("calculation_rule_receipts_incomplete")
        runtime = {
            "operation": operations,
            "view": views,
            "legacy": {
                "leaf_rows": worker["leaf_rows"],
                "mutations": operations,
                "ai_writeback": calculation_rule_receipts["ai.result_writeback"],
                "lifecycle": calculation_rule_receipts["lifecycle.delete_restore"],
                "source": {
                    source: {
                        "row_count": count,
                        "content_hash": canonical_hash(
                            [row for row in artifact["records"] if row["source_key"] == source]
                        ),
                    }
                    for source, count in SOURCE_COUNTS.items()
                },
            },
        }
        fixtures = {
            fixture_id: (
                fixture_records[fixture_id]
                if fixture_id in fixture_records
                else _resolve_reference(selector, runtime)
            )
            for fixture_id, selector in CLOUD_FIXTURE_EVIDENCE.items()
            if fixture_id != "finance.off_process_parent_child.v1"
        }
        # Golden fixtures remain independent invariants, but they do not replace
        # the full 2.2.0 P1 cost-summary result used by formal view parity.
        finance = complex_financial_golden_fixture()
        split = golden_split_fixture()
        finance_identity = operations["offprocess_payments"][0]["record_identity"]
        finance_reference = semantic_record_from_input(
            {
                "record_identity": finance_identity,
                "project": "golden-project",
                "cost_code": "golden-cost-code",
                "amount": finance["expected"]["incurred_cost"],
                "contract_attribution": ["contract-a", "contract-b"],
                "split_result": finance["input"],
                "incurred_cost": finance["expected"]["incurred_cost"],
                "paid_amount": finance["expected"]["paid_amount"],
                "pending_cost": finance["expected"]["pending_cost"],
                "dynamic_cost": finance["expected"]["dynamic_cost"],
                "remaining_unpaid": finance["expected"]["remaining_unpaid"],
                "budget_overrun": finance["expected"]["budget_overrun"],
            },
            revision=operations["offprocess_payments"][0]["revision"],
        )
        fixtures["finance.complex_contract_off_process.v1"] = [finance_reference]
        fixtures["finance.off_process_parent_child.v1"] = operations["offprocess_payments"]
        approved_finance_views = {
            "cost_summary",
            "metrics",
            "payment",
            "cost_report",
            "off_process_cost",
        }
        view_oracle_sources = _view_oracle_section_sources(
            views,
            widget_oracle_bindings,
            approved_finance_views=approved_finance_views,
        )
        rule_invocations = []
        for rule_id in sorted(REQUIRED_RULE_IDS):
            if rule_id == "lifecycle.delete_restore":
                selected = calculation_rule_receipts[rule_id]
            elif rule_id == "finance.six_metrics":
                selected = {
                    "view": views["cost_summary"],
                    "approved_override": finance_override_receipt,
                }
            else:
                selected = _resolve_reference(CLOUD_RULE_EVIDENCE[rule_id], runtime)
            profile_id = _oracle_source(rule_id)
            rule_invocations.append(
                {
                    "rule_id": rule_id,
                    "status": "passed",
                    **oracle_rule_audit_metadata(rule_id),
                    "target": (
                        recognition_worker["invocation"]["target"]
                        if profile_id == "recognition_2_1_27"
                        else calculation_rule_receipts[rule_id]["target"]
                        if rule_id in calculation_rule_receipts
                        else worker["invocation"]["target"]
                        if profile_id == "calculation_2_2_0_p1"
                        else "business_api.semantic_parity_producers"
                    ),
                    "result_hash": canonical_hash(selected),
                }
            )
        binding = {
            "source_content_hash": scenario["active_source_manifest"]["content_hash"],
            "project_master_revision": scenario["project_master_revision"],
            "project_master_manifest": scenario["project_master_manifest"],
            "cost_code_dict_revision": scenario["cost_code_dict_revision"],
            **scenario["release_identity"],
        }
        evidence = {
            "schema_version": SCHEMA_VERSION,
            "execution_path": "legacy_canonical_pure",
            "input_binding": binding,
            "oracle_profile_hash": profile_hash,
            "composite_oracle": {
                "recognition": recognition_identity,
                "calculation": calculation_identity,
                "calculation_execution_receipts": dict(
                    calculation_rule_receipts
                ),
                "widget_oracles": widget_oracle_bindings,
                "payment_d221_023_approved_override_receipt": (
                    widget_oracle_bindings["payment"][
                        "input_descriptors"
                    ]["payment_d221_023_approved_override"]["payload"]
                ),
                "cost_code_display_oracle": cost_code_display_binding,
                "approved_override_receipt": finance_override_receipt,
                "database_binding_sha256": db_binding["binding_sha256"],
                "database_components": {
                    name: {
                        "bytes": component["bytes"],
                        "sha256": component["sha256"],
                    }
                    for name, component in db_binding["components"].items()
                },
            },
            "canonical_raw_sha256": _sha256(artifact_path),
            "rule_invocations": rule_invocations,
            "differential_fixtures": fixtures,
            "leaf_rows": worker["leaf_rows"],
            "operations": operations,
            "operation_transport_profiles": {
                operation: "current_cloud_architecture"
                for operation in operations
            },
            "views": views,
            "view_oracle_sources": view_oracle_sources,
            "fixture_oracle_sources": {
                fixture_id: _fixture_oracle_source(
                    fixture_id,
                    CLOUD_FIXTURE_EVIDENCE[fixture_id],
                    view_oracle_sources,
                )
                for fixture_id in fixtures
            },
            "independent_oracles": {
                "financial": finance,
                "split": split,
            },
        }
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(evidence, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
        return 0
    except OracleWorkerExecutionError as exc:
        print(
            json.dumps(
                {
                    "ready": False,
                    "error_code": str(exc),
                    "child_outcome": exc.child_outcome,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 2
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ready": False, "error_code": str(exc).split(":", 1)[0]}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
