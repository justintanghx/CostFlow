#!/usr/bin/env python3
"""Execute the 2.2.2 full-cloud authority terminal against disposable staging.

The executor derives every matrix identity from the shipping source contracts.
The input manifest may provide deterministic payloads and fixture files, but it
cannot declare results.  Results come from real loopback HTTP calls, PostgreSQL
readback, and the Qt import driver event trace.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, Protocol
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.authority_mutation_scenarios import mutation_scenarios  # noqa: E402
from business_api.file_imports import PARSER_VERSION, parse_import_path  # noqa: E402
from business_api.jobs import KNOWN_JOB_TYPES  # noqa: E402
from business_api.models import UserContext  # noqa: E402
from business_api.performance_evidence_binding import (  # noqa: E402
    BusinessPerformanceBindingError,
    collect_all_readiness,
    load_business_performance_binding,
)
from business_api.postgres_mutations import MUTATION_HANDLERS  # noqa: E402
from business_api.postgres_read_models import PostgresReadModelProvider  # noqa: E402
from business_api.ramp_legacy_migration import (  # noqa: E402
    PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA,
    PHASE3_RAMP_STAGING_CONTRACT_ID,
    RampLegacyMigrationError,
    validate_phase3_ramp_focused_staging_receipt,
)
from business_api.ramp_legacy_migration import (  # noqa: E402
    _canonical_hash as _ramp_canonical_hash,
)
from business_api.read_models import build_read_model_envelope  # noqa: E402
from business_api.semantic_parity import _GOLDEN_SPLIT_FIXTURE  # noqa: E402
from business_api.semantic_parity_producers import CLOUD_VIEW_PATHS  # noqa: E402
from business_api.source_identity import record_id_for_key  # noqa: E402
from costflow.constants import SOURCE_SPEED_LARK  # noqa: E402
from costflow.integrations.source_ingestion import (  # noqa: E402
    SOURCE_TO_EXPECTED_SHEETS,
)
from costflow.services.business_api_source_imports import (  # noqa: E402
    BUSINESS_FILE_IMPORT_TYPES,
    SOURCE_FILE_IMPORT_TYPES,
)
from scripts.phase9_full_cloud_authority_ui_driver import (  # noqa: E402
    DriverContractError,
    _environment_name,
    local_compute_probe_contract,
)
from scripts.phase9_runtime_authority_audit import (  # noqa: E402
    build_runtime_authority_report,
)
from scripts.phase9_semantic_parity_cloud_adapter import (  # noqa: E402
    _semantic_runtime_contract,
)
from scripts.phase9_semantic_parity_evidence import (  # noqa: E402
    managed_semantic_loopback_runtime,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    assert_secret_free_command,
    complete_red_evidence,
    enforce_red_evidence_completeness,
    load_terminal_dsn,
    safe_error_payload,
    safe_evidence_value,
    safe_subprocess_evidence,
    sanitize_exception_message,
)

SCHEMA = "costflow.full_cloud_authority_terminal.v1"
MACHINE_SCHEMA = "costflow.staging_machine_evidence.v1"
RECEIPT_SCHEMA = "costflow.authority_ui_driver_receipt.v1"
JOB_RECEIPT_SCHEMA = "costflow.authority_job_receipts.v1"
RELEASE_VERSION = "2.2.2"
CANONICAL_SNAPSHOT_ROW_COUNT = 30_685
RAMP_FOCUSED_RECEIPT_SCHEMA = PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA
IMPORT_FIXTURE_SET_SCHEMA = "costflow.full_cloud_import_fixture_set.v1"
REAL_UI_DRIVER_MODULE = "scripts.phase9_full_cloud_authority_ui_driver"
REAL_UI_DRIVER_PATH = ROOT / "scripts" / "phase9_full_cloud_authority_ui_driver.py"


def collect_readiness_diagnostics(
    expected_ids: Sequence[str],
    validator: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Collect the FULL-CLOUD family's finite readiness inventory."""
    return collect_all_readiness(
        family="FULL-CLOUD",
        expected_ids=expected_ids,
        validator=validator,
    )


RAMP_FORM_INPUTS = {
    "other_ramp": {
        "row_count": 3_100,
        "file_sha256": "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6",
    },
    "construction_ramp": {
        "row_count": 520,
        "file_sha256": "e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa",
    },
}
_SHIPPING_LOCAL_AUTHORITY_EXCLUDES = (
    "costflow.recovery",
    "costflow.services.cost_code_override_service",
    "costflow.services.local_rescue_service",
    "costflow.services.reconcile",
    "costflow.services.sync_driver",
    "costflow.services.sync_engine",
    "costflow.views.conflict_inbox_dialog",
    "costflow.views.dead_queue_dialog",
    "costflow.views.local_rescue_dialog",
    "costflow.views.reconcile_dialog",
)
_SHIPPING_LOCAL_AUTHORITY_MODULES = frozenset(
    {
        "costflow.recovery",
        "costflow.services.cost_code_override_service",
        "costflow.services.local_rescue_service",
        "costflow.services.reconcile",
        "costflow.services.sync_driver",
        "costflow.services.sync_engine",
    }
)
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_DISPOSABLE_DATABASE_PREFIXES = ("costflow_staging", "costflow_semantic_")
_HEX40 = frozenset("0123456789abcdef")
_HEX64 = frozenset("0123456789abcdef")
_IMPORT_EVENTS = ("preview_ready", "confirm_submitted", "confirmed")
_QUEUE_COUNT_KEYS = (
    "queued",
    "leased",
    "running",
    "failed",
    "succeeded",
    "dead",
    "done",
    "cancelled",
)
_ACTIVE_QUEUE_STATES = ("queued", "leased", "running", "failed")
_TERMINAL_QUEUE_STATES = ("succeeded", "dead", "done", "cancelled")
_IMPORT_AUTHORITY_COUNTERS = (
    "shared_business_reads",
    "shared_business_writes",
    "fallbacks",
    "outbox_rows",
    "shared_compute",
    "sync_engine_calls",
    "local_compute_calls",
)
_TRACE_COUNTERS = (
    *_IMPORT_AUTHORITY_COUNTERS,
    "offline_old_data_displayed",
)
_FORBIDDEN_LOCAL_EVENTS = {
    "shared_business_read",
    "shared_business_write",
    "local_fallback",
    "sync_queue_enqueue",
    "shared_business_compute",
    "offline_old_data_displayed",
    "offline_edit_enabled",
}
_CALLER_RESULT_FIELDS = {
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
DIFFERENCE_CLASSES = (
    "UNCHANGED",
    "APPROVED_CHANGE",
    "KNOWN_BUG_FIXED",
    "OBSOLETE_LOCAL_ARCHITECTURE",
    "MISSING_OR_DRIFTED",
    "UNRESOLVED",
)


class TerminalInputError(RuntimeError):
    """Raised before any staging action when the contract is incomplete."""


class TerminalExecutionError(RuntimeError):
    """Raised when real runtime evidence fails closed."""

    def __init__(
        self,
        message: str,
        *,
        item_id: str = "",
        original_error_type: str = "",
        original_error_message: str = "",
        child_outcome: Mapping[str, Any] | None = None,
        diagnostic: Mapping[str, Any] | None = None,
        first_failure_code_location: str = "",
    ) -> None:
        super().__init__(message)
        self.item_id = item_id
        self.original_error_type = original_error_type
        self.original_error_message = original_error_message
        self.child_outcome = dict(child_outcome or {})
        self.diagnostic = dict(diagnostic or {})
        self.first_failure_code_location = str(first_failure_code_location)


def _error_evidence(item_id: str, error: BaseException) -> dict[str, object]:
    evidence = complete_red_evidence(
        str(getattr(error, "item_id", "") or item_id),
        error,
        field="terminal_execution",
        expected={"status": "passed"},
        provenance={"producer": "full_cloud_authority_terminal", "item": item_id},
        first_failure_code_location=(
            "scripts/phase9_full_cloud_authority_terminal.py:_error_evidence"
        ),
        classification=str(getattr(error, "classification", "") or "EVIDENCE_METHOD_RED"),
    )
    return evidence


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_hex(value: Any, length: int) -> bool:
    text = str(value or "").strip().lower()
    accepted = _HEX40 if length == 40 else _HEX64
    return len(text) == length and set(text) <= accepted


def source_contract() -> dict[str, Any]:
    """Return exact matrix identities from imported production registries."""
    imports = sorted(set(SOURCE_FILE_IMPORT_TYPES.values()) | BUSINESS_FILE_IMPORT_TYPES)
    mutations = [
        {"operation": operation, "entity_type": entity_type}
        for operation, entity_type in sorted(MUTATION_HANDLERS)
    ]
    jobs = sorted(KNOWN_JOB_TYPES)
    views = sorted(CLOUD_VIEW_PATHS)
    fixture_keys = {(row["operation"], row["entity_type"]) for row in mutation_scenarios()}
    if (len(imports), len(jobs), len(views)) != (11, 10, 14) or fixture_keys != set(MUTATION_HANDLERS):
        raise TerminalInputError("source_contract_cardinality_drift")
    currencies = {str(_GOLDEN_SPLIT_FIXTURE["normalized_source"].get("currency") or "").strip()}
    if currencies != {"USD"}:
        raise TerminalInputError("currency_authority_unresolved")
    return {
        "imports": imports,
        "mutations": mutations,
        "jobs": jobs,
        "views": views,
        "view_paths": {key: CLOUD_VIEW_PATHS[key] for key in views},
        "currency_authority": currencies.pop(),
        "difference_classes": list(DIFFERENCE_CLASSES),
        "cardinality": {
            "imports": len(imports),
            "mutations": len(mutations),
            "jobs": len(jobs),
            "views": len(views),
        },
    }


def _shipping_registry_binding() -> dict[str, Any]:
    contract = source_contract()
    return {
        "contract_sha256": _canonical_sha(contract),
        "cardinality": dict(contract["cardinality"]),
    }


def _fixed_ui_driver_descriptor() -> dict[str, Any]:
    path = REAL_UI_DRIVER_PATH.resolve()
    if not path.is_file():
        raise TerminalInputError("ui_driver_missing")
    return {
        "module": REAL_UI_DRIVER_MODULE,
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "cwd": str(ROOT),
    }


def _ramp_staging_contract_descriptor(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError("ramp_staging_contract_invalid") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"contract_id", "legacy_snapshot_sha256"}
        or payload.get("contract_id") != PHASE3_RAMP_STAGING_CONTRACT_ID
        or not _is_hex(payload.get("legacy_snapshot_sha256"), 64)
    ):
        raise TerminalInputError("ramp_staging_contract_invalid")
    resolved = path.resolve()
    return {
        "path": str(resolved),
        "bytes": resolved.stat().st_size,
        "sha256": _sha256(resolved),
        "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": str(payload["legacy_snapshot_sha256"]).lower(),
    }


def _validated_ramp_staging_contract(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise TerminalInputError("ramp_staging_contract_missing")
    path = Path(str(raw.get("path") or ""))
    descriptor = _ramp_staging_contract_descriptor(path)
    if raw != descriptor:
        raise TerminalInputError("ramp_staging_contract_binding_mismatch")
    return descriptor


def _ramp_contract_payload(descriptor: dict[str, Any]) -> dict[str, str]:
    return {
        "contract_id": str(descriptor["contract_id"]),
        "legacy_snapshot_sha256": str(descriptor["legacy_snapshot_sha256"]),
    }


def _validate_ramp_focused_receipt(
    *,
    payload: dict[str, Any],
    contract: dict[str, str],
    binding: dict[str, Any],
    expected_form: str,
) -> dict[str, Any]:
    try:
        validated = validate_phase3_ramp_focused_staging_receipt(
            contract=contract,
            receipt=payload,
            expected_binding=binding,
        )
    except (RampLegacyMigrationError, TypeError, ValueError) as exc:
        raise TerminalInputError(f"ramp_receipt_invalid:{expected_form}") from exc
    if str(validated.get("form_key") or "") != expected_form:
        raise TerminalInputError(f"ramp_receipt_invalid:{expected_form}")
    return validated


def _ramp_receipt_descriptor(
    path: Path,
    *,
    expected_form: str,
    binding: dict[str, Any],
    contract: dict[str, str],
) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError(f"ramp_receipt_invalid:{expected_form}") from exc
    if not isinstance(payload, dict):
        raise TerminalInputError(f"ramp_receipt_invalid:{expected_form}")
    validated = _validate_ramp_focused_receipt(
        payload=payload,
        contract=contract,
        binding=binding,
        expected_form=expected_form,
    )
    resolved = path.resolve()
    return {
        "form_key": expected_form,
        "path": str(resolved),
        "bytes": resolved.stat().st_size,
        "sha256": _sha256(resolved),
        "schema": RAMP_FOCUSED_RECEIPT_SCHEMA,
        "validated_receipt": validated,
    }


def _validated_ramp_receipts(
    raw: Any,
    *,
    binding: dict[str, Any],
    contract: dict[str, str],
) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, list):
        raise TerminalInputError("ramp_receipts_missing")
    rows = [row for row in raw if isinstance(row, dict)]
    if len(rows) != len(raw):
        raise TerminalInputError("ramp_receipts_invalid")
    by_form = {str(row.get("form_key") or ""): row for row in rows}
    if len(by_form) != 2 or set(by_form) != set(RAMP_FORM_INPUTS):
        raise TerminalInputError("ramp_receipts_matrix_mismatch")
    validated: dict[str, dict[str, Any]] = {}
    for form_key in RAMP_FORM_INPUTS:
        row = by_form[form_key]
        path = Path(str(row.get("path") or ""))
        descriptor = _ramp_receipt_descriptor(
            path,
            expected_form=form_key,
            binding=binding,
            contract=contract,
        )
        try:
            declared_bytes = int(row.get("bytes"))
        except (TypeError, ValueError):
            raise TerminalInputError(f"ramp_receipt_invalid:{form_key}") from None
        if (
            row.get("schema") != descriptor["schema"]
            or declared_bytes != descriptor["bytes"]
            or str(row.get("sha256") or "").strip().lower() != descriptor["sha256"]
            or Path(str(row.get("path") or "")).resolve() != Path(descriptor["path"])
        ):
            raise TerminalInputError(f"ramp_receipt_invalid:{form_key}")
        validated[form_key] = descriptor
    return validated


def _ast_call_names(node: ast.AST) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        name = ""
        if isinstance(child.func, ast.Attribute):
            name = child.func.attr
        elif isinstance(child.func, ast.Name):
            name = child.func.id
        if name:
            calls.append((name, int(getattr(child, "lineno", 0) or 0)))
    return calls


def _source_function(
    root: Path,
    relative_path: str,
    function_name: str,
    *,
    class_name: str = "",
) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, dict[str, Any]]:
    path = (root / relative_path).resolve()
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise TerminalExecutionError("shipping_entry_source_unreadable") from exc
    parent: ast.AST = tree
    if class_name:
        classes = [
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name
        ]
        if len(classes) != 1:
            raise TerminalExecutionError("shipping_entry_class_missing")
        parent = classes[0]
    matches = [
        node
        for node in getattr(parent, "body", ())
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name
    ]
    if len(matches) != 1:
        raise TerminalExecutionError("shipping_entry_function_missing")
    return matches[0], {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "class": class_name or None,
        "function": function_name,
    }


def _top_level_guard_contract(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    guard_call: str,
    required_body_calls: frozenset[str],
    protected_call: str,
) -> bool:
    calls = _ast_call_names(node)
    protected_lines = [line for name, line in calls if name == protected_call]
    for statement in node.body:
        if not isinstance(statement, ast.If):
            continue
        test_calls = {name for name, _line in _ast_call_names(statement.test)}
        body_calls = {name for name, _line in _ast_call_names(statement)}
        if guard_call not in test_calls:
            continue
        if not statement.body or not isinstance(statement.body[-1], ast.Return):
            continue
        if not required_body_calls <= body_calls:
            continue
        if protected_lines and int(statement.lineno) >= min(protected_lines):
            continue
        return True
    return False


def _first_executable_call(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> str:
    for statement in node.body:
        if (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            continue
        calls = _ast_call_names(statement)
        return calls[0][0] if calls else ""
    return ""


def _shipping_entry_authority_receipt(root: Path) -> dict[str, Any]:
    editing, editing_source = _source_function(
        root,
        "costflow/app/controllers/editing.py",
        "_v2_on_cell_edited",
        class_name="EditingMixin",
    )
    refresh, refresh_source = _source_function(
        root,
        "costflow/app/controllers/grid_controller.py",
        "_v2_refresh_grid",
        class_name="GridMixin",
    )
    main, main_source = _source_function(
        root,
        "costflow/app/main_window.py",
        "main",
    )
    checks = {
        "cloud_edit_guard_precedes_local_edit": _top_level_guard_contract(
            editing,
            guard_call="_v2_cloud_authority_active",
            required_body_calls=frozenset(
                {
                    "_v2_submit_authoritative_cell_edit",
                    "_v2_reject_local_business_authority",
                }
            ),
            protected_call="_v2_on_cell_edited_impl",
        ),
        "cloud_view_guard_precedes_local_grid": _top_level_guard_contract(
            refresh,
            guard_call="_v2_cloud_authority_active",
            required_body_calls=frozenset({"_v2_request_authoritative_view"}),
            protected_call="_v2_grid_gather_ctx",
        ),
    }
    main_calls = _ast_call_names(main)
    login_lines = [line for name, line in main_calls if name == "_run_startup_login_gate"]
    show_lines = [line for name, line in main_calls if name == "show"]
    login_guards = [
        statement
        for statement in main.body
        if isinstance(statement, ast.If)
        and "_run_startup_login_gate" in {name for name, _line in _ast_call_names(statement.test)}
        and statement.body
        and isinstance(statement.body[-1], ast.Return)
    ]
    checks["login_gate_precedes_window_show"] = bool(
        login_guards and login_lines and show_lines and min(login_lines) < min(show_lines)
    )

    guarded_local_methods = (
        ("costflow/app/controllers/analysis.py", "AnalysisMixin", "_v2_analysis_overrides"),
        (
            "costflow/app/controllers/analysis.py",
            "AnalysisMixin",
            "_v2_analysis_overrides_uncached",
        ),
        (
            "costflow/app/controllers/analysis.py",
            "AnalysisMixin",
            "_v2_save_analysis_override",
        ),
        (
            "costflow/app/controllers/analysis.py",
            "AnalysisMixin",
            "_v2_cost_code_override_service",
        ),
        (
            "costflow/app/controllers/analysis.py",
            "AnalysisMixin",
            "_v2_save_cost_code_override",
        ),
        (
            "costflow/app/controllers/grid_controller.py",
            "GridMixin",
            "_v2_cost_code_overrides_fp",
        ),
    )
    sources = {row["path"]: row for row in (editing_source, refresh_source, main_source)}
    for path, class_name, function_name in guarded_local_methods:
        method, source = _source_function(
            root,
            path,
            function_name,
            class_name=class_name,
        )
        sources[source["path"]] = source
        checks[f"{class_name}.{function_name}"] = (
            _first_executable_call(method) == "_v2_assert_local_analysis_authority_allowed"
        )
    if not all(checks.values()):
        raise TerminalExecutionError("shipping_entry_authority_guard_drift")
    return {
        "passed": True,
        "checks": checks,
        "sources": sorted(sources.values(), key=lambda row: row["path"]),
    }


def _shipping_reachability_receipt() -> dict[str, Any]:
    spec_path = (ROOT / "CostFlow.spec").resolve()
    try:
        source = spec_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(spec_path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise TerminalExecutionError("shipping_reachability_spec_unreadable") from exc
    declared_excludes: tuple[str, ...] | None = None
    filter_bound = False
    analysis_bound = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_CLOUD_AUTHORITY_SHIPPING_EXCLUDES"
            for target in node.targets
        ):
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError):
                value = None
            if isinstance(value, tuple) and all(isinstance(item, str) for item in value):
                declared_excludes = value
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "collect_submodules":
                package = (
                    node.args[0].value
                    if node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    else ""
                )
                filter_bound = filter_bound or (
                    package == "costflow"
                    and any(
                        keyword.arg == "filter"
                        and isinstance(keyword.value, ast.Name)
                        and keyword.value.id == "_include_shipping_submodule"
                        for keyword in node.keywords
                    )
                )
            elif node.func.id == "Analysis":
                analysis_bound = analysis_bound or any(
                    keyword.arg == "excludes"
                    and isinstance(keyword.value, ast.Name)
                    and keyword.value.id == "excludes"
                    for keyword in node.keywords
                )
    if (
        declared_excludes != _SHIPPING_LOCAL_AUTHORITY_EXCLUDES
        or not filter_bound
        or not analysis_bound
        or "*_CLOUD_AUTHORITY_SHIPPING_EXCLUDES" not in source
    ):
        raise TerminalExecutionError("shipping_reachability_contract_drift")
    entry_authority = _shipping_entry_authority_receipt(ROOT)
    runtime_report = build_runtime_authority_report(ROOT)
    runtime_payload = runtime_report.to_dict()
    runtime_payload.pop("generated_at", None)
    reachable_local_modules = sorted(_SHIPPING_LOCAL_AUTHORITY_MODULES - set(declared_excludes))
    sync_engine_reachable = "costflow.services.sync_engine" in reachable_local_modules
    local_authority_reachable = bool(
        reachable_local_modules
        or runtime_report.local_raw_source_findings
        or not runtime_report.ready
        or not entry_authority["passed"]
    )
    if sync_engine_reachable or local_authority_reachable:
        raise TerminalExecutionError("shipping_local_authority_reachable")
    return {
        "passed": True,
        "spec": {
            "path": str(spec_path),
            "bytes": spec_path.stat().st_size,
            "sha256": _sha256(spec_path),
        },
        "excluded_modules": list(declared_excludes),
        "reachable_local_authority_modules": reachable_local_modules,
        "collect_submodules_filter_bound": True,
        "analysis_excludes_bound": True,
        "entry_authority": entry_authority,
        "runtime_authority_audit": {
            "ready": runtime_report.ready,
            "blocking_issues": list(runtime_report.blocking_issues),
            "local_raw_source_findings": [
                {
                    "path": finding.path,
                    "function": finding.function,
                    "token": finding.token,
                    "line": finding.line,
                }
                for finding in runtime_report.local_raw_source_findings
            ],
            "contract_sha256": _canonical_sha(runtime_payload),
        },
        "sync_engine_shipping_reachable": sync_engine_reachable,
        "local_authority_shipping_reachable": local_authority_reachable,
    }


def unresolved_contract(*, reason: str) -> dict[str, Any]:
    """Return complete source-derived receipts without claiming runtime execution."""
    detail = str(reason or "runtime_fixture_unavailable").strip()
    contract = source_contract()

    def receipt(**identity: str) -> dict[str, Any]:
        return {
            **identity,
            "classification": "UNRESOLVED",
            "status": "unresolved",
            "reason": detail,
        }

    return {
        "schema": SCHEMA,
        "ready": False,
        "terminal_status": "unresolved",
        "execution_performed": False,
        "evidence_role": "unresolved_contract_only",
        "source_contract": contract,
        "receipts": {
            "imports": [receipt(import_type=item) for item in contract["imports"]],
            "mutations": [receipt(**item) for item in contract["mutations"]],
            "jobs": [receipt(job_type=item) for item in contract["jobs"]],
            "views": [receipt(view_key=item) for item in contract["views"]],
        },
        "blocking_failures": [detail],
    }


def _assert_output_path_available(path: Path) -> None:
    if path.exists():
        raise TerminalInputError("terminal_output_exists")


def _fixture_workbook_bytes(rows_by_sheet: dict[str, list[list[object]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, rows in rows_by_sheet.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _fixture_ramp_zip() -> bytes:
    output = BytesIO()
    csv_output = StringIO(newline="")
    writer = csv.writer(csv_output)
    writer.writerow(
        [
            "Transaction Date",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Memo",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
            "User",
            "Card Last 4",
            "Merchant Name",
            "Amount",
        ]
    )
    writer.writerow(
        [
            "2026-05-31",
            "789 Pine Ave",
            "Yes",
            "https://receipts.example.test/fixture/1",
            "Material",
            "Supplies",
            "04-02-0010",
            "Concrete",
            "Alice",
            "1234",
            "Store",
            "300",
        ]
    )
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("ramp.csv", csv_output.getvalue())
    return output.getvalue()


def _fixture_speed_lark_workbook() -> bytes:
    rows_by_sheet: dict[str, list[list[object]]] = {}
    for index, sheet_name in enumerate(SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]):
        rows: list[list[object]] = [["Request No.", "Status", *[f"H{i}" for i in range(3, 130)]]]
        if index == 0:
            rows.append(["REQ-1", "Approved", *([""] * 127)])
        rows_by_sheet[sheet_name] = rows
    return _fixture_workbook_bytes(rows_by_sheet)


def _import_fixture_factories() -> dict[str, tuple[str, Any]]:
    return {
        "source_speed_lark": ("speed.xlsx", _fixture_speed_lark_workbook),
        "source_payment_lark": (
            "payment.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Payment Request 2026": [
                        ["Request No.", "Level"],
                        ["202602130135", "Entity Expense"],
                    ]
                }
            ),
        ),
        "source_ramp": ("ramp.zip", _fixture_ramp_zip),
        "project_master": (
            "projects.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Projects": [
                        ["Project ID", "Project Number", "Project Name"],
                        ["p1", "P-1", "Project One"],
                    ]
                }
            ),
        ),
        "vendor_master": (
            "vendors.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Vendors": [
                        ["Vendor ID", "Vendor Number", "Vendor Name", "Scope of Work"],
                        ["v1", "V-1", "Vendor One", "Concrete"],
                    ]
                }
            ),
        ),
        "off_process_cost": (
            "costs.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Costs": [
                        ["Project ID", "Project Name", "Cost Code", "Amount", "Item"],
                        ["p1", "Project One", "04-02-0010", 12, "Permit"],
                    ]
                }
            ),
        ),
        "worker_roster": (
            "workers.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Workers": [
                        ["Name", "Trade", "Hour Rate", "Cost Code"],
                        ["John", "Framing", 45, "06-11-0010"],
                    ]
                }
            ),
        ),
        "project_area": (
            "area.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Area": [
                        [
                            "Name",
                            "Notes",
                            "Remarks",
                            "Parent items",
                            "Scope of Work",
                            "Project",
                        ],
                        ["Lot Size", "9615 SF", "", "Unit", "", "Project One"],
                    ]
                }
            ),
        ),
        "contract_ledger": (
            "contracts.xlsx",
            lambda: _fixture_workbook_bytes(
                {
                    "Contracts": [
                        [
                            "Project",
                            "Scope of Work",
                            "Vendor",
                            "Awarded",
                            "Awarded Bidder",
                            "Amount",
                        ],
                        ["Project One", "Concrete", "Vendor One", 1, "Vendor One", 1000],
                    ]
                }
            ),
        ),
        "project_budget": (
            "budget.xlsx",
            lambda: _fixture_workbook_bytes(
                {"P-1": [["Cost Code", "Budget Amount"], ["04-02-0010", 100]]}
            ),
        ),
        "cost_code_dict": (
            "codes.xlsx",
            lambda: _fixture_workbook_bytes(
                {"Codes": [["Scope"], ["Cost Code", "Description"], ["04-02-0010", "Concrete"]]}
            ),
        ),
    }


def _stable_fixture_rows_sha256(rows: list[dict[str, Any]]) -> str:
    volatile = {"source_artifact_path", "imported_at", "updated_at"}
    normalized = [{key: value for key, value in row.items() if key not in volatile} for row in rows]
    return hashlib.sha256(
        json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def prepare_import_fixture_set(output_dir: Path) -> dict[str, Any]:
    """Generate and parse the exact 11-import FULL-CLOUD fixture matrix."""

    _create_fresh_output_dir(output_dir)
    fixture_dir = output_dir / "fixtures"
    fixture_dir.mkdir()
    contract = source_contract()
    factories = _import_fixture_factories()
    if set(factories) != set(contract["imports"]):
        raise TerminalInputError("import_fixture_factory_matrix_mismatch")
    imports: list[dict[str, Any]] = []
    for import_type in contract["imports"]:
        filename, factory = factories[import_type]
        fixture = fixture_dir / filename
        fixture.write_bytes(factory())
        ramp_contract = (
            {
                "import_mode": "snapshot",
                "form_key": "other_ramp",
                "snapshot_mode": "complete_form",
                "identity_version": "ramp.identity.v2",
            }
            if import_type == "source_ramp"
            else {}
        )
        try:
            parsed = parse_import_path(
                import_type=import_type,
                filename=filename,
                upload_path=str(fixture),
                **ramp_contract,
            )
        except Exception as exc:
            raise TerminalInputError(f"generated_import_fixture_invalid:{import_type}") from exc
        if len(parsed.rows) != 1:
            raise TerminalInputError(f"generated_import_fixture_invalid:{import_type}")
        imports.append(
            {
                "import_type": import_type,
                "file": str(fixture.resolve()),
                "filename": filename,
                "bytes": fixture.stat().st_size,
                "sha256": _sha256(fixture),
                "parsed_row_count": len(parsed.rows),
                "parsed_rows_sha256": _stable_fixture_rows_sha256(parsed.rows),
                **ramp_contract,
            }
        )
    manifest = {
        "schema": IMPORT_FIXTURE_SET_SCHEMA,
        "parser_version": PARSER_VERSION,
        "shipping_registry": _shipping_registry_binding(),
        "imports": imports,
    }
    manifest_path = output_dir / "fixture-manifest.json"
    with manifest_path.open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    return manifest


def _create_fresh_output_dir(path: Path) -> None:
    _assert_output_path_available(path)
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise TerminalInputError("terminal_output_exists") from None
    except OSError:
        raise TerminalInputError("terminal_output_create_failed") from None


def _assert_clean_checkout(
    binding: dict[str, Any],
    *,
    root: Path = ROOT,
) -> None:
    if not root.is_dir():
        raise TerminalInputError("checkout_root_invalid")

    def read(*arguments: str) -> str:
        command = ["git", "-C", str(root), *arguments]
        assert_secret_free_command(command)
        try:
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            raise TerminalInputError("checkout_git_read_failed") from None
        if int(result.returncode) != 0:
            raise TerminalInputError("checkout_git_read_failed")
        return str(result.stdout or "").strip()

    commit = read("rev-parse", "HEAD").lower()
    tree = read("rev-parse", "HEAD^{tree}").lower()
    status = read("status", "--porcelain=v1", "--untracked-files=all")
    if status:
        raise TerminalInputError("checkout_not_clean")
    if commit != str(binding.get("commit") or "").strip().lower():
        raise TerminalInputError("checkout_commit_mismatch")
    if tree != str(binding.get("tree") or "").strip().lower():
        raise TerminalInputError("checkout_tree_mismatch")


def _release_binding(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise TerminalInputError("release_binding_invalid")
    archive_text = str(raw.get("source_archive_path") or "").strip()
    hash_fields = (
        "source_archive_sha256",
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    )
    try:
        snapshot_rows = int(raw.get("canonical_snapshot_row_count"))
    except (TypeError, ValueError):
        raise TerminalInputError("release_binding_invalid") from None
    normalized: dict[str, Any] = {
        "release_version": str(raw.get("release_version") or "").strip(),
        "commit": str(raw.get("commit") or "").strip().lower(),
        "tree": str(raw.get("tree") or "").strip().lower(),
        "source_archive_path": archive_text,
        **{field: str(raw.get(field) or "").strip().lower() for field in hash_fields},
        "canonical_snapshot_row_count": snapshot_rows,
    }
    if (
        normalized["release_version"] != RELEASE_VERSION
        or not _is_hex(normalized["commit"], 40)
        or not _is_hex(normalized["tree"], 40)
        or not archive_text
        or any(not _is_hex(normalized[field], 64) for field in hash_fields)
        or snapshot_rows != CANONICAL_SNAPSHOT_ROW_COUNT
    ):
        raise TerminalInputError("release_binding_invalid")
    archive = Path(archive_text)
    if not archive.is_file() or _sha256(archive) != normalized["source_archive_sha256"]:
        raise TerminalInputError("source_binding_invalid")
    normalized["source_archive_path"] = str(archive.resolve())
    return normalized


def _mutation_prepare_key(operation: str, entity_type: str) -> str:
    return f"{operation}|{entity_type}"


def _bound_import_fixture_manifest(
    raw: Any,
    *,
    binding: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict) or set(raw) != {"path", "sha256"}:
        raise TerminalInputError("fixture_manifest_descriptor_invalid")
    path = Path(str(raw.get("path") or ""))
    declared = str(raw.get("sha256") or "").strip().lower()
    if (
        not path.is_file()
        or not _is_hex(declared, 64)
        or declared != binding["fixture_manifest_sha256"]
        or _sha256(path) != declared
    ):
        raise TerminalInputError("fixture_manifest_hash_mismatch")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError("fixture_manifest_invalid") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"schema", "parser_version", "shipping_registry", "imports"}
        or payload.get("schema") != IMPORT_FIXTURE_SET_SCHEMA
        or payload.get("parser_version") != PARSER_VERSION
        or payload.get("shipping_registry") != _shipping_registry_binding()
        or not isinstance(payload.get("imports"), list)
    ):
        raise TerminalInputError("fixture_manifest_invalid")
    expected_imports = set(source_contract()["imports"])
    rows: dict[str, dict[str, Any]] = {}
    common_fields = {
        "import_type",
        "file",
        "filename",
        "bytes",
        "sha256",
        "parsed_row_count",
        "parsed_rows_sha256",
    }
    ramp_fields = {"import_mode", "form_key", "snapshot_mode", "identity_version"}
    for item in payload["imports"]:
        row = dict(item) if isinstance(item, dict) else {}
        import_type = str(row.get("import_type") or "")
        expected_fields = common_fields | (ramp_fields if import_type == "source_ramp" else set())
        if set(row) != expected_fields or import_type in rows:
            raise TerminalInputError("fixture_manifest_invalid")
        fixture = Path(str(row.get("file") or ""))
        filename = str(row.get("filename") or "")
        declared_fixture = str(row.get("sha256") or "").strip().lower()
        parsed_rows_sha256 = str(row.get("parsed_rows_sha256") or "").strip().lower()
        try:
            expected_bytes = int(row.get("bytes"))
            expected_rows = int(row.get("parsed_row_count"))
        except (TypeError, ValueError):
            raise TerminalInputError("fixture_manifest_invalid") from None
        if (
            import_type not in expected_imports
            or not filename
            or not fixture.is_file()
            or fixture.stat().st_size != expected_bytes
            or not _is_hex(declared_fixture, 64)
            or _sha256(fixture) != declared_fixture
            or not _is_hex(parsed_rows_sha256, 64)
        ):
            raise TerminalInputError(f"import_fixture_invalid:{import_type}")
        ramp_contract = (
            {field: row[field] for field in ramp_fields} if import_type == "source_ramp" else {}
        )
        try:
            parsed = parse_import_path(
                import_type=import_type,
                filename=filename,
                upload_path=str(fixture),
                **ramp_contract,
            )
        except Exception as exc:
            raise TerminalInputError(f"import_fixture_invalid:{import_type}") from exc
        if (
            len(parsed.rows) != expected_rows
            or _stable_fixture_rows_sha256(parsed.rows) != parsed_rows_sha256
        ):
            raise TerminalInputError(f"import_fixture_invalid:{import_type}")
        rows[import_type] = row
    if set(rows) != expected_imports:
        raise TerminalInputError("prepare_import_matrix_mismatch")
    return rows


def _bound_import_fixture_inputs(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, Mapping):
        raise TerminalInputError("prepare_inputs_invalid")
    expected_imports = set(source_contract()["imports"])
    if set(raw) != expected_imports:
        raise TerminalInputError("prepare_import_matrix_mismatch")
    rows: dict[str, dict[str, Any]] = {}
    for import_type in source_contract()["imports"]:
        value = raw.get(import_type)
        row = dict(value) if isinstance(value, Mapping) else {}
        fixture = Path(str(row.get("file") or ""))
        declared = str(row.get("sha256") or "").strip().lower()
        try:
            expected_bytes = int(row.get("bytes"))
            expected_rows = int(row.get("parsed_row_count"))
        except (TypeError, ValueError):
            raise TerminalInputError(f"prepare_import_input_invalid:{import_type}") from None
        parsed_rows_sha256 = str(row.get("parsed_rows_sha256") or "").strip().lower()
        if (
            not fixture.is_file()
            or fixture.stat().st_size != expected_bytes
            or not _is_hex(declared, 64)
            or _sha256(fixture) != declared
            or not _is_hex(parsed_rows_sha256, 64)
        ):
            raise TerminalInputError(f"import_fixture_invalid:{import_type}")
        ramp_contract = (
            {
                key: row[key]
                for key in ("import_mode", "form_key", "snapshot_mode", "identity_version")
            }
            if import_type == "source_ramp"
            else {}
        )
        try:
            parsed = parse_import_path(
                import_type=import_type,
                filename=str(row.get("filename") or ""),
                upload_path=str(fixture),
                **ramp_contract,
            )
        except Exception as exc:
            raise TerminalInputError(f"import_fixture_invalid:{import_type}") from exc
        if (
            len(parsed.rows) != expected_rows
            or _stable_fixture_rows_sha256(parsed.rows) != parsed_rows_sha256
        ):
            raise TerminalInputError(f"import_fixture_invalid:{import_type}")
        rows[import_type] = row
    return rows


def _current_business_release_binding(
    business_scenario_path: Path,
    business_gate_path: Path,
    source_archive_path: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    try:
        formal = load_business_performance_binding(
            business_scenario_path,
            business_gate_path,
        )
    except BusinessPerformanceBindingError as exc:
        raise TerminalInputError(f"formal_business_binding_invalid:{exc}") from None
    raw_binding = formal.get("binding")
    if not isinstance(raw_binding, Mapping):
        raise TerminalInputError("formal_business_binding_invalid")
    current_binding = dict(raw_binding)
    current_binding.setdefault("canonical_snapshot_row_count", CANONICAL_SNAPSHOT_ROW_COUNT)
    binding = _release_binding(current_binding)
    archive = source_archive_path.resolve(strict=False)
    if (
        not archive.is_file()
        or archive != Path(binding["source_archive_path"]).resolve()
        or _sha256(archive) != binding["source_archive_sha256"]
    ):
        raise TerminalInputError("formal_business_source_archive_mismatch")
    business_evidence = formal.get("business_evidence")
    producer_inputs = (
        business_evidence.get("producer_inputs") if isinstance(business_evidence, Mapping) else None
    )
    fixture_manifest = (
        producer_inputs.get("fixture_manifest") if isinstance(producer_inputs, Mapping) else None
    )
    runtime_contract = (
        producer_inputs.get("cloud_runtime_contract")
        if isinstance(producer_inputs, Mapping)
        else None
    )
    if not isinstance(runtime_contract, Mapping):
        try:
            raw_business_scenario = json.loads(
                business_scenario_path.read_text(encoding="utf-8-sig")
            )
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise TerminalInputError("formal_business_runtime_contract_missing") from exc
        raw_producer_inputs = (
            raw_business_scenario.get("producer_inputs")
            if isinstance(raw_business_scenario, Mapping)
            else None
        )
        runtime_contract = (
            raw_producer_inputs.get("cloud_runtime_contract")
            if isinstance(raw_producer_inputs, Mapping)
            else None
        )
    if not isinstance(runtime_contract, Mapping):
        raise TerminalInputError("formal_business_runtime_contract_missing")
    runtime_path = Path(str(runtime_contract.get("path") or ""))
    runtime_sha256 = str(runtime_contract.get("sha256") or "").strip().lower()
    if (
        not runtime_path.is_file()
        or not _is_hex(runtime_sha256, 64)
        or _sha256(runtime_path) != runtime_sha256
    ):
        raise TerminalInputError("formal_business_runtime_contract_invalid")
    current_runtime = _semantic_runtime_contract(runtime_path)
    if dict(current_runtime.get("release_identity") or {}) != binding:
        raise TerminalInputError("formal_business_runtime_contract_mismatch")
    return (
        binding,
        dict(fixture_manifest) if isinstance(fixture_manifest, Mapping) else None,
        {"path": str(runtime_path.resolve()), "sha256": runtime_sha256},
    )


def _rebind_managed_runtime_contract(
    raw: Any,
    *,
    binding: dict[str, Any],
    runtime: dict[str, Any],
    output_path: Path,
    identity_source: Mapping[str, Any],
) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise TerminalInputError("runtime_contract_descriptor_invalid")
    source = Path(str(raw.get("path") or ""))
    declared = str(raw.get("sha256") or "").strip().lower()
    if not source.is_file() or not _is_hex(declared, 64) or _sha256(source) != declared:
        raise TerminalInputError("runtime_contract_hash_mismatch")
    try:
        payload = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError("runtime_contract_invalid") from exc
    if not isinstance(payload, dict):
        raise TerminalInputError("runtime_contract_invalid")
    identity_path = Path(str(identity_source.get("path") or ""))
    identity_sha256 = str(identity_source.get("sha256") or "").strip().lower()
    if (
        not identity_path.is_file()
        or not _is_hex(identity_sha256, 64)
        or _sha256(identity_path) != identity_sha256
    ):
        raise TerminalInputError("formal_business_runtime_contract_invalid")
    identity_contract = _semantic_runtime_contract(identity_path)
    if (
        dict(identity_contract.get("release_identity") or {}) != binding
        or identity_contract.get("database_fingerprint")
        != binding["database_fingerprint"]
        or identity_contract.get("dsn_env") != payload.get("dsn_env")
        or identity_contract.get("org_id") != payload.get("org_id")
        or identity_contract.get("project_id") != payload.get("project_id")
    ):
        raise TerminalInputError("formal_business_runtime_contract_mismatch")
    rebound = {
        **payload,
        "release_identity": dict(binding),
        "database_fingerprint": binding["database_fingerprint"],
        "identities": dict(identity_contract["identities"]),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as handle:
        json.dump(rebound, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    descriptor = {"path": str(output_path.resolve()), "sha256": _sha256(output_path)}
    identities = identity_contract["identities"]
    rebound_runtime = {
        **runtime,
        "token_a_env": identities["account_a"]["token_env"],
        "token_b_env": identities["account_b"]["token_env"],
        "token_denied_env": identities["denied"]["token_env"],
        "sessions": {
            "a": identities["account_a"]["session_id"],
            "b": identities["account_b"]["session_id"],
            "denied": identities["denied"]["session_id"],
        },
    }
    _managed_runtime_contract_path(descriptor, binding=binding, runtime=rebound_runtime)
    return descriptor


def _rebind_ramp_receipt(
    source_path: Path,
    output_path: Path,
    *,
    expected_form: str,
    binding: dict[str, Any],
    contract: dict[str, str],
) -> Path:
    try:
        payload = json.loads(source_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError(f"ramp_receipt_invalid:{expected_form}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("binding"), Mapping):
        raise TerminalInputError(f"ramp_receipt_invalid:{expected_form}")
    _validate_ramp_focused_receipt(
        payload=dict(payload),
        contract=contract,
        binding=dict(payload["binding"]),
        expected_form=expected_form,
    )
    rebound = {
        **payload,
        "binding": dict(binding),
        "canonical_snapshot_sha256": binding["canonical_snapshot_sha256"],
    }
    rebound.pop("receipt_sha256", None)
    rebound["receipt_sha256"] = _ramp_canonical_hash(
        "ramp.phase3.focused-receipt.v1",
        rebound,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as handle:
        json.dump(rebound, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    _ramp_receipt_descriptor(
        output_path,
        expected_form=expected_form,
        binding=binding,
        contract=contract,
    )
    return output_path


def prepare_scenario(
    seed_path: Path,
    output_path: Path,
    *,
    business_scenario_path: Path,
    business_gate_path: Path,
    source_archive_path: Path,
    ramp_staging_contract_path: Path,
    ramp_receipt_paths: dict[str, Path],
) -> dict[str, Any]:
    """Generate complete scenario identities from shipping registries."""
    _assert_output_path_available(output_path)
    try:
        seed = json.loads(seed_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError("prepare_seed_invalid_json") from exc
    if not isinstance(seed, dict) or seed.get("schema") != SCHEMA:
        raise TerminalInputError("prepare_seed_schema_invalid")
    binding, _business_fixture_manifest, business_runtime_contract = (
        _current_business_release_binding(
            business_scenario_path,
            business_gate_path,
            source_archive_path,
        )
    )
    prepare_inputs = seed.get("prepare_inputs")
    direct_imports = prepare_inputs.get("imports") if isinstance(prepare_inputs, Mapping) else None
    if isinstance(direct_imports, Mapping):
        import_inputs = _bound_import_fixture_inputs(direct_imports)
    elif "imports" in seed:
        if not isinstance(seed.get("imports"), list):
            raise TerminalInputError("prepare_inputs_invalid")
        top_level_imports: dict[str, dict[str, Any]] = {}
        for value in seed["imports"]:
            if not isinstance(value, Mapping):
                raise TerminalInputError("prepare_inputs_invalid")
            row = dict(value)
            import_type = str(row.pop("import_type", "") or "").strip()
            if not import_type or import_type in top_level_imports:
                raise TerminalInputError("prepare_import_matrix_mismatch")
            top_level_imports[import_type] = row
        import_inputs = _bound_import_fixture_inputs(top_level_imports)
    elif isinstance(prepare_inputs, Mapping) and "fixture_manifest" in prepare_inputs:
        fixture_manifest = prepare_inputs.get("fixture_manifest")
        import_inputs = _bound_import_fixture_manifest(
            {
                "path": fixture_manifest.get("path"),
                "sha256": fixture_manifest.get("sha256"),
            }
            if isinstance(fixture_manifest, Mapping)
            else fixture_manifest,
            binding=binding,
        )
    else:
        raise TerminalInputError("prepare_inputs_invalid")
    if not isinstance(import_inputs, dict):
        raise TerminalInputError("prepare_inputs_invalid")
    contract = source_contract()
    expected_imports = set(contract["imports"])
    if set(import_inputs) != expected_imports:
        raise TerminalInputError("prepare_import_matrix_mismatch")

    imports: list[dict[str, Any]] = []
    for identity in contract["imports"]:
        payload = import_inputs[identity]
        if not isinstance(payload, dict) or set(payload) & _CALLER_RESULT_FIELDS:
            raise TerminalInputError(f"prepare_import_input_invalid:{identity}")
        imports.append({"import_type": identity, **dict(payload)})
    mutation_registry = {
        (str(row["operation"]), str(row["entity_type"])): row for row in mutation_scenarios()
    }
    expected_mutation_keys = {
        (row["operation"], row["entity_type"]) for row in contract["mutations"]
    }
    if set(mutation_registry) != expected_mutation_keys:
        raise TerminalInputError("prepare_mutation_registry_mismatch")
    mutations = [
        {
            **identity,
            "request": dict(
                mutation_registry[(identity["operation"], identity["entity_type"])]["request"]
            ),
        }
        for identity in contract["mutations"]
    ]
    jobs = [
        {"job_type": job_type, "request": {"job_type": job_type}} for job_type in contract["jobs"]
    ]

    if set(ramp_receipt_paths) != set(RAMP_FORM_INPUTS):
        raise TerminalInputError("ramp_receipts_matrix_mismatch")
    ramp_staging_contract = _ramp_staging_contract_descriptor(ramp_staging_contract_path)
    ramp_contract = _ramp_contract_payload(ramp_staging_contract)
    rebound_ramp_paths = {
        form_key: _rebind_ramp_receipt(
            ramp_receipt_paths[form_key],
            output_path.with_name(f"{output_path.stem}-{form_key}-receipt.json"),
            expected_form=form_key,
            binding=binding,
            contract=ramp_contract,
        )
        for form_key in RAMP_FORM_INPUTS
    }
    ramp_receipts = [
        _ramp_receipt_descriptor(
            rebound_ramp_paths[form_key],
            expected_form=form_key,
            binding=binding,
            contract=ramp_contract,
        )
        for form_key in RAMP_FORM_INPUTS
    ]
    runtime = seed.get("runtime")
    ui_runtime = seed.get("ui_runtime")
    if not isinstance(runtime, dict) or not isinstance(ui_runtime, dict):
        raise TerminalInputError("prepare_runtime_missing")
    runtime = dict(runtime)
    runtime["managed_runtime_contract"] = _rebind_managed_runtime_contract(
        runtime.get("managed_runtime_contract"),
        binding=binding,
        runtime=runtime,
        output_path=output_path.with_name(f"{output_path.stem}-runtime.json"),
        identity_source=business_runtime_contract,
    )
    rebound_runtime = _semantic_runtime_contract(
        Path(runtime["managed_runtime_contract"]["path"])
    )
    identities = rebound_runtime["identities"]
    runtime["token_a_env"] = identities["account_a"]["token_env"]
    runtime["token_b_env"] = identities["account_b"]["token_env"]
    runtime["token_denied_env"] = identities["denied"]["token_env"]
    runtime["sessions"] = {
        "a": identities["account_a"]["session_id"],
        "b": identities["account_b"]["session_id"],
        "denied": identities["denied"]["session_id"],
    }
    prepared = {
        "schema": SCHEMA,
        "binding": binding,
        "runtime": dict(runtime),
        "ui_runtime": dict(ui_runtime),
        "shipping_registry": _shipping_registry_binding(),
        "ui_driver_binding": _fixed_ui_driver_descriptor(),
        "ramp_staging_contract": ramp_staging_contract,
        "ramp_receipts": ramp_receipts,
        "imports": imports,
        "mutations": mutations,
        "jobs": jobs,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as handle:
        json.dump(prepared, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    return prepared


def _loopback(value: str, *, dsn: bool = False) -> str:
    try:
        parsed = urllib.parse.urlsplit(str(value or "").strip())
        database = urllib.parse.unquote(parsed.path).lstrip("/")
        _ = parsed.port
    except (TypeError, ValueError):
        raise TerminalInputError("authority_target_invalid") from None
    schemes = {"postgres", "postgresql"} if dsn else {"http", "https"}
    if parsed.scheme not in schemes or str(parsed.hostname or "").lower() not in _LOOPBACK:
        raise TerminalInputError("authority_target_not_loopback")
    if dsn and not database.startswith(_DISPOSABLE_DATABASE_PREFIXES):
        raise TerminalInputError("authority_database_not_disposable_staging")
    return value.rstrip("/")


def _exact_rows(
    raw: Any,
    *,
    expected: set[tuple[str, ...]],
    fields: tuple[str, ...],
    label: str,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise TerminalInputError(f"{label}_fixtures_missing")
    rows = [dict(item) for item in raw if isinstance(item, dict)]
    identities = [tuple(str(row.get(field) or "").strip() for field in fields) for row in rows]
    if len(rows) != len(raw) or any(not all(identity) for identity in identities):
        raise TerminalInputError(f"{label}_fixture_identity_invalid")
    if len(identities) != len(set(identities)) or set(identities) != expected:
        raise TerminalInputError(f"{label}_fixture_matrix_mismatch")
    for row in rows:
        forbidden = sorted(set(row) & _CALLER_RESULT_FIELDS)
        if forbidden:
            raise TerminalInputError(f"caller_result_field_forbidden:{label}:{','.join(forbidden)}")
    return rows


@dataclass(frozen=True)
class Scenario:
    binding: dict[str, Any]
    api_url: str
    dsn: str
    token_a: str
    token_b: str
    token_denied: str
    session_a: str
    session_b: str
    session_denied: str
    project_id: str
    ui_account_env: tuple[tuple[str, str], ...]
    imports: list[dict[str, Any]]
    mutations: list[dict[str, Any]]
    jobs: list[dict[str, Any]]
    ui_driver_binding: dict[str, Any]
    ramp_staging_contract: dict[str, Any]
    ramp_receipts: dict[str, dict[str, Any]]
    runtime_contract_path: Path
    runtime_dsn_env: str
    scenario_path: Path = Path()


def _managed_runtime_contract_path(
    raw: Any,
    *,
    binding: dict[str, Any],
    runtime: dict[str, Any],
) -> Path:
    if not isinstance(raw, dict) or set(raw) != {"path", "sha256"}:
        raise TerminalInputError("runtime_contract_descriptor_invalid")
    path = Path(str(raw.get("path") or ""))
    declared = str(raw.get("sha256") or "").strip().lower()
    if not path.is_file() or not _is_hex(declared, 64) or _sha256(path) != declared:
        raise TerminalInputError("runtime_contract_hash_mismatch")
    try:
        contract = _semantic_runtime_contract(path)
    except Exception as exc:
        raise TerminalInputError("runtime_contract_invalid") from exc
    if dict(contract["release_identity"]) != binding:
        raise TerminalInputError("runtime_release_identity_mismatch")
    if contract["database_fingerprint"] != binding["database_fingerprint"]:
        raise TerminalInputError("runtime_database_fingerprint_mismatch")
    if (
        contract["api_url"] != str(runtime.get("api_url") or "").rstrip("/")
        or contract["dsn_env"] != str(runtime.get("dsn_env") or "")
        or contract["project_id"] != str(runtime.get("project_id") or "")
        or set(contract["identities"]) != {"account_a", "account_b", "denied"}
    ):
        raise TerminalInputError("runtime_contract_scope_mismatch")
    expected = {
        "account_a": ("token_a_env", "a"),
        "account_b": ("token_b_env", "b"),
        "denied": ("token_denied_env", "denied"),
    }
    sessions = runtime.get("sessions") if isinstance(runtime.get("sessions"), dict) else {}
    for name, (token_field, session_field) in expected.items():
        identity = contract["identities"][name]
        if identity["token_env"] != str(runtime.get(token_field) or "") or identity[
            "session_id"
        ] != str(sessions.get(session_field) or ""):
            raise TerminalInputError("runtime_contract_identity_mismatch")
    return path.resolve()


def load_scenario(
    path: Path,
    *,
    database_prefixes: tuple[str, ...] = _DISPOSABLE_DATABASE_PREFIXES,
) -> Scenario:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError("scenario_invalid_json") from exc
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise TerminalInputError("scenario_schema_invalid")
    if "ui_driver" in raw or "mutation_setup_driver" in raw:
        raise TerminalInputError("caller_driver_command_forbidden")
    contract = source_contract()
    normalized = _release_binding(raw.get("binding"))
    if raw.get("shipping_registry") != _shipping_registry_binding():
        raise TerminalInputError("shipping_registry_binding_missing")
    fixed_driver = _fixed_ui_driver_descriptor()
    if raw.get("ui_driver_binding") != fixed_driver:
        raise TerminalInputError("ui_driver_binding_invalid")
    ramp_staging_contract = _validated_ramp_staging_contract(raw.get("ramp_staging_contract"))
    ramp_receipts = _validated_ramp_receipts(
        raw.get("ramp_receipts"),
        binding=normalized,
        contract=_ramp_contract_payload(ramp_staging_contract),
    )
    runtime = raw.get("runtime") if isinstance(raw.get("runtime"), dict) else {}
    api_url = _loopback(str(runtime.get("api_url") or ""))
    runtime_contract_path = _managed_runtime_contract_path(
        runtime.get("managed_runtime_contract"),
        binding=normalized,
        runtime=runtime,
    )
    dsn_env = str(runtime.get("dsn_env") or "").strip()
    password_file_env = str(runtime.get("dsn_password_file_env") or "").strip()
    dsn_credential = None
    last_credential_error: TerminalCredentialError | None = None
    for database_prefix in database_prefixes:
        try:
            dsn_credential = load_terminal_dsn(
                dsn_env=dsn_env,
                password_file_env=password_file_env,
                database_prefix=database_prefix,
            )
            break
        except TerminalCredentialError as exc:
            last_credential_error = exc
    if dsn_credential is None:
        raise TerminalInputError(
            (last_credential_error or TerminalCredentialError("terminal_dsn_invalid")).code
        ) from None
    dsn = dsn_credential.value()
    runtime_contract = _semantic_runtime_contract(runtime_contract_path)
    ui_runtime = raw.get("ui_runtime")
    if (
        not isinstance(ui_runtime, dict)
        or not {"org_id", "account_a_env", "account_b_env"} <= set(ui_runtime)
        or str(ui_runtime.get("org_id") or "").strip() != runtime_contract["org_id"]
    ):
        raise TerminalInputError("ui_runtime_account_env_invalid")
    try:
        ui_env_names = {
            "account_a": _environment_name(
                ui_runtime.get("account_a_env"),
                code="ui_runtime_account_env_invalid",
            ),
            "account_b": _environment_name(
                ui_runtime.get("account_b_env"),
                code="ui_runtime_account_env_invalid",
            ),
        }
    except DriverContractError as exc:
        raise TerminalInputError("ui_runtime_account_env_invalid") from exc
    if len({name.casefold() for name in ui_env_names.values()}) != 2:
        raise TerminalInputError("ui_runtime_account_env_invalid")
    ui_account_env = tuple(
        (
            ui_env_names[identity],
            str(runtime_contract["identities"][identity]["user_id"]),
        )
        for identity in ("account_a", "account_b")
    )

    def secret(name: str) -> str:
        env_name = str(runtime.get(name) or "").strip()
        value = str(os.environ.get(env_name) or "").strip() if env_name else ""
        if not value:
            raise TerminalInputError(f"{name}_missing")
        return value

    import_rows = _exact_rows(
        raw.get("imports"),
        expected={(item,) for item in contract["imports"]},
        fields=("import_type",),
        label="import",
    )
    for row in import_rows:
        fixture = Path(str(row.get("file") or ""))
        declared = str(row.get("sha256") or "").strip().lower()
        if not fixture.is_file() or not _is_hex(declared, 64) or _sha256(fixture) != declared:
            raise TerminalInputError(f"import_fixture_invalid:{row['import_type']}")
        import_type = str(row["import_type"])
        import_mode = str(row.get("import_mode") or "incremental").strip().casefold()
        form_key = str(row.get("form_key") or "").strip().casefold()
        snapshot_mode = str(row.get("snapshot_mode") or "").strip().casefold()
        identity_version = str(row.get("identity_version") or "").strip()
        if import_type == "source_ramp":
            if (
                import_mode != "snapshot"
                or snapshot_mode != "complete_form"
                or identity_version != "ramp.identity.v2"
                or form_key not in {"other_ramp", "construction_ramp"}
            ):
                raise TerminalInputError("import_fixture_invalid:source_ramp")
        elif form_key or snapshot_mode or identity_version:
            raise TerminalInputError(f"import_fixture_invalid:{import_type}")
    mutation_rows = _exact_rows(
        raw.get("mutations"),
        expected={(row["operation"], row["entity_type"]) for row in contract["mutations"]},
        fields=("operation", "entity_type"),
        label="mutation",
    )
    if any(not isinstance(row.get("request"), dict) for row in mutation_rows):
        raise TerminalInputError("mutation_request_missing")
    job_rows = _exact_rows(
        raw.get("jobs"),
        expected={(item,) for item in contract["jobs"]},
        fields=("job_type",),
        label="job",
    )
    if any(not isinstance(row.get("request"), dict) for row in job_rows):
        raise TerminalInputError("job_request_missing")
    sessions = runtime.get("sessions") if isinstance(runtime.get("sessions"), dict) else {}
    project_id = str(runtime.get("project_id") or "").strip()
    if not project_id or any(
        not str(sessions.get(key) or "").strip() for key in ("a", "b", "denied")
    ):
        raise TerminalInputError("runtime_scope_incomplete")
    return Scenario(
        scenario_path=path.resolve(),
        binding=normalized,
        api_url=api_url,
        dsn=dsn,
        token_a=secret("token_a_env"),
        token_b=secret("token_b_env"),
        token_denied=secret("token_denied_env"),
        session_a=str(sessions["a"]),
        session_b=str(sessions["b"]),
        session_denied=str(sessions["denied"]),
        project_id=project_id,
        ui_account_env=ui_account_env,
        imports=import_rows,
        mutations=mutation_rows,
        jobs=job_rows,
        ui_driver_binding=fixed_driver,
        ramp_staging_contract=ramp_staging_contract,
        ramp_receipts=ramp_receipts,
        runtime_contract_path=runtime_contract_path,
        runtime_dsn_env=dsn_env,
    )


class HttpPort(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        session_id: str,
        body: dict[str, Any] | None = None,
        idempotency_key: str = "",
        timeout_seconds: float = 60.0,
    ) -> tuple[int, dict[str, Any]]: ...


class PostgresPort(Protocol):
    def queue_counts(self) -> dict[str, int]: ...

    def verify_import(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def verify_phase3_ramp_receipts(
        self,
        receipts: dict[str, dict[str, Any]],
    ) -> dict[str, Any]: ...

    def verify_mutation(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def verify_job(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def verify_view(
        self,
        *,
        view_key: str,
        api_envelope: dict[str, Any],
        project_id: str,
    ) -> dict[str, Any]: ...


class UiDriverPort(Protocol):
    def startup_canary(self) -> dict[str, Any]: ...

    def import_file(self, row: dict[str, Any]) -> dict[str, Any]: ...

    def authority_trace(self) -> list[dict[str, Any]]: ...


class RealHttp:
    def __init__(self, base_url: str) -> None:
        self.base_url = _loopback(base_url)

    def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        session_id: str,
        body: dict[str, Any] | None = None,
        idempotency_key: str = "",
        timeout_seconds: float = 60.0,
    ) -> tuple[int, dict[str, Any]]:
        headers = {
            "Authorization": f"Bearer {token}",
            "X-CostFlow-Actor-Session-Id": session_id,
            "X-CostFlow-Client-Version": RELEASE_VERSION,
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        request = urllib.request.Request(
            self.base_url + path,
            data=None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(  # noqa: S310 loopback
                request,
                timeout=max(0.1, float(timeout_seconds)),
            ) as response:
                raw = response.read()
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = int(exc.code)
        except OSError as exc:
            if isinstance(exc, TimeoutError) or isinstance(
                getattr(exc, "reason", None), TimeoutError
            ):
                raise TerminalExecutionError("staging_http_request_timeout") from exc
            raise TerminalExecutionError("staging_http_request_failed") from exc
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise TerminalExecutionError("staging_http_response_invalid") from exc
        if not isinstance(payload, dict):
            raise TerminalExecutionError("staging_http_response_invalid")
        return status, payload


def _scope_off_process_payload(
    payload: dict[str, Any],
    *,
    project_id: str,
) -> dict[str, Any]:
    """Apply the API endpoint's explicit project scope to direct PG readback."""
    scoped = dict(payload)
    rows = payload.get("rows")
    if isinstance(rows, list):
        clean_project_id = str(project_id or "").strip()
        scoped["rows"] = [
            row
            for row in rows
            if isinstance(row, dict)
            and str(row.get("project_id") or "").strip() == clean_project_id
        ]
    return scoped


class RealPostgres:
    def __init__(self, dsn: str) -> None:
        self.dsn = _loopback(dsn, dsn=True)

    def _one(self, query: str, params: tuple[Any, ...]) -> dict[str, Any]:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise TerminalExecutionError("psycopg_unavailable") from exc
        try:
            with (
                psycopg.connect(self.dsn, row_factory=dict_row) as connection,
                connection.cursor() as cur,
            ):
                cur.execute("set transaction read only")
                cur.execute(query, params)
                row = cur.fetchone()
        except TerminalExecutionError:
            raise
        except Exception as exc:
            raise TerminalExecutionError(
                "staging_postgres_readback_failed",
                original_error_type=type(exc).__name__,
                original_error_message=sanitize_exception_message(exc)[0],
            ) from exc
        if row is None:
            raise TerminalExecutionError("postgres_readback_missing")
        return dict(row)

    def queue_counts(self) -> dict[str, int]:
        row = self._one(
            """select
            count(*) filter(where status='queued')::bigint as queued,
            count(*) filter(where status='leased')::bigint as leased,
            count(*) filter(where status='running')::bigint as running,
            count(*) filter(where status='failed')::bigint as failed,
            count(*) filter(where status='succeeded')::bigint as succeeded,
            count(*) filter(where status='dead')::bigint as dead,
            count(*) filter(where status='done')::bigint as done,
            count(*) filter(where status='cancelled')::bigint as cancelled,
            count(*)::bigint as total,
            count(*) filter(where status not in
              ('queued','leased','running','failed','succeeded','dead','done','cancelled'))::bigint
              as unknown
            from business_compute_jobs""",
            (),
        )
        counts = {key: int(row[key]) for key in _QUEUE_COUNT_KEYS}
        if int(row["unknown"]) != 0 or sum(counts.values()) != int(row["total"]):
            raise TerminalExecutionError("job_queue_counts_invalid")
        return counts

    def verify_import(self, receipt: dict[str, Any]) -> dict[str, Any]:
        if str(receipt.get("import_type") or "") not in SOURCE_FILE_IMPORT_TYPES.values():
            row = self._one(
                """select audit_id,operation_id,entity_type,entity_id,revision
                from business_mutations where audit_id=%s and operation='import'""",
                (str(receipt.get("audit_id") or ""),),
            )
            for field in ("audit_id", "operation_id", "entity_type", "revision"):
                if str(row.get(field) or "") != str(receipt.get(field) or ""):
                    raise TerminalExecutionError(f"import_postgres_{field}_mismatch")
            if str(row.get("entity_id") or "") != str(receipt.get("import_type") or ""):
                raise TerminalExecutionError("import_postgres_type_mismatch")
            return row
        row = self._one(
            """select batch.source_batch_id,batch.source_key,batch.rows_imported,
            batch.revision as batch_revision,
            coalesce(authority.revision,0) as source_revision
            from source_import_batches batch
            left join business_revisions authority
              on authority.entity_key='source_rows:' || batch.source_key
            where batch.source_batch_id=%s""",
            (str(receipt.get("source_batch_id") or ""),),
        )
        if str(row.get("source_key") or "") != str(receipt.get("source_key") or ""):
            raise TerminalExecutionError("import_postgres_source_mismatch")
        if int(row.get("source_revision") or 0) != int(receipt.get("revision") or 0):
            raise TerminalExecutionError("import_postgres_revision_mismatch")
        return row

    def _phase3_affected_rows(
        self,
        expected_rows: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        record_keys = [str(row.get("record_key") or "").strip() for row in expected_rows]
        if not record_keys or any(not value for value in record_keys):
            raise TerminalExecutionError("ramp_phase3_affected_identity_invalid")
        record_ids = [record_id_for_key(value) for value in record_keys]
        row = self._one(
            """
            with expected(record_key,record_id) as (
              select * from unnest(%s::text[],%s::bigint[])
            ),
            split_counts as (
              select expected.record_key,count(*)::bigint as n
              from expected
              join split_rows split on split.org_id='local'
                and coalesce(split.is_deleted,0)=0
                and coalesce(split.is_user_modified,0)=1
                and (
                  split.record_key=expected.record_key
                  or split.record_id=expected.record_id
                )
              group by expected.record_key
            ),
            cell_counts as (
              select expected.record_key,count(*)::bigint as n
              from expected
              join cell_state cell on cell.org_id='local'
                and coalesce(cell.is_deleted,0)=0
                and coalesce(cell.is_user_modified,0)=1
                and cell.record_id=expected.record_id
              group by expected.record_key
            ),
            history_rows as (
              select reference_key from business_audit_history
              union all
              select reference_key from business_adjustment_history
              union all
              select reference_key from business_conflict_history
            ),
            history_counts as (
              select expected.record_key,count(*)::bigint as n
              from expected
              join history_rows history
                on history.reference_key=expected.record_key
              group by expected.record_key
            )
            select coalesce(
              jsonb_agg(
                jsonb_build_object(
                  'record_key',source.record_key,
                  'source_form_key',source.source_form_key,
                  'identity_version',source.identity_version,
                  'occurrence_ordinal',source.occurrence_ordinal,
                  'canonical_content_hash',source.canonical_content_hash,
                  'raw_row_hash',source.raw_row_hash,
                  'is_deleted',source.is_deleted,
                  'retirement_reason',source.retirement_reason,
                  'manual_overlay_count',
                    coalesce(split_counts.n,0)
                    + coalesce(cell_counts.n,0)
                    + coalesce(history_counts.n,0)
                )
                order by source.record_key
              ),
              '[]'::jsonb
            ) as rows
            from expected
            join source_transactions source
              on source.source_key='ramp'
              and source.record_key=expected.record_key
            left join split_counts
              on split_counts.record_key=expected.record_key
            left join cell_counts
              on cell_counts.record_key=expected.record_key
            left join history_counts
              on history_counts.record_key=expected.record_key
            """,
            (record_keys, record_ids),
        )
        rows = row.get("rows")
        if not isinstance(rows, list) or len(rows) != len(record_keys):
            raise TerminalExecutionError("ramp_phase3_affected_readback_missing")
        return [dict(item) for item in rows if isinstance(item, dict)]

    def _phase3_collection_readback(self) -> dict[str, Any]:
        row = self._one(
            """
            select coalesce(
              jsonb_agg(
                jsonb_build_object(
                  'record_key',record_key,
                  'source_form_key',source_form_key,
                  'canonical_content_hash',canonical_content_hash,
                  'is_deleted',is_deleted
                )
                order by record_key
              ),
              '[]'::jsonb
            ) as rows,
            coalesce(
              (
                select revision
                from business_revisions
                where entity_key='source_rows:ramp'
              ),
              0
            ) as source_revision
            from source_transactions
            where source_key='ramp'
            """,
            (),
        )
        rows = row.get("rows")
        if not isinstance(rows, list):
            raise TerminalExecutionError("ramp_phase3_collection_readback_invalid")
        active = [
            dict(item)
            for item in rows
            if isinstance(item, dict) and not bool(item.get("is_deleted"))
        ]
        retired_count = sum(
            1 for item in rows if isinstance(item, dict) and bool(item.get("is_deleted"))
        )
        form_counts: dict[str, int] = {}
        identity: list[tuple[str, str]] = []
        for item in active:
            form_key = str(item.get("source_form_key") or "").strip()
            record_key = str(item.get("record_key") or "").strip()
            content_hash = str(item.get("canonical_content_hash") or "").strip()
            if form_key not in RAMP_FORM_INPUTS or not record_key or not _is_hex(content_hash, 64):
                raise TerminalExecutionError("ramp_phase3_collection_identity_invalid")
            form_counts[form_key] = form_counts.get(form_key, 0) + 1
            identity.append((record_key, content_hash))
        identity.sort()
        return {
            "source_revision": int(row.get("source_revision") or 0),
            "collection_active_count": len(active),
            "collection_retired_count": retired_count,
            "form_active_counts": dict(sorted(form_counts.items())),
            "collection_snapshot_hash": _canonical_sha(
                ["ramp.authoritative-snapshot.v1", identity]
            ),
        }

    def verify_phase3_ramp_receipts(
        self,
        receipts: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        if set(receipts) != set(RAMP_FORM_INPUTS):
            raise TerminalExecutionError("ramp_phase3_receipt_matrix_invalid")
        batch_rows: list[dict[str, Any]] = []
        receipt_payloads: dict[str, dict[str, Any]] = {}
        for form_key in RAMP_FORM_INPUTS:
            descriptor = receipts[form_key]
            payload = descriptor.get("validated_receipt")
            if not isinstance(payload, dict):
                raise TerminalExecutionError(f"ramp_phase3_receipt_payload_missing:{form_key}")
            receipt_payloads[form_key] = payload
            confirm = payload["confirm"]
            preview = payload["preview"]
            staging = payload["phase3_staging_binding"]
            batch = self._one(
                """
                select source_batch_id,source_key,source_form_key,file_sha256,
                  raw_multiset_hash,canonical_multiset_hash,business_changed,
                  receipt_status,revision,raw_json
                from source_import_batches
                where source_batch_id=%s
                """,
                (str(confirm["source_batch_id"]),),
            )
            if (
                str(batch.get("source_key") or "") != "ramp"
                or str(batch.get("source_form_key") or "") != form_key
                or str(batch.get("file_sha256") or "").lower()
                != str(staging["file_sha256"]).lower()
                or str(batch.get("raw_multiset_hash") or "").lower()
                != str(preview["raw_multiset_hash"]).lower()
                or str(batch.get("canonical_multiset_hash") or "").lower()
                != str(preview["canonical_multiset_hash"]).lower()
                or batch.get("business_changed") is not True
                or str(batch.get("receipt_status") or "") != "applied"
                or int(batch.get("revision") or 0) != int(confirm["result_revision"])
            ):
                raise TerminalExecutionError(f"ramp_phase3_batch_readback_mismatch:{form_key}")
            raw_json = batch.get("raw_json")
            stored_receipt = (
                raw_json.get("receipt")
                if isinstance(raw_json, dict) and isinstance(raw_json.get("receipt"), dict)
                else {}
            )
            if stored_receipt.get("authoritative_readback") != confirm["authoritative_readback"]:
                raise TerminalExecutionError(f"ramp_phase3_batch_evidence_mismatch:{form_key}")

            expected_affected = [
                dict(row) for row in confirm["authoritative_readback"]["affected_rows"]
            ]
            actual_affected = {
                str(row.get("record_key") or ""): row
                for row in self._phase3_affected_rows(expected_affected)
            }
            for expected in expected_affected:
                record_key = str(expected.get("record_key") or "")
                actual = actual_affected.get(record_key)
                expected_manual_state = str(expected.get("manual_overlay_state") or "")
                actual_manual_count = int((actual or {}).get("manual_overlay_count") or 0)
                actual_manual_state = (
                    "inactive_due_to_source_retirement"
                    if actual and bool(actual.get("is_deleted")) and actual_manual_count
                    else ("active" if actual_manual_count else "none")
                )
                expected_fields = {
                    "source_form_key": str(expected.get("source_form_key") or ""),
                    "identity_version": str(expected.get("identity_version") or ""),
                    "occurrence_ordinal": int(expected.get("occurrence_ordinal") or 0),
                    "canonical_content_hash": str(expected.get("canonical_content_hash") or ""),
                    "raw_row_hash": str(expected.get("raw_row_hash") or ""),
                    "is_deleted": bool(expected.get("is_deleted")),
                    "retirement_reason": str(expected.get("retirement_reason") or ""),
                }
                actual_fields = {
                    "source_form_key": str((actual or {}).get("source_form_key") or ""),
                    "identity_version": str((actual or {}).get("identity_version") or ""),
                    "occurrence_ordinal": int((actual or {}).get("occurrence_ordinal") or 0),
                    "canonical_content_hash": str(
                        (actual or {}).get("canonical_content_hash") or ""
                    ),
                    "raw_row_hash": str((actual or {}).get("raw_row_hash") or ""),
                    "is_deleted": bool((actual or {}).get("is_deleted")),
                    "retirement_reason": str((actual or {}).get("retirement_reason") or ""),
                }
                if (
                    actual is None
                    or actual_fields != expected_fields
                    or actual_manual_state != expected_manual_state
                ):
                    raise TerminalExecutionError(
                        f"ramp_phase3_affected_readback_mismatch:{form_key}"
                    )
            batch_rows.append(
                {
                    "form_key": form_key,
                    "source_batch_id": str(batch["source_batch_id"]),
                    "revision": int(batch["revision"]),
                    "affected_rows": len(expected_affected),
                    "passed": True,
                }
            )

        latest = max(
            receipt_payloads.values(),
            key=lambda row: int(row["confirm"]["result_revision"]),
        )
        expected_collection = latest["confirm"]["authoritative_readback"]
        collection = self._phase3_collection_readback()
        if int(collection["source_revision"]) != int(latest["confirm"]["result_revision"]) or any(
            collection[field] != expected_collection[field]
            for field in (
                "collection_active_count",
                "collection_retired_count",
                "form_active_counts",
                "collection_snapshot_hash",
            )
        ):
            raise TerminalExecutionError("ramp_phase3_collection_readback_mismatch")
        return {
            "contract": {
                "forms": sorted(receipt_payloads),
                "latest_revision": int(collection["source_revision"]),
            },
            "batches": batch_rows,
            "collection": collection,
            "passed": True,
        }

    def verify_mutation(self, receipt: dict[str, Any]) -> dict[str, Any]:
        row = self._one(
            """select audit_id,operation_id,operation,entity_type,revision,
            authoritative_result,content_hash from business_mutations where audit_id=%s""",
            (str(receipt.get("audit_id") or ""),),
        )
        for field in ("audit_id", "operation_id", "operation", "entity_type", "revision"):
            if str(row.get(field) or "") != str(receipt.get(field) or ""):
                raise TerminalExecutionError(f"mutation_postgres_{field}_mismatch")
        if not row.get("authoritative_result") or not _is_hex(row.get("content_hash"), 64):
            raise TerminalExecutionError("mutation_authoritative_readback_missing")
        return row

    def verify_job(self, receipt: dict[str, Any]) -> dict[str, Any]:
        row = self._one(
            """select job_id,job_type,status,attempts,max_attempts,started_at,
            heartbeat_at,finished_at,output_revision from business_compute_jobs where job_id=%s""",
            (str(receipt.get("job_id") or ""),),
        )
        if str(row.get("job_type") or "") != str(receipt.get("job_type") or ""):
            raise TerminalExecutionError("job_postgres_type_mismatch")
        if str(row.get("status") or "") not in {"succeeded", "done"}:
            raise TerminalExecutionError("job_not_succeeded")
        if int(row.get("attempts") or 0) < 1 or int(row.get("output_revision") or 0) < 1:
            raise TerminalExecutionError("job_lease_or_output_revision_missing")
        return row

    def verify_view(
        self,
        *,
        view_key: str,
        api_envelope: dict[str, Any],
        project_id: str,
    ) -> dict[str, Any]:
        provider = None
        try:
            provider = PostgresReadModelProvider(self.dsn)
        except Exception as exc:
            raise TerminalExecutionError(
                "staging_postgres_readback_failed",
                item_id=f"view:{view_key}",
                original_error_type=type(exc).__name__,
                original_error_message=sanitize_exception_message(exc)[0],
            ) from exc
        try:
            user = UserContext(
                user_id="authority-terminal",
                role="admin",
                project_ids=[project_id],
            )
            project_ids = (project_id,)
            if view_key == "flow":
                direct_payload = provider.flow_projection(project_ids=project_ids, limit=200)
            elif view_key in {"cost_code", "fee_category", "metrics", "supplier", "payment"}:
                direct_payload = provider.analysis_projection(
                    view_key=view_key,
                    project_ids=project_ids,
                    limit=100,
                )
            elif view_key == "cost_code_dict":
                direct_payload = provider.cost_code_dict(limit=200)
            elif view_key == "project_budget":
                direct_payload = provider.project_budget(project_id=project_id, limit=100)
            elif view_key == "contract_ledger":
                direct_payload = provider.contract_ledger(project_ids=project_ids, limit=200)
            elif view_key == "worker_roster":
                direct_payload = provider.worker_roster(limit=200)
            elif view_key == "cost_report":
                direct_payload = provider.cost_report(project_ids=project_ids, limit=100)
            elif view_key == "project_info":
                direct_payload = provider.project_info()
            elif view_key == "cost_summary":
                direct_payload = provider.cost_summary(user=user, project_ids=project_ids)
            elif view_key == "off_process_cost":
                direct_payload = _scope_off_process_payload(
                    provider.off_process_costs(),
                    project_id=project_id,
                )
            else:  # pragma: no cover - guarded by source_contract
                raise TerminalExecutionError(f"view_postgres_dispatch_missing:{view_key}")
        except TerminalExecutionError:
            raise
        except Exception as exc:
            raise TerminalExecutionError(
                "staging_postgres_readback_failed",
                item_id=f"view:{view_key}",
                original_error_type=type(exc).__name__,
                original_error_message=sanitize_exception_message(exc)[0],
            ) from exc
        finally:
            try:
                provider.close()
            except Exception:
                pass
        api_payload = api_envelope.get("payload")
        if not isinstance(api_payload, dict) or api_payload != direct_payload:
            raise TerminalExecutionError(f"view_postgres_payload_mismatch:{view_key}")
        read_model = str(api_envelope.get("read_model") or "").strip()
        scope = api_envelope.get("scope")
        if not read_model or not isinstance(scope, dict):
            raise TerminalExecutionError(f"view_api_envelope_incomplete:{view_key}")
        projection_revision = str(direct_payload.get("projection_revision") or "").strip()
        direct_revision = projection_revision
        if not direct_revision:
            direct_revision = build_read_model_envelope(
                read_model,
                payload=direct_payload,
                scope=scope,
                generated_at=str(api_envelope.get("generated_at") or ""),
            ).snapshot_version
        if direct_revision != api_envelope.get("snapshot_version"):
            raise TerminalExecutionError(
                f"view_postgres_revision_mismatch:{view_key}",
                item_id=f"view:{view_key}",
                diagnostic={
                    "item": f"view:{view_key}",
                    "field": "snapshot_version",
                    "expected": api_envelope.get("snapshot_version"),
                    "actual": direct_revision,
                    "provenance": {
                        "expected": "api_envelope.snapshot_version",
                        "actual": (
                            "postgres_direct_payload.projection_revision"
                            if projection_revision
                            else "generated_direct_envelope.snapshot_version"
                        ),
                    },
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_full_cloud_authority_terminal.py:RealPostgres.verify_view"
                ),
            )
        return {
            "snapshot_version": direct_revision,
            "content_hash": _canonical_sha(direct_payload),
        }


class RealUiDriver:
    def __init__(
        self,
        *,
        scenario_path: Path,
        work_dir: Path,
        binding: dict[str, Any],
        account_env: Sequence[tuple[str, str]],
    ) -> None:
        self.command = (sys.executable, "-m", REAL_UI_DRIVER_MODULE)
        self.scenario_path = scenario_path
        self.work_dir = work_dir
        self.binding = {
            "commit": str(binding["commit"]),
            "tree": str(binding["tree"]),
        }
        self.driver = _fixed_ui_driver_descriptor()
        self.account_env = {
            str(name): str(value)
            for name, value in account_env
        }
        if len(self.account_env) != 2:
            raise TerminalInputError("ui_runtime_account_env_invalid")

    def _run(self, action: str, identity: str = "") -> dict[str, Any]:
        output = (
            self.work_dir / f"ui-{action}-{hashlib.sha256(identity.encode()).hexdigest()[:16]}.json"
        )
        command = [
            *self.command,
            "--action",
            action,
            "--identity",
            identity,
            "--scenario",
            str(self.scenario_path),
            "--output",
            str(output),
        ]
        try:
            assert_secret_free_command(command)
        except TerminalCredentialError as exc:
            raise TerminalExecutionError(exc.code) from None
        try:
            child_timeout = 600 if action == "startup-canary" else 300
            completed = subprocess.run(
                command,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=child_timeout,
                check=False,
                env={**os.environ, **self.account_env},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            child_outcome = safe_subprocess_evidence(
                f"ui:{action}:{identity}",
                stage="ui_driver",
                returncode=None,
                stdout=getattr(exc, "stdout", None),
                stderr=getattr(exc, "stderr", None),
                error=exc,
            )
            child_receipt: dict[str, Any] | None = None
            if output.is_file():
                try:
                    candidate = json.loads(output.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    candidate = None
                if isinstance(candidate, dict):
                    child_receipt = candidate
                    child_outcome["child_output"] = safe_evidence_value(candidate)
            raise TerminalExecutionError(
                f"ui_driver_failed:{action}:{identity}",
                item_id=identity,
                original_error_type=type(exc).__name__,
                original_error_message=str(exc),
                child_outcome=child_outcome,
                diagnostic=(
                    child_receipt.get("diagnostic")
                    if isinstance(child_receipt, dict)
                    and isinstance(child_receipt.get("diagnostic"), Mapping)
                    else {
                        "item": f"{action}:{identity}",
                        "field": "ui_driver_terminal_receipt",
                        "expected": {
                            "returncode": 0,
                            "ready": True,
                            "output_receipt": True,
                        },
                        "actual": {
                            "error_type": type(exc).__name__,
                            "returncode": None,
                            "output_receipt": output.is_file(),
                        },
                        "provenance": {
                            "module": REAL_UI_DRIVER_MODULE,
                            "action": action,
                            "identity": identity,
                        },
                        "blocked_by": [],
                    }
                ),
                first_failure_code_location=str(
                    (
                        child_receipt.get("first_failure_code_location")
                        if isinstance(child_receipt, dict)
                        else ""
                    )
                    or (
                        "scripts/phase9_full_cloud_authority_terminal.py:"
                        "RealUiDriver._run[subprocess]"
                    )
                ),
            ) from None
        child_outcome = safe_subprocess_evidence(
            f"ui:{action}:{identity}",
            stage="ui_driver",
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
        if not output.is_file():
            raise TerminalExecutionError(
                f"ui_driver_failed:{action}:{identity}",
                item_id=identity,
                child_outcome=child_outcome,
                diagnostic={
                    "item": f"{action}:{identity}",
                    "field": "ui_driver_terminal_receipt",
                    "expected": {
                        "returncode": 0,
                        "ready": True,
                        "output_receipt": True,
                    },
                    "actual": {
                        "returncode": completed.returncode,
                        "output_receipt": False,
                    },
                    "provenance": {
                        "module": REAL_UI_DRIVER_MODULE,
                        "action": action,
                        "identity": identity,
                    },
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_full_cloud_authority_terminal.py:"
                    "RealUiDriver._run[missing_output]"
                ),
            )
        try:
            receipt = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise TerminalExecutionError("ui_driver_receipt_invalid") from exc
        if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA:
            raise TerminalExecutionError("ui_driver_receipt_invalid")
        if completed.returncode != 0 or receipt.get("ready") is False:
            raise TerminalExecutionError(
                str(receipt.get("error_code") or f"ui_driver_failed:{action}:{identity}"),
                item_id=str(receipt.get("identity") or identity),
                original_error_type=str(receipt.get("error_type") or "RuntimeError"),
                original_error_message=str(
                    receipt.get("error_detail") or receipt.get("error_code") or ""
                ),
                child_outcome={
                    **child_outcome,
                    "child_output": safe_evidence_value(receipt),
                },
                diagnostic=(
                    receipt.get("diagnostic")
                    if isinstance(receipt.get("diagnostic"), Mapping)
                    else {
                        "item": f"{action}:{identity}",
                        "field": "ui_driver_terminal_receipt",
                        "expected": {
                            "returncode": 0,
                            "ready": True,
                        },
                        "actual": {
                            "returncode": completed.returncode,
                            "ready": receipt.get("ready"),
                            "error_code": receipt.get("error_code"),
                        },
                        "provenance": {
                            "module": REAL_UI_DRIVER_MODULE,
                            "action": action,
                            "identity": identity,
                        },
                        "blocked_by": [],
                    }
                ),
                first_failure_code_location=str(
                    receipt.get("first_failure_code_location")
                    or (
                        "scripts/phase9_full_cloud_authority_terminal.py:"
                        "RealUiDriver._run[child_red]"
                    )
                ),
            )
        if receipt.get("driver") != self.driver:
            raise TerminalExecutionError("ui_driver_identity_mismatch")
        if receipt.get("runtime_binding") != self.binding:
            raise TerminalExecutionError("ui_driver_runtime_binding_mismatch")
        return receipt

    def startup_canary(self) -> dict[str, Any]:
        receipt = self._run("startup-canary")
        if (
            receipt.get("action") != "startup-canary"
            or receipt.get("ready") is not True
            or receipt.get("permission_snapshot_state") != "ready"
        ):
            raise TerminalExecutionError("ui_startup_canary_incomplete")
        return receipt

    def import_file(self, row: dict[str, Any]) -> dict[str, Any]:
        identity = str(row["import_type"])
        receipt = self._run("import", identity)
        events = [
            str(item.get("event") or "")
            for item in receipt.get("events", [])
            if isinstance(item, dict)
        ]
        if receipt.get("import_type") != identity or tuple(events) != _IMPORT_EVENTS:
            raise TerminalExecutionError(f"import_ui_lifecycle_incomplete:{identity}")
        fields = ["run_id", "operation_id", "revision"]
        if identity in SOURCE_FILE_IMPORT_TYPES.values():
            fields.extend(("source_batch_id", "source_key"))
        else:
            fields.extend(("audit_id", "entity_type"))
        for field in fields:
            if receipt.get(field) in (None, ""):
                raise TerminalExecutionError(f"import_ui_receipt_missing:{identity}:{field}")
        return receipt

    def authority_trace(self) -> list[dict[str, Any]]:
        receipt = self._run("authority-trace")
        events = receipt.get("events")
        if (
            not isinstance(events, list)
            or not events
            or not all(isinstance(item, dict) for item in events)
        ):
            raise TerminalExecutionError("authority_trace_missing")
        return [dict(item) for item in events]


def _collect_real_mutation_receipts(
    scenario: Scenario,
    http: HttpPort,
    *,
    authority_trace: list[dict[str, Any]],
    run_id: str,
) -> dict[str, Any]:
    """Run the complete shipping-mutation staging collector."""
    try:
        from scripts.phase9_authority_mutation_scenarios import (
            RealFixturePreparer,
            RealMutationPostgres,
            _setup_driver,
            run_mutation_terminal,
        )
    except ImportError as exc:  # pragma: no cover - terminal environment gate
        raise TerminalExecutionError("mutation_receipt_runtime_unavailable") from exc
    try:
        raw = json.loads(scenario.scenario_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise TerminalExecutionError("mutation_setup_scenario_invalid") from None
    try:
        with tempfile.TemporaryDirectory(prefix="costflow-authority-mutations-") as temp:
            work_dir = Path(temp)
            return run_mutation_terminal(
                scenario,
                http=http,
                postgres=RealMutationPostgres(scenario.dsn),
                preparer=RealFixturePreparer(
                    _setup_driver(raw),
                    scenario_path=scenario.scenario_path,
                    work_dir=work_dir,
                ),
                authority_trace=authority_trace,
                run_id=f"{run_id}:mutations",
            )
    except TerminalExecutionError:
        raise
    except Exception:
        raise TerminalExecutionError("mutation_receipt_collection_failed") from None


async def _collect_real_job_receipts_async(
    scenario: Scenario,
    http: HttpPort,
    *,
    run_id: str,
    job_timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    """Run the existing real ten-job collector in the disposable terminal DB."""
    try:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        from scripts.phase9_authority_job_receipts import (
            _cleanup_dsn,
            collect_job_matrix,
        )
    except ImportError as exc:  # pragma: no cover - terminal environment gate
        raise TerminalExecutionError("job_receipt_runtime_unavailable") from exc
    try:
        connection = await AsyncConnection.connect(scenario.dsn, row_factory=dict_row)
    except Exception:
        raise TerminalExecutionError("job_receipt_postgres_connection_failed") from None
    try:
        fixture_connection = await AsyncConnection.connect(
            _cleanup_dsn(scenario.dsn),
            row_factory=dict_row,
        )
    except Exception:
        await connection.close()
        raise TerminalExecutionError("job_receipt_cleanup_connection_failed") from None
    try:
        return await collect_job_matrix(
            scenario,
            http=http,
            connection=connection,
            fixture_connection=fixture_connection,
            run_id=f"{run_id}:jobs",
            job_timeout_seconds=job_timeout_seconds,
        )
    except TerminalExecutionError:
        raise
    except Exception as exc:
        sanitized_message, _ = sanitize_exception_message(exc)
        raise TerminalExecutionError(
            "job_receipt_collection_failed",
            original_error_type=type(exc).__name__,
            original_error_message=sanitized_message,
            diagnostic={
                "item": "job_receipt_collection",
                "field": "collector",
                "expected": {"ready": True},
                "actual": {"error_type": type(exc).__name__},
                "provenance": {
                    "producer": "_collect_real_job_receipts_async",
                    "run_id": run_id,
                },
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_full_cloud_authority_terminal.py:"
                "_collect_real_job_receipts_async[collect_job_matrix]"
            ),
        ) from exc
    finally:
        await fixture_connection.close()
        await connection.close()


def _collect_real_job_receipts(
    scenario: Scenario,
    http: HttpPort,
    *,
    run_id: str,
    job_timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(
        _collect_real_job_receipts_async(
            scenario,
            http,
            run_id=run_id,
            job_timeout_seconds=job_timeout_seconds,
        )
    )


def _job_rows_from_actual_receipts(
    payload: dict[str, Any],
    *,
    binding: dict[str, str],
    expected_jobs: list[str],
) -> list[dict[str, Any]]:
    """Consume the real receipt matrix without trusting its declared summary."""
    from scripts.phase9_authority_job_receipts import verify_job_matrix

    if payload.get("schema") != JOB_RECEIPT_SCHEMA or payload.get("binding") != binding:
        raise TerminalExecutionError("job_receipt_binding_invalid")
    raw_rows = payload.get("receipts")
    if not isinstance(raw_rows, list) or any(not isinstance(row, dict) for row in raw_rows):
        raise TerminalExecutionError("job_receipt_matrix_invalid")
    rows = [dict(row) for row in raw_rows]
    identities = [str(row.get("job_type") or "").strip() for row in rows]
    if (
        len(identities) != len(set(identities))
        or set(identities) != set(expected_jobs)
        or len(rows) != len(expected_jobs)
    ):
        raise TerminalExecutionError("job_receipt_matrix_invalid")
    try:
        summary = verify_job_matrix(rows)
    except (TypeError, ValueError, OverflowError):
        raise TerminalExecutionError("job_receipt_matrix_invalid") from None
    if payload.get("summary") != summary:
        raise TerminalExecutionError("job_receipt_summary_invalid")

    terminal_rows: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda item: str(item["job_type"])):
        success = row.get("success") if isinstance(row.get("success"), dict) else {}
        fault = row.get("fault_probe") if isinstance(row.get("fault_probe"), dict) else {}
        leases = fault.get("lease_receipts")
        lease_rows = leases if isinstance(leases, list) else []
        max_attempts = int(fault.get("max_attempts") or 0)
        lease = bool(
            success.get("lease_verified") is True
            and max_attempts >= 2
            and len(lease_rows) == max_attempts
            and all(
                isinstance(item, dict) and item.get("lease_verified") is True for item in lease_rows
            )
        )
        retry = fault.get("retry_verified") is True
        dead_letter = fault.get("dead_letter_verified") is True
        output_revision = int(success.get("output_revision") or 0)
        postgres_roundtrip = bool(
            success.get("job_id")
            and success.get("status") == "succeeded"
            and success.get("audit_verified") is True
        )
        passed = verify_job_matrix([row])["passed"] == 1
        terminal_row = {
            "job_type": row["job_type"],
            "postgres_roundtrip": postgres_roundtrip,
            "lease": lease,
            "retry": retry,
            "retry_verified": retry,
            "dead_letter": dead_letter,
            "dead_letter_verified": dead_letter,
            "output_revision": output_revision >= 1,
            "success_job_id": str(success.get("job_id") or ""),
            "fault_job_id": str(fault.get("job_id") or ""),
            "attempts": int(fault.get("attempts") or 0),
            "max_attempts": max_attempts,
            "matrix_ready": summary["ready"] is True,
            "passed": passed,
            "receipt": row,
        }
        if not passed:
            terminal_row["classification"] = str(row.get("classification") or "AUTHORITY_VIOLATION")
        terminal_rows.append(terminal_row)
    return terminal_rows


def _view_receipts(
    http: HttpPort,
    postgres: PostgresPort,
    scenario: Scenario,
) -> list[dict[str, Any]]:
    rows = []
    for view_key in sorted(CLOUD_VIEW_PATHS):
        try:
            path = str(CLOUD_VIEW_PATHS[view_key]).format(project_id=scenario.project_id)
            clients = []
            for label, token, session in (
                ("host", scenario.token_a, scenario.session_a),
                ("windows_sandbox", scenario.token_b, scenario.session_b),
            ):
                status, payload = http.request("GET", path, token=token, session_id=session)
                if status != 200:
                    detail = (
                        payload.get("detail")
                        if isinstance(payload.get("detail"), Mapping)
                        else payload
                    )
                    code = str(detail.get("code") or "") if isinstance(detail, Mapping) else ""
                    message = (
                        str(detail.get("message") or "") if isinstance(detail, Mapping) else ""
                    )
                    raise TerminalExecutionError(
                        f"view_http_failed:{view_key}:{label}",
                        diagnostic={
                            "item": f"view:{view_key}",
                            "field": "http_status",
                            "expected": {"status": 200},
                            "actual": {
                                "status_code": int(status),
                                "code": safe_evidence_value(code),
                                "message": safe_evidence_value(message),
                            },
                            "provenance": {
                                "producer": "_view_receipts",
                                "client": label,
                                "path": path,
                            },
                            "blocked_by": [],
                        },
                        first_failure_code_location=(
                            "scripts/phase9_full_cloud_authority_terminal.py:"
                            "_view_receipts[http_status]"
                        ),
                    )
                revision = str(payload.get("snapshot_version") or "").strip()
                pg_receipt = postgres.verify_view(
                    view_key=view_key,
                    api_envelope=payload,
                    project_id=scenario.project_id,
                )
                content_hash = str(pg_receipt.get("content_hash") or "").strip().lower()
                if (
                    not revision
                    or revision != pg_receipt.get("snapshot_version")
                    or not _is_hex(content_hash, 64)
                ):
                    raise TerminalExecutionError(f"view_revision_hash_missing:{view_key}:{label}")
                clients.append(
                    {
                        "context": label,
                        "revision": revision,
                        "content_hash": content_hash,
                        "postgres_receipt": pg_receipt,
                    }
                )
            if (
                clients[0]["revision"] != clients[1]["revision"]
                or clients[0]["content_hash"] != clients[1]["content_hash"]
            ):
                raise TerminalExecutionError(f"view_dual_client_mismatch:{view_key}")
            rows.append(
                {
                    "view_key": view_key,
                    "clients": clients,
                    "postgres_roundtrip": True,
                    "passed": True,
                }
            )
        except Exception as exc:
            rows.append(
                {
                    "view_key": view_key,
                    "passed": False,
                    "error": _error_evidence(f"view:{view_key}", exc),
                }
            )
    return rows


def _one_trace_event(events: list[dict[str, Any]], event_name: str) -> dict[str, Any]:
    matches = [row for row in events if str(row.get("event") or "") == event_name]
    if len(matches) != 1:
        raise TerminalExecutionError(f"authority_trace_event_count:{event_name}:{len(matches)}")
    return matches[0]


def _validate_local_compute_probe(raw: Any) -> dict[str, Any]:
    expected = local_compute_probe_contract()
    if not isinstance(raw, dict) or set(raw) != {
        *expected,
        "instrumented_ids",
        "uncovered_ids",
        "covered_categories",
        "call_counts",
        "category_call_counts",
    }:
        raise TerminalExecutionError("local_compute_probe_schema_invalid")
    if any(raw.get(key) != value for key, value in expected.items()):
        raise TerminalExecutionError("local_compute_probe_contract_drift")

    expected_ids = expected["expected_ids"]
    required_categories = expected["required_categories"]
    instrumented_ids = raw.get("instrumented_ids")
    uncovered_ids = raw.get("uncovered_ids")
    covered_categories = raw.get("covered_categories")
    call_counts = raw.get("call_counts")
    category_counts = raw.get("category_call_counts")
    if (
        instrumented_ids != expected_ids
        or uncovered_ids != []
        or covered_categories != sorted(required_categories)
    ):
        raise TerminalExecutionError("local_compute_probe_coverage_incomplete")
    if (
        not isinstance(call_counts, dict)
        or set(call_counts) != set(expected_ids)
        or not isinstance(category_counts, dict)
        or set(category_counts) != set(required_categories)
    ):
        raise TerminalExecutionError("local_compute_probe_count_schema_invalid")
    if any(
        not isinstance(value, int) or isinstance(value, bool) or value < 0
        for value in (*call_counts.values(), *category_counts.values())
    ):
        raise TerminalExecutionError("local_compute_probe_count_invalid")
    if any(call_counts.values()) or any(category_counts.values()):
        raise TerminalExecutionError("local_compute_callable_nonzero")
    return raw


def _validate_import_authority_counters(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != {
        *_IMPORT_AUTHORITY_COUNTERS,
        "sqlite_write_guard",
        "local_compute_probe",
    }:
        raise TerminalExecutionError("import_authority_counter_schema_invalid")
    local_compute_probe = _validate_local_compute_probe(raw["local_compute_probe"])
    if any(
        not isinstance(raw[key], int) or isinstance(raw[key], bool) or raw[key] != 0
        for key in _IMPORT_AUTHORITY_COUNTERS
    ):
        raise TerminalExecutionError("import_local_authority_counter_nonzero")
    if raw["sqlite_write_guard"] is not True:
        raise TerminalExecutionError("import_sqlite_write_guard_missing")
    if raw["local_compute_calls"] != sum(local_compute_probe["call_counts"].values()):
        raise TerminalExecutionError("import_local_compute_counter_mismatch")
    return raw


def _validate_authority_trace(
    events: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    lifecycle = [str(row.get("event") or "") for row in events]
    if not lifecycle or lifecycle[0] != "authority_trace_started":
        raise TerminalExecutionError("authority_trace_start_missing")
    if lifecycle[-1] != "authority_trace_finished":
        raise TerminalExecutionError("authority_trace_finish_missing")
    if (
        lifecycle.count("authority_trace_started") != 1
        or lifecycle.count("authority_trace_finished") != 1
    ):
        raise TerminalExecutionError("authority_trace_lifecycle_duplicated")

    counter_event = _one_trace_event(events, "authority_counter_snapshot")
    counters = counter_event.get("counters")
    if not isinstance(counters, dict) or set(counters) != {
        *_TRACE_COUNTERS,
        "offline_edit_enabled",
        "sqlite_write_guard",
        "local_compute_probe",
    }:
        raise TerminalExecutionError("authority_counter_schema_invalid")
    local_compute_probe = _validate_local_compute_probe(counters["local_compute_probe"])
    if any(
        not isinstance(counters[key], int) or isinstance(counters[key], bool) or counters[key] != 0
        for key in _TRACE_COUNTERS
    ):
        raise TerminalExecutionError("local_authority_counter_nonzero")
    if counters["local_compute_calls"] != sum(local_compute_probe["call_counts"].values()):
        raise TerminalExecutionError("local_compute_counter_mismatch")
    if counters["offline_edit_enabled"] is not False:
        raise TerminalExecutionError("offline_edit_enabled")
    if counters["sqlite_write_guard"] is not True:
        raise TerminalExecutionError("sqlite_write_guard_missing")

    client_rows = [row for row in events if str(row.get("event") or "") == "client_snapshot"]
    if len(client_rows) != 2 or {row.get("context") for row in client_rows} != {
        "host",
        "windows_sandbox",
    }:
        raise TerminalExecutionError("authority_client_snapshots_invalid")
    if len({str(row.get("account_id") or "") for row in client_rows}) != 2:
        raise TerminalExecutionError("authority_client_accounts_not_distinct")
    if len({str(row.get("cache_id") or "") for row in client_rows}) != 2:
        raise TerminalExecutionError("authority_client_caches_not_isolated")
    for field in ("account_id", "cache_id", "scope", "revision", "content_hash"):
        if any(not str(row.get(field) or "").strip() for row in client_rows):
            raise TerminalExecutionError(f"authority_client_snapshot_missing:{field}")
    if any(not _is_hex(row.get("content_hash"), 64) for row in client_rows):
        raise TerminalExecutionError("authority_client_hash_invalid")
    if len({str(row["scope"]) for row in client_rows}) != 1:
        raise TerminalExecutionError("authority_client_scope_mismatch")
    if len({str(row["revision"]) for row in client_rows}) != 1:
        raise TerminalExecutionError("authority_client_revision_mismatch")
    if len({str(row["content_hash"]) for row in client_rows}) != 1:
        raise TerminalExecutionError("authority_client_hash_mismatch")

    delivery = _one_trace_event(events, "sse_delivery")
    reconnect = _one_trace_event(events, "last_event_id_reconnect")
    recovery = _one_trace_event(events, "missed_event_recovery")
    event_id = str(delivery.get("event_id") or "").strip()
    if (
        not event_id
        or str(delivery.get("source_revision") or "") != str(delivery.get("target_revision") or "")
        or str(delivery.get("source_hash") or "") != str(delivery.get("target_hash") or "")
        or not _is_hex(delivery.get("source_hash"), 64)
    ):
        raise TerminalExecutionError("authority_sse_delivery_invalid")
    if (
        str(reconnect.get("requested_last_event_id") or "").strip() != event_id
        or not str(reconnect.get("first_replayed_event_id") or "").strip()
        or str(reconnect.get("first_replayed_event_id") or "").strip() == event_id
    ):
        raise TerminalExecutionError("authority_last_event_id_reconnect_invalid")
    authoritative_hash = str(recovery.get("authoritative_hash") or "").strip()
    if (
        not _is_hex(authoritative_hash, 64)
        or str(recovery.get("recovered_hash") or "").strip() != authoritative_hash
        or str(recovery.get("stale_hash") or "").strip() == authoritative_hash
    ):
        raise TerminalExecutionError("authority_missed_event_recovery_invalid")

    dual = {
        "contexts": ["host", "windows_sandbox"],
        "accounts": 2,
        "isolated_caches": True,
        "same_scope": True,
        "same_revision": True,
        "same_content_hash": True,
        "sse_propagation": True,
        "last_event_id_reconnect": True,
        "missed_event_recovery": True,
        "reported_as_isolated_windows": True,
        "passed": True,
        "trace_sha256": _canonical_sha(events),
    }
    local = {
        **{key: counters[key] for key in _TRACE_COUNTERS},
        "offline_edit_enabled": counters["offline_edit_enabled"],
        "sqlite_write_guard": counters["sqlite_write_guard"],
        "local_compute_probe": local_compute_probe,
        "passed": True,
        "trace_sha256": _canonical_sha(events),
    }
    runtime_counters = {
        "sync_engine_calls": counters["sync_engine_calls"],
        "local_compute_calls": counters["local_compute_calls"],
        "sync_queue_rows": counters["outbox_rows"],
        "local_compute_probe": local_compute_probe,
        "passed": True,
        "trace_sha256": _canonical_sha(events),
    }
    return dual, local, runtime_counters


def _write_machine(
    path: Path, *, evidence_type: str, binding: dict[str, str], section: dict[str, Any], ready: bool
) -> dict[str, Any]:
    payload = {
        "schema": MACHINE_SCHEMA,
        "evidence_type": evidence_type,
        "release_version": RELEASE_VERSION,
        "terminal_status": "passed" if ready else "failed",
        "ready": ready,
        "binding": binding,
        "section": section,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return {"label": evidence_type, "path": str(path), "sha256": _sha256(path)}


def _write_terminal_failure(
    output_dir: Path,
    *,
    binding: Mapping[str, Any],
    error: BaseException,
) -> None:
    """Persist a valid-input terminal failure before the parent returns."""

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "full-cloud-authority-terminal.json"
    if manifest_path.exists():
        return
    detail = _error_evidence("full_cloud_terminal", error)
    contract = source_contract()
    expected_ids = [
        *[f"import:{item}" for item in contract["imports"]],
        *[f"mutation:{row['operation']}:{row['entity_type']}" for row in contract["mutations"]],
        *[f"job:{item}" for item in contract["jobs"]],
        "job_queue_drain",
        *[f"view:{item}" for item in contract["views"]],
        "shipping_reachability",
        "ramp_focused_receipts",
        "authority_trace",
        "authority_trace_validation",
    ]
    manifest = {
        "schema": SCHEMA,
        "ready": False,
        "terminal_status": "failed",
        "binding": dict(binding),
        "source_contract": contract,
        "sections": {},
        "artifacts": {},
        "blocking_failures": [f"full_cloud_terminal:{detail['stable_error_code']}"],
        "failure_details": [detail],
        "coverage": {
            "expected_ids": expected_ids,
            "visited_ids": [],
            "missing_ids": expected_ids,
            "extra_ids": [],
            "failed_ids": ["full_cloud_terminal"],
            "blocked_ids": [],
            "collect_all": False,
        },
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def run_terminal(
    scenario: Scenario,
    *,
    output_dir: Path,
    http: HttpPort,
    postgres: PostgresPort,
    ui: UiDriverPort,
    job_timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    _create_fresh_output_dir(output_dir)
    contract = source_contract()
    run_id = f"authority-{scenario.binding['commit'][:8]}-{int(time.time())}"
    import_rows = []
    mutation_rows = []
    job_rows = []
    views: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    dual_evidence: dict[str, Any] = {}
    local_evidence: dict[str, Any] = {}
    runtime_counter_evidence: dict[str, Any] = {}
    shipping_evidence: dict[str, Any] = {}
    ramp_postgres_evidence: dict[str, Any] = {}
    failures: list[str] = []
    failure_details: list[dict[str, Any]] = []
    startup_canary: dict[str, Any] = {}
    job_drain_evidence: dict[str, Any] = {}
    mutation_pump_evidence: dict[str, Any] = {
        "passed": False,
        "rounds": [],
        "round_count": 0,
        "request_count": 0,
        "idle_round_count": 0,
        "executed_job_count": 0,
        "status_request_count": 0,
        "timeout_reconciled_count": 0,
        "initial_counts": None,
        "last_counts": None,
    }
    allowed_fault_dead_ids: set[str] = set()

    try:
        shipping_evidence = _shipping_reachability_receipt()
    except Exception as exc:
        detail = _error_evidence("shipping_reachability", exc)
        failure_details.append(detail)
        failures.append(f"shipping_reachability:{detail['stable_error_code']}")

    try:
        verifier = getattr(postgres, "verify_phase3_ramp_receipts", None)
        if not callable(verifier):
            raise TerminalExecutionError("ramp_phase3_postgres_verifier_missing")
        ramp_postgres_evidence = verifier(scenario.ramp_receipts)
        if ramp_postgres_evidence.get("passed") is not True:
            raise TerminalExecutionError("ramp_phase3_postgres_verification_red")
    except Exception as exc:
        detail = _error_evidence("ramp_focused_receipts", exc)
        failure_details.append(detail)
        failures.append(f"ramp_focused_receipts:{detail['stable_error_code']}")

    try:
        startup_canary = ui.startup_canary()
    except Exception as exc:
        detail = _error_evidence("shared_startup_canary", exc)
        failure_details.append(detail)
        failures.append(f"shared_startup_canary:{detail['stable_error_code']}")
        startup_canary = {"ready": False, "error": detail}

    for fixture in scenario.imports:
        identity = str(fixture["import_type"])
        if startup_canary.get("ready") is not True:
            import_rows.append(
                {
                    "import_type": identity,
                    "passed": False,
                    "blocked": True,
                    "blocked_by": ["shared_startup_canary"],
                }
            )
            continue
        try:
            receipt = ui.import_file(fixture)
            authority_counters = _validate_import_authority_counters(
                receipt.get("authority_counters")
            )
            pg = postgres.verify_import(receipt)
            import_rows.append(
                {
                    "import_type": fixture["import_type"],
                    "ui": True,
                    "preview": True,
                    "confirm": True,
                    "postgres": bool(pg),
                    "local_authority": authority_counters,
                    "second_client": bool(receipt.get("second_client_revision"))
                    and receipt.get("second_client_revision") == receipt.get("revision"),
                    "passed": True,
                    "receipt": receipt,
                }
            )
        except Exception as exc:
            detail = _error_evidence(f"import:{identity}", exc)
            failure_details.append(detail)
            failures.append(f"import:{identity}:{detail['stable_error_code']}")
            import_rows.append({"import_type": identity, "passed": False, "error": detail})

    try:
        trace = ui.authority_trace()
    except Exception as exc:
        detail = _error_evidence("authority_trace", exc)
        failure_details.append(detail)
        failures.append(f"authority_trace:{detail['stable_error_code']}")

    if trace:
        try:
            pump_stop = threading.Event()
            pump_ready = threading.Event()
            pump_errors: list[BaseException] = []
            pump_rounds: list[dict[str, Any]] = []
            pump_request_count = 0
            pump_idle_round_count = 0
            pump_status_request_count = 0
            pump_timeout_reconciled_count = 0
            pump_initial_counts: dict[str, int] | None = None
            pump_last_counts: dict[str, int] | None = None

            def pump_mutation_jobs() -> None:
                nonlocal pump_request_count, pump_idle_round_count
                nonlocal pump_status_request_count, pump_timeout_reconciled_count
                nonlocal pump_initial_counts, pump_last_counts
                while not pump_stop.is_set():
                    try:
                        round_started = time.monotonic()
                        round_deadline = round_started + max(1.0, float(job_timeout_seconds))
                        status_code, status_payload = http.request(
                            "GET",
                            "/compute/queue/status",
                            token=scenario.token_a,
                            session_id=scenario.session_a,
                            timeout_seconds=max(0.1, round_deadline - time.monotonic()),
                        )
                        before_raw = status_payload.get("counts")
                        if status_code != 200 or not isinstance(before_raw, Mapping):
                            raise TerminalExecutionError("job_queue_status_failed")
                        if any(key not in before_raw for key in _QUEUE_COUNT_KEYS):
                            raise TerminalExecutionError("job_queue_counts_invalid")
                        try:
                            before_counts = {
                                key: int(before_raw[key]) for key in _QUEUE_COUNT_KEYS
                            }
                        except (TypeError, ValueError):
                            raise TerminalExecutionError("job_queue_counts_invalid") from None
                        if any(value < 0 for value in before_counts.values()):
                            raise TerminalExecutionError("job_queue_counts_invalid")
                        pump_status_request_count += 1
                        if pump_initial_counts is None:
                            pump_initial_counts = dict(before_counts)
                        pump_last_counts = dict(before_counts)
                        remaining = round_deadline - time.monotonic()
                        if remaining <= 0.1:
                            raise TerminalExecutionError("mutation_job_pump_timeout")
                        pump_request_count += 1
                        try:
                            status, payload = http.request(
                                "POST",
                                "/jobs/run-once?"
                                + urllib.parse.urlencode({"max_jobs": "1", "wait_ms": "100"}),
                                token=scenario.token_a,
                                session_id=scenario.session_a,
                                timeout_seconds=max(0.1, remaining),
                            )
                        except TerminalExecutionError as exc:
                            if str(exc) != "staging_http_request_timeout":
                                raise
                            queue_reader = getattr(postgres, "queue_counts", None)
                            if callable(queue_reader):
                                after_raw = queue_reader()
                            else:
                                after_status, after_payload = http.request(
                                    "GET",
                                    "/compute/queue/status",
                                    token=scenario.token_a,
                                    session_id=scenario.session_a,
                                    timeout_seconds=min(5.0, max(1.0, job_timeout_seconds / 20.0)),
                                )
                                after_raw = after_payload.get("counts")
                                if after_status != 200:
                                    raise TerminalExecutionError("job_queue_status_failed") from exc
                            if not isinstance(after_raw, Mapping) or any(
                                key not in after_raw for key in _QUEUE_COUNT_KEYS
                            ):
                                raise TerminalExecutionError("job_queue_counts_invalid") from exc
                            try:
                                after_counts = {
                                    key: int(after_raw[key]) for key in _QUEUE_COUNT_KEYS
                                }
                            except (TypeError, ValueError):
                                raise TerminalExecutionError("job_queue_counts_invalid") from exc
                            if any(value < 0 for value in after_counts.values()):
                                raise TerminalExecutionError("job_queue_counts_invalid") from exc
                            pump_status_request_count += 1
                            before_active = sum(
                                before_counts[key] for key in _ACTIVE_QUEUE_STATES
                            )
                            after_active = sum(
                                after_counts[key] for key in _ACTIVE_QUEUE_STATES
                            )
                            before_terminal = sum(
                                before_counts[key] for key in _TERMINAL_QUEUE_STATES
                            )
                            after_terminal = sum(
                                after_counts[key] for key in _TERMINAL_QUEUE_STATES
                            )
                            if after_active + after_terminal < before_active + before_terminal:
                                raise TerminalExecutionError("job_queue_counts_regressed") from exc
                            durable_progress = after_terminal > before_terminal
                            pump_last_counts = dict(after_counts)
                            pump_rounds.append(
                                {
                                    "action": "timeout_reconciled",
                                    "elapsed_seconds": round(time.monotonic() - round_started, 3),
                                    "before_counts": before_counts,
                                    "after_counts": after_counts,
                                    "before_state_sha256": _canonical_sha(before_counts),
                                    "after_state_sha256": _canonical_sha(after_counts),
                                    "active_before": before_active,
                                    "active_after": after_active,
                                    "terminal_before": before_terminal,
                                    "terminal_after": after_terminal,
                                    "durable_progress": durable_progress,
                                    "transport_error_code": ("staging_http_request_timeout"),
                                }
                            )
                            if not durable_progress:
                                raise TerminalExecutionError("mutation_job_pump_timeout") from exc
                            pump_timeout_reconciled_count += 1
                            pump_ready.set()
                            continue
                        items = payload.get("items")
                        valid_items = (
                            list(items)
                            if isinstance(items, list)
                            and all(isinstance(item, Mapping) for item in items)
                            else []
                        )
                        attempted = int(payload.get("attempted") or 0)
                        completed = int(payload.get("completed") or 0)
                        failed = int(payload.get("failed") or 0)
                        item_ids = [str(item.get("job_id") or "") for item in valid_items]
                        item_statuses = [str(item.get("status") or "") for item in valid_items]
                        if (
                            status != 200
                            or not isinstance(items, list)
                            or attempted > 1
                            or attempted != len(valid_items)
                            or completed != sum(state == "succeeded" for state in item_statuses)
                            or failed != sum(state in {"failed", "dead"} for state in item_statuses)
                            or any(not job_id for job_id in item_ids)
                            or len(set(item_ids)) != len(item_ids)
                        ):
                            raise TerminalExecutionError("mutation_job_pump_response_invalid")
                        if attempted:
                            queue_reader = getattr(postgres, "queue_counts", None)
                            if callable(queue_reader):
                                success_raw = queue_reader()
                            else:
                                success_status, success_payload = http.request(
                                    "GET",
                                    "/compute/queue/status",
                                    token=scenario.token_a,
                                    session_id=scenario.session_a,
                                    timeout_seconds=min(
                                        5.0,
                                        max(1.0, job_timeout_seconds / 20.0),
                                    ),
                                )
                                success_raw = success_payload.get("counts")
                                if success_status != 200:
                                    raise TerminalExecutionError("job_queue_status_failed")
                            if not isinstance(success_raw, Mapping) or any(
                                key not in success_raw for key in _QUEUE_COUNT_KEYS
                            ):
                                raise TerminalExecutionError("job_queue_counts_invalid")
                            try:
                                success_counts = {
                                    key: int(success_raw[key]) for key in _QUEUE_COUNT_KEYS
                                }
                            except (TypeError, ValueError):
                                raise TerminalExecutionError(
                                    "job_queue_counts_invalid"
                                ) from None
                            if any(value < 0 for value in success_counts.values()):
                                raise TerminalExecutionError("job_queue_counts_invalid")
                            if sum(success_counts.values()) < sum(before_counts.values()):
                                raise TerminalExecutionError("job_queue_counts_regressed")
                            pump_status_request_count += 1
                            pump_last_counts = dict(success_counts)
                            pump_rounds.append(
                                {
                                    "attempted": attempted,
                                    "completed": completed,
                                    "failed": failed,
                                    "job_ids": item_ids,
                                    "statuses": item_statuses,
                                }
                            )
                        else:
                            pump_idle_round_count += 1
                        pump_ready.set()
                        if attempted == 0:
                            pump_stop.wait(0.05)
                    except BaseException as exc:  # noqa: BLE001 - fan in thread failure
                        if not pump_stop.is_set():
                            pump_errors.append(exc)
                        pump_ready.set()
                        break

            pump_thread = threading.Thread(
                target=pump_mutation_jobs,
                name="phase8-mutation-job-pump",
            )
            pump_thread.start()
            try:
                if not pump_ready.wait(max(1.0, float(job_timeout_seconds))):
                    raise TerminalExecutionError("mutation_job_pump_startup_timeout")
                if pump_errors:
                    raise TerminalExecutionError("mutation_job_pump_failed") from pump_errors[0]
                payload = _collect_real_mutation_receipts(
                    scenario,
                    http,
                    authority_trace=trace,
                    run_id=run_id,
                )
            finally:
                pump_stop.set()
                pump_thread.join(max(1.0, float(job_timeout_seconds)) + 1.0)
                if not pump_thread.is_alive():
                    try:
                        queue_reader = getattr(postgres, "queue_counts", None)
                        if callable(queue_reader):
                            final_raw = queue_reader()
                        else:
                            final_status, final_payload = http.request(
                                "GET",
                                "/compute/queue/status",
                                token=scenario.token_a,
                                session_id=scenario.session_a,
                                timeout_seconds=min(
                                    5.0,
                                    max(1.0, job_timeout_seconds / 20.0),
                                ),
                            )
                            final_raw = final_payload.get("counts")
                            if final_status != 200:
                                raise TerminalExecutionError("job_queue_status_failed")
                        if not isinstance(final_raw, Mapping) or any(
                            key not in final_raw for key in _QUEUE_COUNT_KEYS
                        ):
                            raise TerminalExecutionError("job_queue_counts_invalid")
                        final_counts = {key: int(final_raw[key]) for key in _QUEUE_COUNT_KEYS}
                        if any(value < 0 for value in final_counts.values()):
                            raise TerminalExecutionError("job_queue_counts_invalid")
                        if pump_last_counts is not None and sum(final_counts.values()) < sum(
                            pump_last_counts.values()
                        ):
                            raise TerminalExecutionError("job_queue_counts_regressed")
                        pump_status_request_count += 1
                        pump_last_counts = dict(final_counts)
                    except BaseException as exc:  # noqa: BLE001 - preserve pump fan-in RED
                        pump_errors.append(exc)
                mutation_pump_evidence = {
                    "passed": not pump_thread.is_alive() and not pump_errors,
                    "rounds": pump_rounds,
                    "round_count": len(pump_rounds),
                    "request_count": pump_request_count,
                    "idle_round_count": pump_idle_round_count,
                    "executed_job_count": sum(
                        int(row.get("attempted") or 0) for row in pump_rounds
                    ),
                    "status_request_count": pump_status_request_count,
                    "timeout_reconciled_count": pump_timeout_reconciled_count,
                    "initial_counts": pump_initial_counts,
                    "last_counts": pump_last_counts,
                }
            if pump_thread.is_alive():
                raise TerminalExecutionError("mutation_job_pump_shutdown_timeout")
            if pump_errors:
                raise TerminalExecutionError("mutation_job_pump_failed") from pump_errors[0]
            for row in payload.get("mutations", []):
                normalized = dict(row)
                normalized["passed"] = normalized.get("status") == "passed"
                mutation_rows.append(normalized)
                if not normalized["passed"]:
                    error_evidence = normalized.get("error_evidence")
                    if isinstance(error_evidence, Mapping):
                        failure_details.append(enforce_red_evidence_completeness(error_evidence))
                    else:
                        failure_details.append(
                            _error_evidence(
                                (
                                    f"mutation:{normalized.get('operation', '')}:"
                                    f"{normalized.get('entity_type', '')}"
                                ),
                                TerminalExecutionError(
                                    "mutation_terminal_red_missing_evidence",
                                    diagnostic={
                                        "item": (
                                            f"mutation:{normalized.get('operation', '')}:"
                                            f"{normalized.get('entity_type', '')}"
                                        ),
                                        "field": "error_evidence",
                                        "expected": {"diagnostic_complete": True},
                                        "actual": {"error_evidence": False},
                                        "provenance": {
                                            "producer": "run_mutation_terminal",
                                            "row": safe_evidence_value(normalized),
                                        },
                                        "blocked_by": [],
                                    },
                                    first_failure_code_location=(
                                        "scripts/phase9_full_cloud_authority_terminal.py:"
                                        "run_terminal[mutation_fan_in]"
                                    ),
                                ),
                            )
                        )
                    failures.append(
                        "mutation:{}:{}:{}".format(
                            normalized.get("operation", ""),
                            normalized.get("entity_type", ""),
                            normalized.get("error", "mutation_terminal_red"),
                        )
                    )
        except Exception as exc:
            detail = _error_evidence("mutation_batch", exc)
            failure_details.append(detail)
            failures.append(f"mutation_batch:{detail['stable_error_code']}")
    else:
        failure_details.append(
            _error_evidence(
                "mutation_batch",
                TerminalExecutionError(
                    "authority_trace_unavailable",
                    diagnostic={
                        "item": "mutation_batch",
                        "field": "authority_trace",
                        "expected": {"available": True},
                        "actual": {"available": False},
                        "provenance": {"producer": "ui.authority_trace"},
                        "blocked_by": ["authority_trace"],
                    },
                    first_failure_code_location=(
                        "scripts/phase9_full_cloud_authority_terminal.py:"
                        "run_terminal[mutation_dependency]"
                    ),
                ),
            )
        )
        failures.append("mutation_batch:authority_trace_unavailable")

    try:
        actual_job_payload = _collect_real_job_receipts(
            scenario,
            http,
            run_id=run_id,
            job_timeout_seconds=job_timeout_seconds,
        )
        job_rows = _job_rows_from_actual_receipts(
            actual_job_payload,
            binding=scenario.binding,
            expected_jobs=contract["jobs"],
        )
        actual_receipts = actual_job_payload.get("receipts")
        if not isinstance(actual_receipts, list):
            raise TerminalExecutionError("job_receipt_matrix_invalid")
        allowed_fault_dead_ids = {
            str(fault.get("job_id") or "")
            for receipt in actual_receipts
            if isinstance(receipt, Mapping)
            for fault in [receipt.get("fault_probe")]
            if isinstance(fault, Mapping)
        }
        if (
            len(allowed_fault_dead_ids) != len(contract["jobs"])
            or any(not job_id for job_id in allowed_fault_dead_ids)
        ):
            raise TerminalExecutionError("job_fault_probe_identity_invalid")
        for row in job_rows:
            if not row.get("passed") or row.get("matrix_ready") is not True:
                receipt = row.get("receipt")
                errors = receipt.get("errors") if isinstance(receipt, Mapping) else None
                if isinstance(errors, list):
                    failure_details.extend(
                        enforce_red_evidence_completeness(error)
                        for error in errors
                        if isinstance(error, Mapping)
                    )
                if not isinstance(errors, list) or not any(
                    isinstance(error, Mapping) for error in errors
                ):
                    failure_details.append(
                        _error_evidence(
                            f"job:{row.get('job_type', '')}",
                            TerminalExecutionError(
                                "job_terminal_red_missing_evidence",
                                diagnostic={
                                    "item": f"job:{row.get('job_type', '')}",
                                    "field": "receipt.errors",
                                    "expected": {"diagnostic_complete": True},
                                    "actual": {"errors": safe_evidence_value(errors)},
                                    "provenance": {
                                        "producer": "_job_rows_from_actual_receipts",
                                        "row": safe_evidence_value(row),
                                    },
                                    "blocked_by": [],
                                },
                                first_failure_code_location=(
                                    "scripts/phase9_full_cloud_authority_terminal.py:"
                                    "run_terminal[job_fan_in]"
                                ),
                            ),
                        )
                    )
                failures.append(f"job:{row.get('job_type', '')}:job_terminal_red")
    except Exception as exc:
        detail = _error_evidence("job_batch", exc)
        failure_details.append(detail)
        failures.append(f"job_batch:{detail['stable_error_code']}")

    drain_rounds: list[dict[str, Any]] = []
    initial_counts: dict[str, int] | None = None
    last_counts: dict[str, int] | None = None
    previous_counts: dict[str, int] | None = None
    drain_timeout_reconciled_count = 0
    last_progress_elapsed_seconds: float | None = None
    strict_postgres_partition_verified = False
    try:
        drain_started_at = time.monotonic()
        drain_deadline = drain_started_at + max(1.0, float(job_timeout_seconds))
        while True:
            remaining_before_status = drain_deadline - time.monotonic()
            if remaining_before_status <= 0:
                raise TerminalExecutionError("job_queue_drain_timeout")
            status, queue_payload = http.request(
                "GET",
                "/compute/queue/status",
                token=scenario.token_a,
                session_id=scenario.session_a,
                timeout_seconds=remaining_before_status,
            )
            counts = queue_payload.get("counts")
            if status != 200 or not isinstance(counts, Mapping):
                raise TerminalExecutionError(
                    "job_queue_status_failed",
                    diagnostic={
                        "item": "job_queue_drain",
                        "field": "queue_status",
                        "expected": {"status_code": 200, "counts": True},
                        "actual": {
                            "status_code": int(status),
                            "payload": safe_evidence_value(queue_payload),
                        },
                        "provenance": {
                            "producer": "run_terminal",
                            "path": "/compute/queue/status",
                        },
                        "blocked_by": [],
                    },
                    first_failure_code_location=(
                        "scripts/phase9_full_cloud_authority_terminal.py:"
                        "run_terminal[job_queue_status]"
                    ),
                )
            if any(key not in counts for key in _QUEUE_COUNT_KEYS):
                raise TerminalExecutionError("job_queue_counts_invalid")
            try:
                normalized_counts = {key: int(counts[key]) for key in _QUEUE_COUNT_KEYS}
            except (TypeError, ValueError):
                raise TerminalExecutionError("job_queue_counts_invalid") from None
            if any(value < 0 for value in normalized_counts.values()):
                raise TerminalExecutionError("job_queue_counts_invalid")
            if initial_counts is None:
                initial_counts = dict(normalized_counts)
            last_counts = dict(normalized_counts)
            active = sum(
                normalized_counts[key] for key in _ACTIVE_QUEUE_STATES
            )
            elapsed_seconds = round(time.monotonic() - drain_started_at, 3)
            active_state_sha256 = _canonical_sha(normalized_counts)
            terminal = sum(
                normalized_counts[key] for key in _TERMINAL_QUEUE_STATES
            )
            if previous_counts is not None:
                previous_active = sum(
                    previous_counts[key] for key in _ACTIVE_QUEUE_STATES
                )
                previous_terminal = sum(
                    previous_counts[key] for key in _TERMINAL_QUEUE_STATES
                )
                if active + terminal < previous_active + previous_terminal:
                    raise TerminalExecutionError("job_queue_counts_regressed")
                if terminal > previous_terminal:
                    drain_deadline = time.monotonic() + max(1.0, float(job_timeout_seconds))
                    last_progress_elapsed_seconds = elapsed_seconds
            previous_counts = dict(normalized_counts)
            if time.monotonic() >= drain_deadline:
                raise TerminalExecutionError("job_queue_drain_timeout")
            if active == 0:
                queue_reader = getattr(postgres, "queue_counts", None)
                if callable(queue_reader):
                    postgres_counts = queue_reader()
                    if (
                        not isinstance(postgres_counts, Mapping)
                        or set(postgres_counts) != set(_QUEUE_COUNT_KEYS)
                    ):
                        raise TerminalExecutionError("job_queue_counts_invalid")
                    try:
                        strict_counts = {
                            key: int(postgres_counts[key]) for key in _QUEUE_COUNT_KEYS
                        }
                    except (TypeError, ValueError):
                        raise TerminalExecutionError("job_queue_counts_invalid") from None
                    if (
                        any(value < 0 for value in strict_counts.values())
                        or strict_counts != normalized_counts
                    ):
                        raise TerminalExecutionError("job_queue_counts_invalid")
                    strict_postgres_partition_verified = True
                terminal_ids: dict[str, list[str]] = {"dead": [], "cancelled": []}
                for terminal_status in ("dead", "cancelled"):
                    offset = 0
                    while True:
                        remaining_for_terminal_list = drain_deadline - time.monotonic()
                        if remaining_for_terminal_list <= 0:
                            raise TerminalExecutionError("job_queue_drain_timeout")
                        list_path = "/jobs?" + urllib.parse.urlencode(
                            {
                                "status": terminal_status,
                                "limit": "200",
                                "offset": str(offset),
                            }
                        )
                        list_status, list_payload = http.request(
                            "GET",
                            list_path,
                            token=scenario.token_a,
                            session_id=scenario.session_a,
                            timeout_seconds=remaining_for_terminal_list,
                        )
                        items = list_payload.get("items")
                        if (
                            list_status != 200
                            or not isinstance(items, list)
                            or any(not isinstance(item, Mapping) for item in items)
                        ):
                            raise TerminalExecutionError("job_queue_terminal_list_failed")
                        page_ids = [str(item.get("job_id") or "") for item in items]
                        if (
                            any(not job_id for job_id in page_ids)
                            or any(
                                str(item.get("status") or "") != terminal_status
                                for item in items
                                if isinstance(item, Mapping)
                            )
                        ):
                            raise TerminalExecutionError(
                                "job_queue_terminal_list_identity_invalid"
                            )
                        terminal_ids[terminal_status].extend(page_ids)
                        if list_payload.get("has_more") is False:
                            break
                        if list_payload.get("has_more") is not True or not page_ids:
                            raise TerminalExecutionError("job_queue_terminal_list_failed")
                        offset += len(page_ids)
                    if len(set(terminal_ids[terminal_status])) != len(
                        terminal_ids[terminal_status]
                    ):
                        raise TerminalExecutionError(
                            "job_queue_terminal_list_identity_invalid"
                        )
                if time.monotonic() >= drain_deadline:
                    raise TerminalExecutionError("job_queue_drain_timeout")
                if (
                    normalized_counts["dead"] != len(terminal_ids["dead"])
                    or normalized_counts["cancelled"] != len(terminal_ids["cancelled"])
                ):
                    drain_rounds.append(
                        {
                            "elapsed_seconds": elapsed_seconds,
                            "before_counts": normalized_counts,
                            "active_state_sha256": active_state_sha256,
                            "action": "resample_terminal_identity",
                            "terminal_counts": {
                                key: len(value) for key, value in terminal_ids.items()
                            },
                        }
                    )
                    if time.monotonic() >= drain_deadline:
                        raise TerminalExecutionError("job_queue_drain_timeout")
                    time.sleep(0.1)
                    continue
                unexpected_dead = sorted(
                    set(terminal_ids["dead"]) - allowed_fault_dead_ids
                )
                missing_fault_dead = sorted(
                    allowed_fault_dead_ids - set(terminal_ids["dead"])
                )
                cancelled_ids = sorted(terminal_ids["cancelled"])
                drain_rounds.append(
                    {
                        "elapsed_seconds": elapsed_seconds,
                        "before_counts": normalized_counts,
                        "active_state_sha256": active_state_sha256,
                        "action": "verify_terminal_identity",
                        "allowed_fault_dead_ids_sha256": _canonical_sha(
                            sorted(allowed_fault_dead_ids)
                        ),
                        "unexpected_dead_ids": unexpected_dead,
                        "missing_fault_dead_ids": missing_fault_dead,
                        "cancelled_ids": cancelled_ids,
                    }
                )
                if unexpected_dead or missing_fault_dead or cancelled_ids:
                    raise TerminalExecutionError(
                        "job_queue_terminal_identity_mismatch",
                        diagnostic={
                            "item": "job_queue_drain",
                            "field": "terminal_job_ids",
                            "expected": {
                                "dead_ids": sorted(allowed_fault_dead_ids),
                                "cancelled_ids": [],
                            },
                            "actual": {
                                "unexpected_dead_ids": unexpected_dead,
                                "missing_fault_dead_ids": missing_fault_dead,
                                "cancelled_ids": cancelled_ids,
                            },
                            "provenance": {
                                "producer": "run_terminal",
                                "rounds": len(drain_rounds),
                            },
                            "blocked_by": [],
                        },
                        first_failure_code_location=(
                            "scripts/phase9_full_cloud_authority_terminal.py:"
                            "run_terminal[job_queue_terminal_identity]"
                        ),
                    )
                job_drain_evidence = {
                    "passed": True,
                    "initial_counts": initial_counts,
                    "final_counts": normalized_counts,
                    "allowed_fault_dead_ids": sorted(allowed_fault_dead_ids),
                    "rounds": drain_rounds,
                    "round_count": len(drain_rounds),
                    "timeout_reconciled_count": drain_timeout_reconciled_count,
                    "last_progress_elapsed_seconds": last_progress_elapsed_seconds,
                    "strict_postgres_partition_verified": (
                        strict_postgres_partition_verified
                    ),
                }
                break
            remaining_seconds = drain_deadline - time.monotonic()
            if remaining_seconds <= 0.1:
                raise TerminalExecutionError(
                    "job_queue_drain_timeout",
                    diagnostic={
                        "item": "job_queue_drain",
                        "field": "active_jobs",
                        "expected": {"active": 0},
                        "actual": {"active": active, "counts": normalized_counts},
                        "provenance": {
                            "producer": "run_terminal",
                            "rounds": len(drain_rounds),
                        },
                        "blocked_by": [],
                    },
                    first_failure_code_location=(
                        "scripts/phase9_full_cloud_authority_terminal.py:"
                        "run_terminal[job_queue_drain]"
                    ),
                )
            wait_ms = min(1_000, max(0, int(remaining_seconds * 1000)))
            execute_path = "/jobs/run-once?" + urllib.parse.urlencode(
                {"max_jobs": "1", "wait_ms": str(wait_ms)}
            )
            try:
                run_status, run_payload = http.request(
                    "POST",
                    execute_path,
                    token=scenario.token_a,
                    session_id=scenario.session_a,
                    timeout_seconds=max(0.1, remaining_seconds),
                )
            except TerminalExecutionError as exc:
                if str(exc) != "staging_http_request_timeout":
                    raise
                queue_reader = getattr(postgres, "queue_counts", None)
                if callable(queue_reader):
                    reconcile_raw = queue_reader()
                else:
                    reconcile_status, reconcile_payload = http.request(
                        "GET",
                        "/compute/queue/status",
                        token=scenario.token_a,
                        session_id=scenario.session_a,
                        timeout_seconds=min(5.0, max(1.0, job_timeout_seconds / 20.0)),
                    )
                    reconcile_raw = reconcile_payload.get("counts")
                    if reconcile_status != 200:
                        raise TerminalExecutionError("job_queue_status_failed") from exc
                if not isinstance(reconcile_raw, Mapping) or any(
                    key not in reconcile_raw for key in _QUEUE_COUNT_KEYS
                ):
                    raise TerminalExecutionError("job_queue_counts_invalid") from exc
                try:
                    reconcile_counts = {
                        key: int(reconcile_raw[key]) for key in _QUEUE_COUNT_KEYS
                    }
                except (TypeError, ValueError):
                    raise TerminalExecutionError("job_queue_counts_invalid") from exc
                if any(value < 0 for value in reconcile_counts.values()):
                    raise TerminalExecutionError("job_queue_counts_invalid") from exc
                reconcile_active = sum(
                    reconcile_counts[key] for key in _ACTIVE_QUEUE_STATES
                )
                reconcile_terminal = sum(
                    reconcile_counts[key] for key in _TERMINAL_QUEUE_STATES
                )
                if reconcile_active + reconcile_terminal < active + terminal:
                    raise TerminalExecutionError("job_queue_counts_regressed") from exc
                durable_progress = reconcile_terminal > terminal
                drain_rounds.append(
                    {
                        "elapsed_seconds": round(time.monotonic() - drain_started_at, 3),
                        "before_counts": normalized_counts,
                        "after_counts": reconcile_counts,
                        "before_state_sha256": active_state_sha256,
                        "after_state_sha256": _canonical_sha(reconcile_counts),
                        "active_before": active,
                        "active_after": reconcile_active,
                        "terminal_before": terminal,
                        "terminal_after": reconcile_terminal,
                        "action": "timeout_reconciled",
                        "durable_progress": durable_progress,
                        "transport_error_code": "staging_http_request_timeout",
                    }
                )
                last_counts = dict(reconcile_counts)
                previous_counts = dict(reconcile_counts)
                if not durable_progress:
                    raise TerminalExecutionError("job_queue_drain_timeout") from exc
                drain_timeout_reconciled_count += 1
                drain_deadline = time.monotonic() + max(1.0, float(job_timeout_seconds))
                last_progress_elapsed_seconds = round(time.monotonic() - drain_started_at, 3)
                continue
            run_items = run_payload.get("items")
            valid_items = (
                list(run_items)
                if isinstance(run_items, list)
                and all(isinstance(item, Mapping) for item in run_items)
                else []
            )
            attempted = int(run_payload.get("attempted") or 0)
            completed = int(run_payload.get("completed") or 0)
            failed = int(run_payload.get("failed") or 0)
            item_ids = [str(item.get("job_id") or "") for item in valid_items]
            item_statuses = [str(item.get("status") or "") for item in valid_items]
            expected_completed = sum(state == "succeeded" for state in item_statuses)
            expected_failed = sum(state in {"failed", "dead"} for state in item_statuses)
            if (
                run_status != 200
                or not isinstance(run_items, list)
                or any(not isinstance(item, Mapping) for item in run_items)
                or attempted > 1
                or attempted != len(valid_items)
                or completed != expected_completed
                or failed != expected_failed
                or any(not job_id for job_id in item_ids)
                or len(set(item_ids)) != len(item_ids)
                or any(
                    state not in {"succeeded", "done", "failed", "dead", "cancelled"}
                    for state in item_statuses
                )
            ):
                raise TerminalExecutionError(
                    "job_queue_drain_response_invalid",
                    diagnostic={
                        "item": "job_queue_drain",
                        "field": "run_once",
                        "expected": {
                            "status_code": 200,
                            "attempted_equals_items": True,
                            "summary_matches_items": True,
                        },
                        "actual": {
                            "status_code": int(run_status),
                            "attempted": attempted,
                            "completed": completed,
                            "failed": failed,
                            "items": safe_evidence_value(run_payload.get("items")),
                        },
                        "provenance": {
                            "producer": "run_terminal",
                            "path": "/jobs/run-once",
                        },
                        "blocked_by": [],
                    },
                    first_failure_code_location=(
                        "scripts/phase9_full_cloud_authority_terminal.py:"
                        "run_terminal[job_queue_run_once]"
                    ),
                )
            safe_items = [
                {
                    "job_id": str(item.get("job_id") or ""),
                    "job_type": str(item.get("job_type") or ""),
                    "status": str(item.get("status") or ""),
                    "output_revision": item.get("output_revision"),
                }
                for item in valid_items
            ]
            drain_rounds.append(
                {
                    "elapsed_seconds": elapsed_seconds,
                    "before_counts": normalized_counts,
                    "active_state_sha256": active_state_sha256,
                    "action": "run_global_once",
                    "request": {"max_jobs": 1, "wait_ms": wait_ms},
                    "status_code": int(run_status),
                    "attempted": attempted,
                    "completed": completed,
                    "failed": failed,
                    "items": safe_items,
                }
            )
            if any(status in _TERMINAL_QUEUE_STATES for status in item_statuses):
                drain_deadline = time.monotonic() + max(1.0, float(job_timeout_seconds))
                last_progress_elapsed_seconds = round(time.monotonic() - drain_started_at, 3)
            if time.monotonic() >= drain_deadline:
                raise TerminalExecutionError("job_queue_drain_timeout")
            if attempted == 0:
                time.sleep(min(0.1, max(0.0, drain_deadline - time.monotonic())))
    except Exception as exc:
        if isinstance(exc, TerminalExecutionError) and str(exc) == (
            "staging_http_request_timeout"
        ):
            exc = TerminalExecutionError("job_queue_drain_timeout")
        detail = _error_evidence("job_queue_drain", exc)
        failure_details.append(detail)
        failures.append(f"job_queue_drain:{detail['stable_error_code']}")
        job_drain_evidence = {
            "passed": False,
            "initial_counts": initial_counts,
            "last_counts": last_counts,
            "rounds": drain_rounds,
            "round_count": len(drain_rounds),
            "timeout_reconciled_count": drain_timeout_reconciled_count,
            "last_progress_elapsed_seconds": last_progress_elapsed_seconds,
            "error": detail,
        }

    if job_drain_evidence.get("passed") is not True:
        views = [
            {
                "view_key": view_key,
                "passed": False,
                "blocked": True,
                "blocked_by": ["job_queue_drain"],
            }
            for view_key in contract["views"]
        ]
    else:
        try:
            views = _view_receipts(http, postgres, scenario)
            for row in views:
                if not row.get("passed"):
                    failures.append(f"view:{row.get('view_key', '')}:view_terminal_red")
                    error = row.get("error")
                    if isinstance(error, dict):
                        failure_details.append(enforce_red_evidence_completeness(error))
                    else:
                        failure_details.append(
                            _error_evidence(
                                f"view:{row.get('view_key', '')}",
                                TerminalExecutionError(
                                    "view_terminal_red_missing_evidence",
                                    diagnostic={
                                        "item": f"view:{row.get('view_key', '')}",
                                        "field": "error",
                                        "expected": {"diagnostic_complete": True},
                                        "actual": {"error": safe_evidence_value(error)},
                                        "provenance": {
                                            "producer": "_view_receipts",
                                            "row": safe_evidence_value(row),
                                        },
                                        "blocked_by": [],
                                    },
                                    first_failure_code_location=(
                                        "scripts/phase9_full_cloud_authority_terminal.py:"
                                        "run_terminal[view_fan_in]"
                                    ),
                                ),
                            )
                        )
        except Exception as exc:
            detail = _error_evidence("view_batch", exc)
            failure_details.append(detail)
            failures.append(f"view_batch:{detail['stable_error_code']}")

    if trace:
        try:
            forbidden = [
                event for event in trace if str(event.get("event") or "") in _FORBIDDEN_LOCAL_EVENTS
            ]
            if forbidden:
                raise TerminalExecutionError("local_authority_trace_not_zero")
            (
                dual_evidence,
                local_evidence,
                runtime_counter_evidence,
            ) = _validate_authority_trace(trace)
        except Exception as exc:
            detail = _error_evidence("authority_trace_validation", exc)
            failure_details.append(detail)
            failures.append(f"authority_trace_validation:{detail['stable_error_code']}")

    expected_imports = set(contract["imports"])
    imports_ready = (
        len(import_rows) == len(expected_imports)
        and {str(row.get("import_type") or "") for row in import_rows} == expected_imports
        and all(row.get("passed") for row in import_rows)
    )
    expected_mutations = {
        (str(row["operation"]), str(row["entity_type"])) for row in contract["mutations"]
    }
    mutations_ready = (
        len(mutation_rows) == len(expected_mutations)
        and {
            (str(row.get("operation") or ""), str(row.get("entity_type") or ""))
            for row in mutation_rows
        }
        == expected_mutations
        and all(row.get("passed") for row in mutation_rows)
    )
    mutation_pump_ready = mutation_pump_evidence.get("passed") is True
    expected_jobs = set(contract["jobs"])
    jobs_ready = (
        len(job_rows) == len(expected_jobs)
        and {str(row.get("job_type") or "") for row in job_rows} == expected_jobs
        and all(row.get("passed") and row.get("matrix_ready") is True for row in job_rows)
    )
    job_drain_ready = job_drain_evidence.get("passed") is True
    expected_views = set(contract["views"])
    views_ready = (
        len(views) == len(expected_views)
        and {str(row.get("view_key") or "") for row in views} == expected_views
        and all(row.get("passed") for row in views)
    )
    dual_ready = bool(dual_evidence.get("passed"))
    local_ready = bool(local_evidence.get("passed"))
    runtime_counters_ready = bool(runtime_counter_evidence.get("passed"))
    shipping_ready = bool(shipping_evidence.get("passed"))
    ramp_receipts_ready = (
        set(scenario.ramp_receipts) == set(RAMP_FORM_INPUTS)
        and ramp_postgres_evidence.get("passed") is True
    )
    ready = (
        all(
            (
                imports_ready,
                mutations_ready,
                mutation_pump_ready,
                jobs_ready,
                job_drain_ready,
                views_ready,
                dual_ready,
                local_ready,
                runtime_counters_ready,
                shipping_ready,
                ramp_receipts_ready,
            )
        )
        and not failures
    )

    if not ready and not failures:
        failure_details.append(
            _error_evidence(
                "authority_matrix",
                TerminalExecutionError(
                    "authority_matrix_contains_red",
                    diagnostic={
                        "item": "authority_matrix",
                        "field": "section_readiness",
                        "expected": {
                            "imports": True,
                            "mutations": True,
                            "jobs": True,
                            "job_queue_drain": True,
                            "views": True,
                            "dual_windows": True,
                            "local_authority": True,
                            "runtime_counters": True,
                            "shipping": True,
                            "ramp_receipts": True,
                        },
                        "actual": {
                            "imports": imports_ready,
                            "mutations": mutations_ready,
                            "jobs": jobs_ready,
                            "job_queue_drain": job_drain_ready,
                            "views": views_ready,
                            "dual_windows": dual_ready,
                            "local_authority": local_ready,
                            "runtime_counters": runtime_counters_ready,
                            "shipping": shipping_ready,
                            "ramp_receipts": ramp_receipts_ready,
                        },
                        "provenance": {"producer": "run_terminal"},
                        "blocked_by": [],
                    },
                    first_failure_code_location=(
                        "scripts/phase9_full_cloud_authority_terminal.py:run_terminal[readiness]"
                    ),
                ),
            )
        )
        failures.append("authority_matrix_contains_red")
    expected_ids = [
        *[f"import:{item}" for item in contract["imports"]],
        *[f"mutation:{row['operation']}:{row['entity_type']}" for row in contract["mutations"]],
        *[f"job:{item}" for item in contract["jobs"]],
        "job_queue_drain",
        *[f"view:{item}" for item in contract["views"]],
        "shipping_reachability",
        "ramp_focused_receipts",
        "authority_trace",
        "authority_trace_validation",
    ]
    visited_ids = [
        *[
            f"import:{row.get('import_type', '')}"
            for row in import_rows
            if str(row.get("import_type") or "")
        ],
        *[
            f"mutation:{row.get('operation', '')}:{row.get('entity_type', '')}"
            for row in mutation_rows
            if str(row.get("operation") or "") and str(row.get("entity_type") or "")
        ],
        *[f"job:{row.get('job_type', '')}" for row in job_rows if str(row.get("job_type") or "")],
        "job_queue_drain",
        *[f"view:{row.get('view_key', '')}" for row in views if str(row.get("view_key") or "")],
        "shipping_reachability",
        "ramp_focused_receipts",
        "authority_trace",
        *(["authority_trace_validation"] if trace else []),
    ]
    blocked_ids = [
        *[f"import:{row['import_type']}" for row in import_rows if row.get("blocked") is True],
        *(
            [
                *[
                    f"mutation:{row['operation']}:{row['entity_type']}"
                    for row in contract["mutations"]
                ],
                "authority_trace_validation",
            ]
            if not trace
            else []
        ),
        *[
            f"view:{row.get('view_key', '')}"
            for row in views
            if row.get("blocked") is True and str(row.get("view_key") or "")
        ],
    ]
    visited_ids = list(dict.fromkeys(visited_ids))
    blocked_ids = list(dict.fromkeys(blocked_ids))
    missing_ids = [
        item for item in expected_ids if item not in visited_ids and item not in blocked_ids
    ]
    failed_ids = [
        *[
            f"import:{row.get('import_type', '')}"
            for row in import_rows
            if row.get("passed") is not True
        ],
        *[
            f"mutation:{row.get('operation', '')}:{row.get('entity_type', '')}"
            for row in mutation_rows
            if row.get("passed") is not True
        ],
        *[
            f"job:{row.get('job_type', '')}"
            for row in job_rows
            if row.get("passed") is not True or row.get("matrix_ready") is not True
        ],
        *(["job_queue_drain"] if not job_drain_ready else []),
        *[f"view:{row.get('view_key', '')}" for row in views if row.get("passed") is not True],
        *(["shipping_reachability"] if not shipping_ready else []),
        *(["ramp_focused_receipts"] if not ramp_receipts_ready else []),
        *(["authority_trace"] if not trace else []),
        *(
            ["authority_trace_validation"]
            if trace and not (dual_ready and local_ready and runtime_counters_ready)
            else []
        ),
    ]
    failed_ids = [item for item in dict.fromkeys(failed_ids) if item and item not in blocked_ids]
    blocking_failure_evidence = [
        _error_evidence(
            failure,
            TerminalExecutionError(
                "terminal_blocking_failure",
                diagnostic={
                    "item": failure,
                    "field": "blocking_failure",
                    "expected": {"present": False},
                    "actual": {"present": True, "failure": failure},
                    "provenance": {
                        "producer": "run_terminal.blocking_failures",
                    },
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_full_cloud_authority_terminal.py:"
                    "run_terminal[blocking_failure_fan_in]"
                ),
            ),
        )
        for failure in failures
    ]
    failure_details = [
        enforce_red_evidence_completeness(detail)
        for detail in [*failure_details, *blocking_failure_evidence]
    ]
    incomplete_failure_details = [
        {
            "id": str(detail.get("id") or ""),
            "missing": list(
                (
                    detail.get("diagnostic_completeness")
                    if isinstance(detail.get("diagnostic_completeness"), Mapping)
                    else {}
                ).get("missing")
                or []
            ),
        }
        for detail in failure_details
        if not bool(
            (
                detail.get("diagnostic_completeness")
                if isinstance(detail.get("diagnostic_completeness"), Mapping)
                else {}
            ).get("complete")
        )
    ]
    diagnostic_gate = {
        "ready": not incomplete_failure_details
        and (not failures or bool(blocking_failure_evidence)),
        "blocking_failure_count": len(failures),
        "blocking_failure_evidence_count": len(blocking_failure_evidence),
        "failure_detail_count": len(failure_details),
        "incomplete": incomplete_failure_details,
    }
    ready = ready and bool(diagnostic_gate["ready"])
    coverage = {
        "expected_ids": expected_ids,
        "visited_ids": visited_ids,
        "missing_ids": missing_ids,
        "extra_ids": [item for item in visited_ids if item not in expected_ids],
        "failed_ids": failed_ids,
        "blocked_ids": blocked_ids,
        "collect_all": not missing_ids,
    }
    sections = {
        "imports": {
            "passed": imports_ready,
            "startup_canary": startup_canary,
            "matrix": import_rows,
        },
        "typed_mutations_jobs": {
            "passed": (
                mutations_ready and mutation_pump_ready and jobs_ready and job_drain_ready
            ),
            "expected_mutations": contract["mutations"],
            "mutations": mutation_rows,
            "mutation_job_pump": mutation_pump_evidence,
            "expected_jobs": contract["jobs"],
            "jobs": job_rows,
            "queue_drain": job_drain_evidence,
        },
        "views": {"passed": views_ready, "matrix": views},
        "dual_windows": {
            **dual_evidence,
            "passed": dual_ready,
        },
        "local_authority": {
            **local_evidence,
            "passed": local_ready,
        },
        "runtime_authority_counters": {
            **runtime_counter_evidence,
            "passed": runtime_counters_ready,
        },
        "shipping_reachability": {
            **shipping_evidence,
            "passed": shipping_ready,
        },
        "ramp_focused_receipts": {
            "staging_contract": scenario.ramp_staging_contract,
            "receipts": scenario.ramp_receipts,
            "postgres_readback": ramp_postgres_evidence,
            "passed": ramp_receipts_ready,
        },
        "ui_driver_binding": {
            **scenario.ui_driver_binding,
            "passed": True,
        },
    }
    artifacts = {
        name: _write_machine(
            output_dir / f"{name}.json",
            evidence_type=name,
            binding=scenario.binding,
            section=section,
            ready=ready,
        )
        for name, section in sections.items()
    }
    manifest = {
        "schema": SCHEMA,
        "ready": ready,
        "terminal_status": "passed" if ready else "failed",
        "binding": scenario.binding,
        "source_contract": contract,
        "sections": sections,
        "artifacts": artifacts,
        "blocking_failures": failures,
        "failure_details": failure_details,
        "diagnostic_completeness_gate": diagnostic_gate,
        "coverage": coverage,
    }
    manifest_path = output_dir / "full-cloud-authority-terminal.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--prepare-scenario-from", type=Path)
    parser.add_argument("--prepare-output", type=Path)
    parser.add_argument("--business-scenario", type=Path)
    parser.add_argument("--business-gate", type=Path)
    parser.add_argument("--source-archive", type=Path)
    parser.add_argument("--prepare-import-fixtures", type=Path)
    parser.add_argument("--ramp-staging-contract", type=Path)
    parser.add_argument("--other-ramp-receipt", type=Path)
    parser.add_argument("--construction-ramp-receipt", type=Path)
    parser.add_argument("--write-unresolved-contract", type=Path)
    parser.add_argument("--unresolved-reason", default="runtime_fixture_unavailable")
    parser.add_argument("--job-timeout-seconds", type=float, default=120.0)
    args = parser.parse_args(argv)
    if args.prepare_import_fixtures is not None:
        if any(
            value is not None
            for value in (
                args.scenario,
                args.output_dir,
                args.prepare_scenario_from,
                args.prepare_output,
                args.business_scenario,
                args.business_gate,
                args.source_archive,
                args.ramp_staging_contract,
                args.other_ramp_receipt,
                args.construction_ramp_receipt,
                args.write_unresolved_contract,
            )
        ):
            parser.error("fixture prepare mode accepts --prepare-import-fixtures only")
        try:
            payload = prepare_import_fixture_set(args.prepare_import_fixtures)
        except Exception as exc:
            print(json.dumps(safe_error_payload(exc), sort_keys=True))
            return 2
        print(
            json.dumps(
                {
                    "ready": True,
                    "output": str(args.prepare_import_fixtures),
                    "imports": len(payload["imports"]),
                },
                sort_keys=True,
            )
        )
        return 0
    if args.prepare_scenario_from is not None:
        if (
            args.prepare_output is None
            or args.business_scenario is None
            or args.business_gate is None
            or args.source_archive is None
            or args.ramp_staging_contract is None
            or args.other_ramp_receipt is None
            or args.construction_ramp_receipt is None
            or args.scenario is not None
            or args.output_dir is not None
            or args.write_unresolved_contract is not None
        ):
            parser.error(
                "prepare mode requires --prepare-output, current-H BUSINESS/archive, "
                "Ramp staging contract, and both Ramp receipts only"
            )
        try:
            payload = prepare_scenario(
                args.prepare_scenario_from,
                args.prepare_output,
                business_scenario_path=args.business_scenario,
                business_gate_path=args.business_gate,
                source_archive_path=args.source_archive,
                ramp_staging_contract_path=args.ramp_staging_contract,
                ramp_receipt_paths={
                    "other_ramp": args.other_ramp_receipt,
                    "construction_ramp": args.construction_ramp_receipt,
                },
            )
        except Exception as exc:
            print(json.dumps(safe_error_payload(exc), sort_keys=True))
            return 2
        print(
            json.dumps(
                {
                    "ready": True,
                    "output": str(args.prepare_output),
                    "shipping_registry": payload["shipping_registry"],
                },
                sort_keys=True,
            )
        )
        return 0
    if args.write_unresolved_contract is not None:
        payload = unresolved_contract(reason=args.unresolved_reason)
        args.write_unresolved_contract.parent.mkdir(parents=True, exist_ok=True)
        args.write_unresolved_contract.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({"ready": False, "output": str(args.write_unresolved_contract)}))
        return 1
    if args.scenario is None or args.output_dir is None:
        parser.error("--scenario and --output-dir are required for terminal execution")
    scenario: Scenario | None = None
    formal_preconditions_valid = False
    try:
        _assert_output_path_available(args.output_dir)
        scenario = load_scenario(args.scenario)
        _assert_clean_checkout(scenario.binding)
        formal_preconditions_valid = True
        with managed_semantic_loopback_runtime(
            scenario.runtime_contract_path,
            release_identity=scenario.binding,
            database_fingerprint=scenario.binding["database_fingerprint"],
            dsn_env=scenario.runtime_dsn_env,
            failure_recorder=lambda outcome: _write_terminal_failure(
                args.output_dir,
                binding=scenario.binding,
                error=TerminalExecutionError(
                    "semantic_loopback_runtime_failed",
                    item_id="semantic_loopback_runtime",
                    child_outcome=outcome,
                ),
            ),
        ):
            with tempfile.TemporaryDirectory(prefix="costflow-authority-ui-") as temp:
                result = run_terminal(
                    scenario,
                    output_dir=args.output_dir,
                    http=RealHttp(scenario.api_url),
                    postgres=RealPostgres(scenario.dsn),
                    ui=RealUiDriver(
                        scenario_path=args.scenario,
                        work_dir=Path(temp),
                        binding=scenario.binding,
                        account_env=scenario.ui_account_env,
                    ),
                    job_timeout_seconds=args.job_timeout_seconds,
                )
    except Exception as exc:
        if scenario is not None and formal_preconditions_valid:
            try:
                _write_terminal_failure(
                    args.output_dir,
                    binding=scenario.binding,
                    error=exc,
                )
            except OSError:
                pass
        print(json.dumps(safe_error_payload(exc), sort_keys=True))
        return 2
    print(
        json.dumps({"ready": result["ready"], "output_dir": str(args.output_dir)}, sort_keys=True)
    )
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
