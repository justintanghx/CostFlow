"""Execute and validate one fixed PRODUCT_BEHAVIOR_PARITY real-UI driver run.

This collector deliberately does not invent the deterministic business fixture
or pretend that an unbound historical package came from a particular commit.
It launches the tracked real-UI driver from this exact checkout and emits
runner evidence only after the checkout, source archive, driver bytes, runtime
binding, and every structured UI observation agree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    from scripts.product_behavior_runtime_required import (
        RuntimeManifestError,
        load_manifest,
        required_ids,
    )
    from scripts.product_behavior_runtime_required import (
        file_descriptor as runtime_file_descriptor,
    )
except ModuleNotFoundError:  # direct ``python scripts/...`` execution
    from product_behavior_runtime_required import (
        RuntimeManifestError,
        load_manifest,
        required_ids,
    )
    from product_behavior_runtime_required import (
        file_descriptor as runtime_file_descriptor,
    )

RUNNER_SCHEMA = "costflow.product_behavior_runner.v1"
CANDIDATE_BEHAVIOR_RUNNER_SCHEMA = "costflow.product_candidate_behavior.runner.v1"
OPERATION_PERFORMANCE_RUNNER_SCHEMA = "costflow.product_operation_performance.runner.v1"
OBSERVATIONS_SCHEMA = "costflow.product_behavior_observations.v1"
FIXTURE_SCHEMA = "costflow.product_behavior_fixture.v1"
CONTRACT_SCHEMA = "costflow.product_behavior_parity.contract.v1"
ENTRY_INVENTORY_SCHEMA = "costflow.product_behavior_entry_inventory.v1"
RELEASE_VERSION = "2.2.2"
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from business_api.performance_evidence_binding import (  # noqa: E402
    SUPPORTED_RELEASE_VERSIONS,
    BusinessPerformanceBindingError,
    collect_all_readiness,
    load_business_performance_binding,
)
from costflow.app.signed_gui_acceptance import (  # noqa: E402
    RAMP_FORMS as SIGNED_GUI_RAMP_FORMS,
)
from costflow.app.signed_gui_acceptance import (  # noqa: E402
    REQUIRED_IMPORTS as SIGNED_GUI_REQUIRED_IMPORTS,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    safe_evidence_value,
    safe_exception_evidence,
    safe_subprocess_evidence,
)

REAL_UI_DRIVER_MODULE = "scripts.phase9_product_behavior_real_ui"
REAL_UI_DRIVER_PATH = ROOT / "scripts" / "phase9_product_behavior_real_ui.py"
PERFORMANCE_DATASETS = ("production", "synthetic_2x")
PERFORMANCE_NETWORKS = ("normal", "3mbps")
PERFORMANCE_SAMPLE_INDICES = (1, 2, 3)
PERFORMANCE_MAPPED_OPERATION_COUNT = 218
PERFORMANCE_MEASUREMENT_SOURCE_COUNT = 7
PORTABLE_PYTHON_IDENTITY = {
    "path": (
        r"C:\tmp\CostFlow-2.2.2-control-b755a291"
        r"\release-final-controller-20260726-02"
        r"\execution-phase6-isolated-20260728-01"
        r"\portable-python-3.13.13\python.exe"
    ),
    "version": "3.13.13",
    "sha256": "dc7ecf75280678175b4f931ce05f1ef9c10d48984399ca7de6beee69d71bcb1b",
}
BUSINESS_WORKER_COUNT = 1
BUSINESS_ENDPOINT = {"host": "127.0.0.1", "port": 63514}
SCENARIO_STAGE_TIMEOUT_SECONDS = 900.0
PARENT_PROGRESS_INTERVAL_SECONDS = 30.0
_SENSITIVE_CHILD_ENV_MARKERS = (
    "AUTH",
    "COOKIE",
    "CREDENTIAL",
    "CONNECTION_STRING",
    "DATABASE_URL",
    "DSN",
    "KEY",
    "PASSWORD",
    "PRIVATE_KEY",
    "SECRET",
    "SUPABASE",
    "TOKEN",
)


def performance_run_matrix() -> list[dict[str, Any]]:
    """Return the fixed PRODUCT 2x2x3 run order."""
    rows: list[dict[str, Any]] = []
    for dataset in PERFORMANCE_DATASETS:
        for network in PERFORMANCE_NETWORKS:
            for sample_index in PERFORMANCE_SAMPLE_INDICES:
                rows.append(
                    {
                        "run_index": len(rows) + 1,
                        "dataset": dataset,
                        "network": network,
                        "sample_index": sample_index,
                        "include_scenarios": False,
                    }
                )
    return rows


def _nearest_rank_p95(values: Sequence[float]) -> float:
    ordered = sorted(float(value) for value in values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _aggregate_dimension_samples(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if len(samples) != len(PERFORMANCE_SAMPLE_INDICES):
        raise EvidenceError("performance dimension must contain exactly three samples")
    ordered = sorted(samples, key=lambda row: int(row.get("sample_index") or 0))
    if [int(row.get("sample_index") or 0) for row in ordered] != list(PERFORMANCE_SAMPLE_INDICES):
        raise EvidenceError("performance dimension sample indexes must be exactly 1, 2, 3")
    representative = dict(sorted(ordered, key=lambda row: float(row["stable_ms"]))[1])
    representative.pop("sample_index", None)
    representative["sample_count"] = len(ordered)
    representative["sample_indices"] = list(PERFORMANCE_SAMPLE_INDICES)
    representative["samples"] = [dict(row) for row in ordered]
    metric_fields = (
        ("stable_ms", "stable_p95_ms", "stable_max_ms"),
        (
            "server_query_job_ms",
            "server_query_job_p95_ms",
            "server_query_job_max_ms",
        ),
        (
            "second_client_visible_ms",
            "second_client_visible_p95_ms",
            "second_client_visible_max_ms",
        ),
    )
    for sample_field, p95_field, max_field in metric_fields:
        values = [float(row[sample_field]) for row in ordered]
        representative[p95_field] = _nearest_rank_p95(values)
        representative[max_field] = max(values)
    representative["event_loop_p95_gap_ms"] = _nearest_rank_p95(
        [float(row["event_loop_p95_gap_ms"]) for row in ordered]
    )
    representative["event_loop_max_gap_ms"] = max(
        float(row["event_loop_max_gap_ms"]) for row in ordered
    )
    representative["incremental_projection_p95_ms"] = _nearest_rank_p95(
        [float(row["incremental_projection_p95_ms"]) for row in ordered]
    )
    representative["incremental_projection_max_ms"] = max(
        float(row["incremental_projection_max_ms"]) for row in ordered
    )
    return representative


def merge_performance_runs(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Merge five resource-path measurements while retaining all operation mappings."""
    expected_matrix = performance_run_matrix()
    if len(runs) != len(expected_matrix):
        raise EvidenceError("performance collection must contain exactly 12 runs")
    working_databases: set[str] = set()
    template_databases: dict[str, str] = {}
    base_operations: dict[str, dict[str, Any]] = {}
    operation_mapping_sha256s: dict[str, str] = {}
    source_samples: dict[str, dict[tuple[str, str], list[dict[str, Any]]]] = {}
    expected_ids: set[str] | None = None
    applicable_paths: set[str] | None = None
    scenarios: list[dict[str, Any]] = []
    for expected, raw_run in zip(expected_matrix, runs, strict=True):
        run = raw_run.get("run")
        if not isinstance(run, Mapping):
            raise EvidenceError("performance run metadata is missing")
        if any(run.get(key) != value for key, value in expected.items()):
            raise EvidenceError("performance run matrix identity mismatch")
        working_database = str(run.get("working_database") or "").strip()
        if not working_database or working_database in working_databases:
            raise EvidenceError("every performance run requires a unique working database")
        working_databases.add(working_database)
        dataset = str(expected["dataset"])
        template_database = str(run.get("template_database") or "").strip()
        if not template_database:
            raise EvidenceError("performance run template database is missing")
        prior_template = template_databases.setdefault(dataset, template_database)
        if prior_template != template_database:
            raise EvidenceError("dataset performance runs must share one template database")
        raw_scenarios = raw_run.get("scenarios")
        if not isinstance(raw_scenarios, list):
            raise EvidenceError("performance run scenarios must be a list")
        if expected["include_scenarios"]:
            scenarios = [dict(row) for row in raw_scenarios if isinstance(row, Mapping)]
            if len(scenarios) != len(raw_scenarios):
                raise EvidenceError("performance run scenarios must be objects")
        elif raw_scenarios:
            raise EvidenceError("only the first production/normal run may execute scenarios")
        operations = raw_run.get("entry_operations")
        if not isinstance(operations, list):
            raise EvidenceError("performance run entry_operations must be a list")
        observed_ids: set[str] = set()
        measured_paths: set[str] = set()
        for raw_operation in operations:
            if not isinstance(raw_operation, Mapping):
                raise EvidenceError("performance run entry operation must be an object")
            operation_id = str(raw_operation.get("operation_id") or "")
            if not operation_id or operation_id in observed_ids:
                raise EvidenceError("performance run operation IDs must be non-empty and unique")
            observed_ids.add(operation_id)
            resource_path = str(raw_operation.get("resource_path") or "")
            source_id = raw_operation.get("measurement_source_operation_id")
            source_id = str(source_id) if source_id is not None else None
            basis = raw_operation.get("equivalence_basis")
            basis_sha256 = str(raw_operation.get("equivalence_basis_sha256") or "")
            if (
                not resource_path
                or not isinstance(basis, Mapping)
                or _canonical_sha256(basis) != basis_sha256
            ):
                raise EvidenceError("performance operation resource mapping is invalid")
            measurements = raw_operation.get("measurements")
            if not isinstance(measurements, list):
                raise EvidenceError("performance child measurements must be a list")
            not_applicable = resource_path == "phase5_behavior_only/not_performance_applicable"
            executed = raw_operation.get("executed") is True
            mapping_sha256 = _canonical_sha256(
                {
                    "resource_path": resource_path,
                    "measurement_source_operation_id": source_id,
                    "equivalence_basis": basis,
                    "equivalence_basis_sha256": basis_sha256,
                    "applicability": "not_performance_applicable" if not_applicable else "measured",
                    "executed": executed,
                }
            )
            prior_mapping = operation_mapping_sha256s.setdefault(operation_id, mapping_sha256)
            if prior_mapping != mapping_sha256:
                raise EvidenceError("performance operation mapping drifted between child runs")
            if not_applicable:
                if source_id is not None or executed or measurements:
                    raise EvidenceError("Phase5-only operation must not emit performance data")
                base_operations.setdefault(operation_id, dict(raw_operation))
                continue
            if source_id is None or len(measurements) != 1:
                raise EvidenceError("applicable operation must reference one child measurement")
            measurement = measurements[0]
            if not isinstance(measurement, Mapping) or any(
                measurement.get(key) != raw_operation.get(key)
                for key in (
                    "resource_path",
                    "measurement_source_operation_id",
                    "equivalence_basis",
                    "equivalence_basis_sha256",
                    "executed",
                )
            ):
                raise EvidenceError("performance child measurement mapping drifted")
            if (
                measurement.get("dataset") != expected["dataset"]
                or measurement.get("network") != expected["network"]
                or measurement.get("sample_index") != expected["sample_index"]
            ):
                raise EvidenceError("performance child measurement dimension mismatch")
            if executed:
                if operation_id != source_id or resource_path in measured_paths:
                    raise EvidenceError("resource path must have one truthful source operation")
                measured_paths.add(resource_path)
                source_samples.setdefault(source_id, {}).setdefault(
                    (dataset, str(expected["network"])), []
                ).append(dict(measurement))
            elif operation_id == source_id:
                raise EvidenceError("measurement source operation was not executed")
            base_operations.setdefault(operation_id, dict(raw_operation))
        run_paths = {
            str(row.get("resource_path") or "")
            for row in operations
            if row.get("measurement_source_operation_id") is not None
        }
        if measured_paths != run_paths:
            raise EvidenceError("every applicable resource path requires one real measurement")
        if expected_ids is None:
            expected_ids, applicable_paths = observed_ids, run_paths
        elif observed_ids != expected_ids or run_paths != applicable_paths:
            raise EvidenceError("all performance runs must cover the same operation mappings")
    if set(template_databases) != set(PERFORMANCE_DATASETS) or len(
        set(template_databases.values())
    ) != len(PERFORMANCE_DATASETS):
        raise EvidenceError("performance collection requires two distinct template databases")
    expected_dimensions = {
        (dataset, network) for dataset in PERFORMANCE_DATASETS for network in PERFORMANCE_NETWORKS
    }
    aggregated_sources: dict[str, list[dict[str, Any]]] = {}
    for source_id, dimensions in source_samples.items():
        if set(dimensions) != expected_dimensions:
            raise EvidenceError("resource source does not cover all four dimensions")
        aggregated_sources[source_id] = [
            _aggregate_dimension_samples(dimensions[(dataset, network)])
            for dataset in PERFORMANCE_DATASETS
            for network in PERFORMANCE_NETWORKS
        ]
    if len(base_operations) != PERFORMANCE_MAPPED_OPERATION_COUNT:
        raise EvidenceError("performance collection must retain all 218 operation mappings")
    if (
        len(source_samples) != PERFORMANCE_MEASUREMENT_SOURCE_COUNT
        or len(applicable_paths or ()) != PERFORMANCE_MEASUREMENT_SOURCE_COUNT
    ):
        raise EvidenceError(
            "performance collection must execute exactly 7 measurement-source families"
        )
    merged_operations: list[dict[str, Any]] = []
    for operation_id in sorted(base_operations):
        row = {
            key: value
            for key, value in base_operations[operation_id].items()
            if key != "measurements"
        }
        source_id = row.get("measurement_source_operation_id")
        if source_id is None:
            measurements = []
        elif operation_id == source_id:
            measurements = aggregated_sources[str(source_id)]
        else:
            measurements = [
                {
                    "dataset": measurement["dataset"],
                    "network": measurement["network"],
                    "executed": False,
                    "measurement_source_operation_id": source_id,
                    "resource_path": row["resource_path"],
                    "equivalence_basis": row["equivalence_basis"],
                    "equivalence_basis_sha256": row["equivalence_basis_sha256"],
                    "source_measurement_sha256": _canonical_sha256(measurement),
                }
                for measurement in aggregated_sources[str(source_id)]
            ]
        merged_operations.append({**row, "measurements": measurements})
    return {
        "run_count": len(runs),
        "working_database_count": len(working_databases),
        "mapped_operation_count": len(merged_operations),
        "measured_resource_path_count": len(applicable_paths or ()),
        "measurement_source_operation_count": len(source_samples),
        "physical_measurement_count": sum(
            len(samples)
            for dimensions in source_samples.values()
            for samples in dimensions.values()
        ),
        "template_databases": template_databases,
        "entry_operations": merged_operations,
        "scenarios": scenarios,
    }


def load_performance_run_plan(
    path: Path,
    *,
    expected_binding: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Load the secret-free fixed run plan and require explicit fresh clones."""
    payload = _json_object(path, label="performance run plan")
    if payload.get("schema") != "costflow.product_operation_performance.run_plan.v1":
        raise EvidenceError("performance run plan schema mismatch")
    binding = payload.get("release_binding")
    if not isinstance(binding, Mapping) or not set(_FORMAL_RELEASE_FIELDS).issubset(binding):
        raise EvidenceError("performance run plan release binding is missing")
    actual_binding = {
        field: str(binding.get(field) or "").strip() for field in _FORMAL_RELEASE_FIELDS
    }
    if actual_binding["release_version"] != RELEASE_VERSION:
        raise EvidenceError("performance run plan release version mismatch")
    actual_binding["commit"] = _hex(actual_binding["commit"], 40, label="performance plan commit")
    actual_binding["tree"] = _hex(actual_binding["tree"], 40, label="performance plan tree")
    for field in _FORMAL_RELEASE_FIELDS[4:]:
        actual_binding[field] = _hex(actual_binding[field], 64, label=f"performance plan {field}")
    if expected_binding is not None and actual_binding != dict(expected_binding):
        raise EvidenceError("performance run plan release binding mismatch")
    raw_runs = payload.get("runs")
    expected = performance_run_matrix()
    if not isinstance(raw_runs, list) or len(raw_runs) != len(expected):
        raise EvidenceError("performance run plan must contain exactly 12 runs")
    validated: list[dict[str, Any]] = []
    working_databases: set[str] = set()
    templates: dict[str, str] = {}
    for expected_run, raw in zip(expected, raw_runs, strict=True):
        if not isinstance(raw, Mapping) or any(
            raw.get(key) != value for key, value in expected_run.items()
        ):
            raise EvidenceError("performance run plan matrix identity mismatch")
        template = str(raw.get("template_database") or "").strip()
        working = str(raw.get("working_database") or "").strip()
        if (
            not template
            or not working.startswith("costflow_semantic_")
            or working in working_databases
        ):
            raise EvidenceError("performance plan working databases must be unique")
        working_databases.add(working)
        prior = templates.setdefault(str(expected_run["dataset"]), template)
        if prior != template:
            raise EvidenceError("performance dataset template database mismatch")
        origin = urlsplit(str(raw.get("origin_url") or ""))
        proxy = urlsplit(str(raw.get("proxy_url") or ""))
        ca_path = Path(str(raw.get("ca_path") or "")).resolve()
        runtime_dsn_env = str(raw.get("runtime_dsn_env") or "").strip()
        business_runtime_dsn_env = str(raw.get("business_runtime_dsn_env") or "").strip()
        if (
            origin.scheme != "https"
            or str(origin.hostname or "").lower() not in {"127.0.0.1", "localhost"}
            or origin.port != 63511
        ):
            raise EvidenceError("performance plan origin must be fixed loopback HTTPS")
        if proxy.scheme != "http" or not proxy.hostname or not proxy.port:
            raise EvidenceError("performance plan proxy must be explicit HTTP CONNECT")
        if not ca_path.is_file():
            raise EvidenceError("performance plan CA file is missing")
        if (
            not runtime_dsn_env
            or not business_runtime_dsn_env
            or business_runtime_dsn_env == runtime_dsn_env
            or raw.get("backend") != BUSINESS_ENDPOINT
            or raw.get("python_runtime")
            != {
                **PORTABLE_PYTHON_IDENTITY,
                "business_worker_count": BUSINESS_WORKER_COUNT,
            }
        ):
            raise EvidenceError("performance plan Business runtime identity mismatch")
        clone = raw.get("fresh_clone")
        if (
            not isinstance(clone, Mapping)
            or clone.get("ready") is not True
            or clone.get("before_absent") is not True
            or clone.get("template_database") != template
            or clone.get("working_database") != working
            or not isinstance(clone.get("content_proof"), Mapping)
        ):
            raise EvidenceError("performance run lacks an explicit fresh-clone receipt")
        _validated_content_proof(clone["content_proof"])
        validated.append({**dict(raw), "ca_path": str(ca_path)})
    if set(templates) != set(PERFORMANCE_DATASETS) or len(set(templates.values())) != 2:
        raise EvidenceError("performance plan requires two distinct template databases")
    return validated


def _planned_dsn(
    value: str,
    *,
    database: str,
    label: str,
    expected_port: int,
) -> tuple[str, int, str, str]:
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        port = None
    host = str(parsed.hostname or "").lower()
    database_name = parsed.path.lstrip("/")
    username = str(parsed.username or "")
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or host not in {"127.0.0.1", "localhost"}
        or port != expected_port
        or database_name != database
        or not username
    ):
        raise EvidenceError(f"{label} DSN does not bind the planned loopback database")
    return host, int(port), database_name, username


def _drop_task_databases(admin_dsn: str, databases: Sequence[str]) -> None:
    import psycopg
    from psycopg import sql

    targets = tuple(dict.fromkeys(databases))
    if not targets:
        return
    failures: list[str] = []
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            with connection.cursor() as cursor:
                for database in reversed(targets):
                    try:
                        cursor.execute(
                            sql.SQL("drop database if exists {} with (force)").format(
                                sql.Identifier(database)
                            )
                        )
                    except Exception as exc:
                        failures.append(f"{database}:{type(exc).__name__}")
                cursor.execute(
                    "select datname from pg_database where datname = any(%s)",
                    (list(targets),),
                )
                remaining = sorted(str(row[0]) for row in cursor.fetchall())
    except Exception as exc:
        raise EvidenceError(
            f"task performance clone cleanup connection failed:{type(exc).__name__}"
        ) from exc
    if failures or remaining:
        raise EvidenceError(
            "task performance clone cleanup did not reach zero:"
            f"failures={failures};remaining={remaining}"
        )


def _create_fresh_performance_databases(
    admin_dsn: str,
    *,
    templates: Mapping[str, str],
    working_databases: Sequence[str],
    dataset_sequence: Sequence[str] | None = None,
) -> tuple[str, ...]:
    import psycopg
    from psycopg import sql

    created: list[str] = []
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute("select current_database()")
                admin_database = str(cursor.fetchone()[0])
                all_names = set(templates.values()) | set(working_databases)
                invalid_names = sorted(
                    name
                    for name in all_names
                    if len(name.encode("utf-8")) > 63
                    or re.fullmatch(r"[a-z][a-z0-9_]*", name) is None
                )
                if invalid_names:
                    raise EvidenceError(
                        f"performance database identifiers are unsafe: {invalid_names}"
                    )
                if admin_database in all_names:
                    raise EvidenceError(
                        "clone admin database must be outside the task templates/runs"
                    )
                cursor.execute(
                    "select datname from pg_database where datname = any(%s)",
                    (list(all_names),),
                )
                existing = {str(row[0]) for row in cursor.fetchall()}
                missing_templates = set(templates.values()) - existing
                existing_working = set(working_databases) & existing
                if missing_templates or existing_working:
                    raise EvidenceError(
                        "performance clone admission failed: "
                        f"missing_templates={sorted(missing_templates)}; "
                        f"existing_working={sorted(existing_working)}"
                    )
                datasets = (
                    tuple(dataset_sequence)
                    if dataset_sequence is not None
                    else tuple(str(spec["dataset"]) for spec in performance_run_matrix())
                )
                for dataset, working in zip(datasets, working_databases, strict=True):
                    template = templates[dataset]
                    cursor.execute(
                        sql.SQL("create database {} template {}").format(
                            sql.Identifier(working),
                            sql.Identifier(template),
                        )
                    )
                    created.append(working)
        return tuple(created)
    except Exception as exc:
        cleanup_error: EvidenceError | None = None
        if created:
            try:
                _drop_task_databases(admin_dsn, created)
            except EvidenceError as cleanup_exc:
                cleanup_error = cleanup_exc
        if cleanup_error is not None:
            raise EvidenceError(
                "performance database creation failed and cleanup was incomplete:"
                f"primary={type(exc).__name__};cleanup={cleanup_error}"
            ) from exc
        if isinstance(exc, EvidenceError):
            raise
        raise EvidenceError(f"performance database creation failed:{type(exc).__name__}") from exc


def prepare_performance_run_plan(args: argparse.Namespace) -> dict[str, Any]:
    source = {
        "commit": str(args.source_commit or "").strip(),
        "tree": str(args.source_tree or "").strip(),
    }
    if _checkout_binding(ROOT) != source:
        raise EvidenceError("performance plan source does not match the actual checkout")
    _require_clean_checkout(ROOT)
    release_binding, _business_evidence = bind_formal_business_evidence(
        args.business_scenario,
        args.business_gate,
        expected_source=source,
    )
    business_scenario, _scenario_descriptor = _formal_json_descriptor(
        args.business_scenario,
        label="formal BUSINESS scenario",
    )
    producer_inputs = business_scenario.get("producer_inputs")
    runtime_declared = (
        producer_inputs.get("cloud_runtime_contract")
        if isinstance(producer_inputs, Mapping)
        else None
    )
    if not isinstance(runtime_declared, Mapping):
        raise EvidenceError("formal BUSINESS cloud runtime contract is missing")
    runtime_contract_path = Path(str(runtime_declared.get("path") or "")).resolve()
    runtime_actual = _formal_file_descriptor(
        runtime_contract_path,
        label="formal BUSINESS cloud runtime contract",
    )
    try:
        runtime_declared_bytes = int(runtime_declared.get("bytes"))
    except (TypeError, ValueError):
        raise EvidenceError("formal BUSINESS cloud runtime contract bytes are invalid") from None
    if (
        runtime_contract_path != Path(runtime_actual["path"])
        or runtime_declared_bytes != runtime_actual["bytes"]
        or str(runtime_declared.get("sha256") or "").strip().lower() != runtime_actual["sha256"]
    ):
        raise EvidenceError("formal BUSINESS cloud runtime contract descriptor mismatched")
    from scripts.phase9_semantic_parity_cloud_adapter import _semantic_runtime_contract

    semantic_runtime_template = _semantic_runtime_contract(runtime_contract_path)
    if set(semantic_runtime_template["identities"]) != {
        "account_a",
        "account_b",
        "denied",
    }:
        raise EvidenceError("formal PRODUCT requires A/B/denied runtime identities")
    runtime_release_identity = semantic_runtime_template.get("release_identity")
    if not isinstance(runtime_release_identity, Mapping) or any(
        str(runtime_release_identity.get(field) or "").strip() != release_binding[field]
        for field in _FORMAL_RELEASE_FIELDS
    ):
        raise EvidenceError("formal BUSINESS runtime release identity mismatched")
    required_session_pairs = tuple(
        sorted(
            (
                str(identity.get("session_id") or ""),
                str(identity.get("user_id") or ""),
            )
            for identity in semantic_runtime_template["identities"].values()
        )
    )
    if any(not all(pair) for pair in required_session_pairs):
        raise EvidenceError("formal PRODUCT runtime session identities are incomplete")
    output = args.output.resolve()
    if output.exists():
        raise EvidenceError(f"performance run plan output already exists: {output}")
    admin_dsn_env = str(args.admin_dsn_env or "").strip()
    admin_dsn = str(os.environ.get(admin_dsn_env) or "")
    parsed_admin = urlsplit(admin_dsn)
    try:
        admin_port = parsed_admin.port
    except ValueError:
        admin_port = None
    if (
        not admin_dsn_env
        or parsed_admin.scheme not in {"postgres", "postgresql"}
        or str(parsed_admin.hostname or "").lower() not in {"127.0.0.1", "localhost"}
        or admin_port is None
    ):
        raise EvidenceError("performance clone admin DSN must be explicit loopback PostgreSQL")
    templates = {
        "production": str(args.production_template_database or "").strip(),
        "synthetic_2x": str(args.synthetic_template_database or "").strip(),
    }
    if not all(templates.values()) or len(set(templates.values())) != 2:
        raise EvidenceError("performance plan requires two distinct template databases")
    prefix = str(args.working_database_prefix or "").strip()
    if not prefix.startswith("costflow_semantic_"):
        raise EvidenceError(
            "performance working database prefix must identify disposable semantic databases"
        )
    matrix = performance_run_matrix()
    working_databases = tuple(f"{prefix}_{int(spec['run_index']):02d}" for spec in matrix)
    if len(set(working_databases)) != len(matrix) or any(
        len(name.encode("utf-8")) > 63 or re.fullmatch(r"[a-z][a-z0-9_]*", name) is None
        for name in working_databases
    ):
        raise EvidenceError("performance working database names are unsafe or non-unique")
    ca_path = args.ca_path.resolve()
    if not ca_path.is_file():
        raise EvidenceError("performance plan CA file is missing")
    planned: list[dict[str, Any]] = []
    for spec, working in zip(matrix, working_databases, strict=True):
        index = int(spec["run_index"])
        try:
            proof_env = str(args.proof_dsn_env_template).format(run_index=index)
            business_env = str(args.business_dsn_env_template).format(run_index=index)
        except (IndexError, KeyError, ValueError) as exc:
            raise EvidenceError("performance DSN environment template is invalid") from exc
        proof_dsn = str(os.environ.get(proof_env) or "")
        business_dsn = str(os.environ.get(business_env) or "")
        if not proof_dsn or not business_dsn or proof_env == business_env:
            raise EvidenceError("performance proof and Business DSN identities must be distinct")
        proof_identity = _planned_dsn(
            proof_dsn,
            database=working,
            label="proof",
            expected_port=int(admin_port),
        )
        business_identity = _planned_dsn(
            business_dsn,
            database=working,
            label="Business",
            expected_port=int(admin_port),
        )
        if business_identity[3] != "costflow_business" or proof_identity[3] == business_identity[3]:
            raise EvidenceError(
                "performance Business DSN must use costflow_business and remain distinct from proof"
            )
        planned.append(
            {
                **spec,
                "template_database": templates[str(spec["dataset"])],
                "working_database": working,
                "origin_url": str(args.origin_url),
                "proxy_url": (
                    str(args.normal_proxy_url)
                    if spec["network"] == "normal"
                    else str(args.weak_proxy_url)
                ),
                "ca_path": str(ca_path),
                "runtime_dsn_env": proof_env,
                "business_runtime_dsn_env": business_env,
                "backend": BUSINESS_ENDPOINT,
                "python_runtime": {
                    **PORTABLE_PYTHON_IDENTITY,
                    "business_worker_count": BUSINESS_WORKER_COUNT,
                },
            }
        )
    created = _create_fresh_performance_databases(
        admin_dsn,
        templates=templates,
        working_databases=working_databases,
    )
    published_by_this_call = False
    try:
        runs: list[dict[str, Any]] = []
        for row in planned:
            try:
                proof = _inspect_clone_content(
                    str(os.environ.get(str(row["runtime_dsn_env"])) or ""),
                    expected_database=str(row["working_database"]),
                    runtime_dsn=str(os.environ.get(str(row["business_runtime_dsn_env"])) or ""),
                    required_session_pairs=required_session_pairs,
                )
            except Exception as exc:
                raise EvidenceError(
                    "performance clone inspection failed:"
                    f"run_index={row['run_index']};error={type(exc).__name__}"
                ) from exc
            runs.append(
                {
                    **row,
                    "fresh_clone": {
                        "ready": True,
                        "before_absent": True,
                        "template_database": row["template_database"],
                        "working_database": row["working_database"],
                        "active_source_row_count": proof["active_source"]["row_count"],
                        "content_proof": proof,
                    },
                }
            )
        payload = {
            "schema": "costflow.product_operation_performance.run_plan.v1",
            "release_binding": release_binding,
            "runs": runs,
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            with output.open("x", encoding="utf-8", newline="\n") as handle:
                published_by_this_call = True
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            load_performance_run_plan(output, expected_binding=release_binding)
        except Exception as exc:
            if published_by_this_call:
                output.unlink(missing_ok=True)
                published_by_this_call = False
            raise EvidenceError(
                f"performance run plan publication failed:{type(exc).__name__}"
            ) from exc
        return payload
    except Exception as exc:
        cleanup_error: EvidenceError | None = None
        try:
            _drop_task_databases(admin_dsn, created)
        except EvidenceError as cleanup_exc:
            cleanup_error = cleanup_exc
        if published_by_this_call:
            output.unlink(missing_ok=True)
        if cleanup_error is not None:
            raise EvidenceError(
                "performance run plan preparation failed and cleanup was incomplete:"
                f"primary={type(exc).__name__};cleanup={cleanup_error}"
            ) from exc
        if isinstance(exc, EvidenceError):
            raise
        raise EvidenceError(
            f"performance run plan preparation failed:{type(exc).__name__}"
        ) from exc


def _validated_content_proof(value: Mapping[str, Any]) -> dict[str, Any]:
    proof = dict(value)
    active = proof.get("active_source")
    split = proof.get("canonical_split")
    migration = proof.get("migration")
    if (
        set(proof) != {"active_source", "canonical_split", "migration"}
        or not isinstance(active, Mapping)
        or not isinstance(split, Mapping)
        or not isinstance(migration, Mapping)
    ):
        raise EvidenceError("performance clone content proof is incomplete")
    partitions = active.get("partitions")
    if (
        set(active) != {"row_count", "partitions"}
        or type(active.get("row_count")) is not int
        or active["row_count"] < 0
        or not isinstance(partitions, Mapping)
        or set(partitions) != {"payment_lark", "ramp", "speed_lark"}
        or any(type(count) is not int or count < 0 for count in partitions.values())
        or sum(partitions.values()) != active["row_count"]
    ):
        raise EvidenceError("performance clone active-source proof is invalid")
    if (
        set(split) != {"joined_active_rows", "canonical_sha256"}
        or type(split.get("joined_active_rows")) is not int
        or split["joined_active_rows"] < 0
        or re.fullmatch(r"[0-9a-f]{64}", str(split.get("canonical_sha256") or "").lower())
        is None
    ):
        raise EvidenceError("performance clone canonical-split proof is invalid")
    migration_keys = {
        "generated_expression_sha256",
        "index_definition_sha256",
        "ledger_readback_sha256",
        "schema_identity_count",
        "schema_identity_sha256",
    }
    if (
        set(migration) != migration_keys
        or type(migration.get("schema_identity_count")) is not int
        or migration["schema_identity_count"] < 0
        or any(
            re.fullmatch(r"[0-9a-f]{64}", str(migration.get(key) or "").lower()) is None
            for key in migration_keys - {"schema_identity_count"}
        )
    ):
        raise EvidenceError("performance clone migration proof is invalid")
    return proof


def _inspect_clone_content(
    dsn: str,
    *,
    expected_database: str | None = None,
    runtime_dsn: str | None = None,
    required_session_pairs: Sequence[tuple[str, str]] = (),
) -> dict[str, Any]:
    """Read strong public-content and migration identity from one clone."""

    import psycopg
    from psycopg.rows import dict_row

    scripts_root = str(ROOT / "scripts")
    if scripts_root not in sys.path:
        sys.path.insert(0, scripts_root)
    from phase9_business_api_deploy import (  # noqa: PLC0415
        _migration_contracts,
        _migration_ledger_readback_sql,
        _migration_schema_readback_sql,
        _parse_migration_readback,
    )

    try:
        with psycopg.connect(dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("select current_database() as current_database")
                current_database = str(cursor.fetchone()["current_database"])
                if expected_database is not None and current_database != expected_database:
                    raise EvidenceError(
                        "connected database does not match planned working database"
                    )
                cursor.execute(
                    """
                    select source_key,count(*)::bigint as row_count
                    from source_transactions
                    where coalesce(is_deleted,0)=0
                    group by source_key order by source_key
                    """
                )
                partitions = {
                    str(row["source_key"]): int(row["row_count"]) for row in cursor.fetchall()
                }
                cursor.execute(
                    """
                    select split.org_id,source.source_key,split.record_key,
                      split.record_id,split.row_id,split.parent_row_id,split.level,
                      split.sort_order,
                      not exists(
                        select 1 from split_rows child
                        where child.org_id=split.org_id
                          and child.record_key=split.record_key
                          and child.parent_row_id=split.row_id
                          and coalesce(child.is_deleted,0)=0
                      ) as is_leaf,
                      split.project_name,split.cost_code,
                      split.recognized_project_id,
                      split.recognized_project_state,
                      split.recognized_project_name,
                      split.recognized_cost_code,
                      split.recognized_cost_code_state,
                      split.recognized_cost_code_desc,split.split_amount,
                      (coalesce(split.is_user_modified,0)=1) as is_user_modified,
                      source.source_batch_id
                    from split_rows split
                    join source_transactions source
                      on source.source_key in ('speed_lark','ramp','payment_lark')
                     and source.record_key=split.record_key
                     and coalesce(source.is_deleted,0)=0
                    where split.org_id='local' and coalesce(split.is_deleted,0)=0
                    order by source.source_key,split.record_key,
                      split.sort_order,split.row_id
                    """
                )
                split_lines = []
                for row in cursor.fetchall():
                    normalized: dict[str, Any] = {}
                    for key, value in sorted(row.items()):
                        if key == "split_amount":
                            try:
                                value = format(
                                    Decimal(str(value or 0)).normalize(),
                                    "f",
                                )
                            except InvalidOperation:
                                value = str(value)
                        elif value is not None and not isinstance(
                            value,
                            (bool, int, float, str),
                        ):
                            value = str(value)
                        normalized[str(key)] = value
                    split_lines.append(
                        json.dumps(
                            normalized,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    )
                split_lines.sort()
                cursor.execute(_migration_ledger_readback_sql())
                ledger_rows = [str(next(iter(row.values()))) for row in cursor.fetchall()]
                ledger_stdout = "\n".join(ledger_rows) + "\n"
                cursor.execute(_migration_schema_readback_sql())
                schema_stdout = "\n".join(
                    str(next(iter(row.values()))) for row in cursor.fetchall()
                )
        if runtime_dsn is not None:
            with psycopg.connect(runtime_dsn, row_factory=dict_row) as runtime_connection:
                with runtime_connection.cursor() as runtime_cursor:
                    runtime_cursor.execute(
                        "select current_database() as current_database,current_user as current_user"
                    )
                    runtime_identity = runtime_cursor.fetchone()
                    if (
                        str(runtime_identity["current_database"]) != expected_database
                        or str(runtime_identity["current_user"]) != "costflow_business"
                    ):
                        raise EvidenceError(
                            "performance Business runtime database identity mismatched"
                        )
                    runtime_cursor.execute(
                        """
                        select session_id::text as session_id,user_id::text as user_id
                        from cloud_sessions
                        where revoked_at is null
                          and login_at >= now() - interval '7 days'
                        order by session_id,user_id
                        """
                    )
                    actual_sessions = tuple(
                        (str(row["session_id"]), str(row["user_id"]))
                        for row in runtime_cursor.fetchall()
                    )
                    if actual_sessions != tuple(sorted(required_session_pairs)):
                        raise EvidenceError(
                            "performance Business runtime session authority mismatched"
                        )
                    runtime_cursor.execute(
                        "select * from business_flow_projection_leaf_rows where false"
                    )
    except Exception as exc:
        raise EvidenceError("performance runtime strong clone inspection failed") from exc
    split_digest = hashlib.sha256()
    for line in split_lines:
        split_digest.update(line.encode("utf-8"))
        split_digest.update(b"\n")
    try:
        migration = _parse_migration_readback(
            ledger_stdout=ledger_stdout,
            schema_stdout=schema_stdout,
            contracts=_migration_contracts(),
        )
    except Exception as exc:
        raise EvidenceError("performance runtime migration proof failed") from exc
    return _validated_content_proof(
        {
            "active_source": {
                "row_count": sum(partitions.values()),
                "partitions": partitions,
            },
            "canonical_split": {
                "joined_active_rows": len(split_lines),
                "canonical_sha256": split_digest.hexdigest(),
            },
            "migration": {
                key: migration[key]
                for key in (
                    "generated_expression_sha256",
                    "index_definition_sha256",
                    "ledger_readback_sha256",
                    "schema_identity_count",
                    "schema_identity_sha256",
                )
            },
        }
    )


def collect_readiness_diagnostics(
    expected_ids: Sequence[str],
    validator: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Collect the PRODUCT family's finite readiness inventory."""
    return collect_all_readiness(
        family="PRODUCT",
        expected_ids=expected_ids,
        validator=validator,
    )


_FORMAL_RELEASE_FIELDS = (
    "release_version",
    "commit",
    "tree",
    "source_archive_path",
    "source_archive_sha256",
    "migration_ledger_hash",
    "canonical_snapshot_sha256",
    "fixture_manifest_sha256",
    "runtime_manifest_sha256",
    "oracle_profile_hash",
    "database_fingerprint",
)
_FORMAL_PRODUCER_INPUTS = {
    "source_archive": "source_archive_sha256",
    "canonical_snapshot": "canonical_snapshot_sha256",
    "migration_ledger": "migration_ledger_hash",
    "fixture_manifest": "fixture_manifest_sha256",
    "runtime_manifest": "runtime_manifest_sha256",
}

_PERFORMANCE_NUMERIC_FIELDS = (
    "feedback_ms",
    "stable_ms",
    "stable_p95_ms",
    "stable_max_ms",
    "event_loop_p95_gap_ms",
    "event_loop_max_gap_ms",
    "http_request_count",
    "http_bytes",
    "server_query_job_ms",
    "server_query_job_p95_ms",
    "server_query_job_max_ms",
    "affected_records",
    "affected_projections",
    "repaint_count",
    "local_business_writes",
    "second_client_visible_ms",
    "second_client_visible_p95_ms",
    "second_client_visible_max_ms",
    "incremental_projection_p95_ms",
    "incremental_projection_max_ms",
    "progress_interval_ms",
)
_PERFORMANCE_FALSE_FIELDS = (
    "triggered_full_table_read",
    "triggered_full_rebuild",
    "sync_engine",
    "sync_queue",
    "polling",
    "ui_thread_io",
)


class EvidenceError(ValueError):
    """Raised when a harness run cannot become release evidence."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checkout_binding(root: Path) -> dict[str, str]:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            text=True,
            stderr=subprocess.STDOUT,
        ).strip()
        tree = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=root,
            text=True,
            stderr=subprocess.STDOUT,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise EvidenceError("PRODUCT checkout identity is not mechanically readable") from exc
    return {
        "commit": _hex(commit, 40, label="PRODUCT checkout commit"),
        "tree": _hex(tree, 40, label="PRODUCT checkout tree"),
    }


def _require_clean_checkout(root: Path) -> None:
    try:
        status = subprocess.check_output(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=root,
            text=True,
            stderr=subprocess.STDOUT,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise EvidenceError("PRODUCT checkout status is not mechanically readable") from exc
    if status:
        raise EvidenceError("formal PRODUCT producer requires a clean checkout")


def _progress_log_state(path: Path) -> dict[str, Any]:
    last_started = ""
    last_completed = ""
    current_stage = ""
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.startswith("PRODUCT_PROGRESS "):
                continue
            try:
                event = json.loads(line.removeprefix("PRODUCT_PROGRESS "))
            except json.JSONDecodeError:
                continue
            if not isinstance(event, Mapping):
                continue
            operation_id = str(event.get("operation_id") or "")
            stage = str(event.get("stage") or "")
            phase = str(event.get("event") or "")
            if phase == "start":
                last_started = operation_id
                current_stage = stage
            elif phase == "done" and stage in {"operation", "scenario"}:
                last_completed = operation_id
                current_stage = stage
    descriptor = _descriptor(path) if path.is_file() else None
    return {
        "log": descriptor,
        "last_started": last_started,
        "last_completed": last_completed,
        "current_stage": current_stage,
    }


def _real_ui_driver_path() -> Path:
    return REAL_UI_DRIVER_PATH.resolve()


def _fixed_real_ui_command(
    args: argparse.Namespace,
    raw_path: Path,
    *,
    performance_run: Mapping[str, Any] | None = None,
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        REAL_UI_DRIVER_MODULE,
        "--kind",
        "current",
        "--contract",
        str(args.contract.resolve()),
        "--entry-inventory",
        str(args.entry_inventory.resolve()),
        "--runtime-root",
        str(ROOT),
        "--fixture",
        str(args.fixture.resolve()),
        "--output",
        str(raw_path.resolve()),
    ]
    if args.runtime_required_manifest is not None:
        command.extend(
            [
                "--runtime-required-manifest",
                str(args.runtime_required_manifest.resolve()),
            ]
        )
    if performance_run is not None:
        command.extend(
            [
                "--performance-run-index",
                str(performance_run["run_index"]),
                "--performance-dataset",
                str(performance_run["dataset"]),
                "--performance-network",
                str(performance_run["network"]),
                "--performance-sample-index",
                str(performance_run["sample_index"]),
                "--performance-template-database",
                str(performance_run["template_database"]),
                "--performance-working-database",
                str(performance_run["working_database"]),
                "--performance-origin-url",
                str(performance_run["origin_url"]),
                "--performance-proxy-url",
                str(performance_run["proxy_url"]),
                "--performance-ca-path",
                str(Path(str(performance_run["ca_path"])).resolve()),
            ]
        )
        if performance_run.get("include_scenarios") is True:
            command.append("--performance-include-scenarios")
    return command


def _json_object(path: Path, *, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} is not readable JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise EvidenceError(f"{label} must be a JSON object")
    return payload


def _hex(value: str, length: int, *, label: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != length or any(char not in "0123456789abcdef" for char in clean):
        raise EvidenceError(f"{label} must be {length} hexadecimal characters")
    return clean


def _descriptor(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise EvidenceError(f"artifact is missing: {resolved}")
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }


def _canonical_sha256(value: Any) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _formal_file_descriptor(path: Path, *, label: str) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise EvidenceError(f"{label} is missing: {resolved}")
    before = resolved.stat()
    digest = _sha256(resolved)
    after = resolved.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise EvidenceError(f"{label} changed while it was being bound")
    return {
        "path": str(resolved),
        "bytes": after.st_size,
        "sha256": digest,
    }


def _formal_json_descriptor(
    path: Path,
    *,
    label: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise EvidenceError(f"{label} is missing: {resolved}")
    before = resolved.stat()
    try:
        raw = resolved.read_bytes()
        payload = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} is not readable JSON: {resolved}") from exc
    after = resolved.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise EvidenceError(f"{label} changed while it was being bound")
    if not isinstance(payload, dict):
        raise EvidenceError(f"{label} must be a JSON object")
    return payload, {
        "path": str(resolved),
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def bind_formal_business_evidence(
    scenario_path: Path,
    gate_path: Path,
    *,
    expected_source: Mapping[str, str],
    expected_release_version: str = RELEASE_VERSION,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Recompute the formal BUSINESS input descriptors and release identity."""

    if expected_release_version not in SUPPORTED_RELEASE_VERSIONS:
        raise EvidenceError("formal BUSINESS release version is unsupported")
    if expected_release_version != RELEASE_VERSION:
        try:
            formal = load_business_performance_binding(
                scenario_path,
                gate_path,
                expected_release_version=expected_release_version,
                expected_source=expected_source,
            )
        except BusinessPerformanceBindingError as exc:
            raise EvidenceError(f"formal BUSINESS binding invalid:{exc}") from None
        return (
            {field: formal["binding"][field] for field in _FORMAL_RELEASE_FIELDS},
            formal["business_evidence"],
        )

    scenario, scenario_descriptor = _formal_json_descriptor(
        scenario_path,
        label="formal BUSINESS scenario",
    )
    gate, gate_descriptor = _formal_json_descriptor(
        gate_path,
        label="formal BUSINESS Gate",
    )
    if any(
        item.get("schema") == "costflow.product_business_evidence_binding.v1"
        or item.get("execution_performed") is False
        or str(item.get("acceptance_status") or "").casefold() == "unverified"
        or str(item.get("terminal_status") or "").casefold() == "unverified"
        for item in (scenario, gate)
    ):
        raise EvidenceError("formal BUSINESS evidence is not executed")
    raw_identity = scenario.get("release_identity")
    if not isinstance(raw_identity, Mapping) or not set(_FORMAL_RELEASE_FIELDS).issubset(
        raw_identity
    ):
        raise EvidenceError("formal BUSINESS scenario release_identity is incomplete")
    identity = {
        field: str(raw_identity.get(field) or "").strip() for field in _FORMAL_RELEASE_FIELDS
    }
    if identity["release_version"] != RELEASE_VERSION:
        raise EvidenceError(f"formal BUSINESS release_version must equal {RELEASE_VERSION}")
    identity["commit"] = _hex(identity["commit"], 40, label="formal BUSINESS commit")
    identity["tree"] = _hex(identity["tree"], 40, label="formal BUSINESS tree")
    for field in _FORMAL_RELEASE_FIELDS[4:]:
        identity[field] = _hex(identity[field], 64, label=f"formal BUSINESS {field}")
    if {
        "commit": identity["commit"],
        "tree": identity["tree"],
    } != dict(expected_source):
        raise EvidenceError("formal BUSINESS release identity does not match runner source")

    producer_inputs = scenario.get("producer_inputs")
    if not isinstance(producer_inputs, Mapping):
        raise EvidenceError("formal BUSINESS scenario producer_inputs are missing")
    verified_inputs: dict[str, dict[str, Any]] = {}
    for input_name, identity_field in _FORMAL_PRODUCER_INPUTS.items():
        declared = producer_inputs.get(input_name)
        if not isinstance(declared, Mapping):
            raise EvidenceError(f"formal BUSINESS producer input is missing: {input_name}")
        actual = _formal_file_descriptor(
            Path(str(declared.get("path") or "")),
            label=f"formal BUSINESS {input_name}",
        )
        try:
            declared_bytes = int(declared.get("bytes"))
        except (TypeError, ValueError):
            raise EvidenceError(
                f"formal BUSINESS producer input bytes are invalid: {input_name}"
            ) from None
        if (
            Path(str(declared.get("path") or "")).resolve() != Path(actual["path"])
            or declared_bytes != actual["bytes"]
            or str(declared.get("sha256") or "").strip().lower() != actual["sha256"]
            or identity[identity_field] != actual["sha256"]
        ):
            raise EvidenceError(
                f"formal BUSINESS producer input descriptor mismatched: {input_name}"
            )
        verified_inputs[input_name] = actual
    if Path(identity["source_archive_path"]).resolve() != Path(
        verified_inputs["source_archive"]["path"]
    ):
        raise EvidenceError("formal BUSINESS source_archive_path mismatched")
    if producer_inputs.get("oracle_profile_hash") != identity["oracle_profile_hash"]:
        raise EvidenceError("formal BUSINESS oracle_profile_hash mismatched")

    gate_identity = gate.get("release_identity")
    if (
        gate.get("gate") != "BUSINESS_SEMANTIC_PARITY_GATE"
        or gate.get("ready") is not True
        or (
            gate_identity is not None
            and (
                not isinstance(gate_identity, Mapping)
                or not set(_FORMAL_RELEASE_FIELDS).issubset(gate_identity)
                or any(
                    str(gate_identity.get(field) or "").strip() != identity[field]
                    for field in _FORMAL_RELEASE_FIELDS
                )
            )
        )
    ):
        raise EvidenceError("formal BUSINESS Gate is not GREEN for the same release identity")
    evidence = {
        "scenario": scenario_descriptor,
        "gate": gate_descriptor,
        "producer_inputs": verified_inputs,
    }
    return identity, evidence


def validate_formal_business_evidence(
    *,
    release_binding: Mapping[str, Any],
    business_evidence: Mapping[str, Any],
    expected_source: Mapping[str, str],
    expected_release_version: str = RELEASE_VERSION,
) -> dict[str, str]:
    scenario = business_evidence.get("scenario")
    gate = business_evidence.get("gate")
    if not isinstance(scenario, Mapping) or not isinstance(gate, Mapping):
        raise EvidenceError("formal BUSINESS scenario/Gate descriptors are missing")
    identity, actual = bind_formal_business_evidence(
        Path(str(scenario.get("path") or "")),
        Path(str(gate.get("path") or "")),
        expected_source=expected_source,
        expected_release_version=expected_release_version,
    )
    if dict(release_binding) != identity or dict(business_evidence) != actual:
        raise EvidenceError("formal BUSINESS evidence was not emitted from actual input bytes")
    return identity


def prepare_business_evidence_binding(args: argparse.Namespace) -> dict[str, Any]:
    """Bind supplied evidence without launching a UI, database or performance run."""
    source = {"commit": args.source_commit, "tree": args.source_tree}
    if _checkout_binding(ROOT) != source:
        raise EvidenceError("BUSINESS binding source does not match the actual checkout")
    _require_clean_checkout(ROOT)
    identity, evidence = bind_formal_business_evidence(
        args.business_scenario,
        args.business_gate,
        expected_source=source,
        expected_release_version=args.release_version,
    )
    return {
        "schema": "costflow.product_business_evidence_binding.v1",
        "release_version": args.release_version,
        "binding": source,
        "release_binding": identity,
        "business_evidence": evidence,
        "binding_verified": True,
        "acceptance_status": "unverified",
        "execution_performed": False,
    }


def _fixture_descriptor(
    path: Path,
    *,
    expected_source: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    payload = _json_object(path, label="deterministic fixture")
    if payload.get("schema") != FIXTURE_SCHEMA:
        raise EvidenceError(f"fixture schema must equal {FIXTURE_SCHEMA}")
    fixture_id = str(payload.get("fixture_id") or "").strip()
    if not fixture_id:
        raise EvidenceError("fixture_id is required")
    if not isinstance(payload.get("seed"), int):
        raise EvidenceError("fixture seed must be an integer")
    if not isinstance(payload.get("data"), dict) or not payload["data"]:
        raise EvidenceError("fixture data must be a non-empty object")
    if expected_source is not None and (
        fixture_id != f"phase8-formal-{expected_source['commit'][:8]}"
        or payload["data"].get("release_commit") != expected_source["commit"]
        or payload["data"].get("release_tree") != expected_source["tree"]
    ):
        raise EvidenceError("candidate fixture does not bind the exact release source")
    return {"schema": FIXTURE_SCHEMA, "fixture_id": fixture_id, **_descriptor(path)}


def _signed_gui_import_fixture_rows(
    *,
    fixture_template: Mapping[str, Any],
    template_path: Path,
    ramp_focused_prepare_path: Path,
) -> list[dict[str, Any]]:
    manifest_value = str(fixture_template.get("import_fixture_manifest") or "").strip()
    if not manifest_value:
        raise EvidenceError("candidate fixture import manifest is required")
    manifest_path = Path(manifest_value)
    if not manifest_path.is_absolute():
        manifest_path = template_path.parent / manifest_path
    manifest_path = manifest_path.resolve()
    manifest = _json_object(manifest_path, label="candidate import fixture manifest")
    raw_imports = manifest.get("imports")
    if not isinstance(raw_imports, list):
        raise EvidenceError("candidate import fixture manifest imports are required")
    imports: dict[str, Mapping[str, Any]] = {}
    for raw in raw_imports:
        row = raw if isinstance(raw, Mapping) else {}
        import_type = str(row.get("import_type") or "").strip()
        if not import_type or import_type in imports:
            raise EvidenceError("candidate import fixture identities must be unique")
        imports[import_type] = row
    if set(imports) != set(SIGNED_GUI_REQUIRED_IMPORTS):
        raise EvidenceError("candidate import fixture matrix is incomplete")

    rows: list[dict[str, Any]] = []
    for import_type in sorted(SIGNED_GUI_REQUIRED_IMPORTS - {"source_ramp"}):
        raw = imports[import_type]
        fixture_path = Path(str(raw.get("file") or ""))
        if not fixture_path.is_absolute():
            fixture_path = manifest_path.parent / fixture_path
        fixture_path = fixture_path.resolve()
        declared_sha = str(raw.get("sha256") or "").strip().lower()
        declared_size = raw.get("bytes")
        if (
            not fixture_path.is_file()
            or not isinstance(declared_size, int)
            or isinstance(declared_size, bool)
            or declared_size < 1
            or fixture_path.stat().st_size != declared_size
            or not re.fullmatch(r"[0-9a-f]{64}", declared_sha)
            or _sha256(fixture_path) != declared_sha
        ):
            raise EvidenceError(f"candidate import fixture changed: {import_type}")
        rows.append(
            {
                "import_type": import_type,
                "file": str(fixture_path),
                "size": declared_size,
                "sha256": declared_sha,
            }
        )

    ramp_prepare = _json_object(
        ramp_focused_prepare_path.resolve(),
        label="candidate Ramp focused prepare",
    )
    raw_ramp_inputs = ramp_prepare.get("real_inputs")
    if not isinstance(raw_ramp_inputs, list):
        raise EvidenceError("candidate Ramp focused inputs are required")
    ramp_inputs: dict[str, Mapping[str, Any]] = {}
    for raw in raw_ramp_inputs:
        row = raw if isinstance(raw, Mapping) else {}
        form_key = str(row.get("form_key") or "").strip().casefold()
        if form_key not in SIGNED_GUI_RAMP_FORMS or form_key in ramp_inputs:
            raise EvidenceError("candidate Ramp focused identities are invalid")
        ramp_inputs[form_key] = row
    if set(ramp_inputs) != set(SIGNED_GUI_RAMP_FORMS):
        raise EvidenceError("candidate Ramp focused matrix is incomplete")
    for form_key in sorted(SIGNED_GUI_RAMP_FORMS):
        raw = ramp_inputs[form_key]
        fixture_path = Path(str(raw.get("file") or ""))
        if not fixture_path.is_absolute():
            fixture_path = ramp_focused_prepare_path.parent / fixture_path
        fixture_path = fixture_path.resolve()
        declared_sha = str(raw.get("sha256") or "").strip().lower()
        if (
            not fixture_path.is_file()
            or fixture_path.stat().st_size < 1
            or not re.fullmatch(r"[0-9a-f]{64}", declared_sha)
            or _sha256(fixture_path) != declared_sha
        ):
            raise EvidenceError(f"candidate Ramp focused fixture changed: {form_key}")
        rows.append(
            {
                "import_type": "source_ramp",
                "form_key": form_key,
                "file": str(fixture_path),
                "size": fixture_path.stat().st_size,
                "sha256": declared_sha,
            }
        )
    return rows


def prepare_candidate_fixture(args: argparse.Namespace) -> dict[str, Any]:
    source = {
        "commit": _hex(args.source_commit, 40, label="candidate fixture commit"),
        "tree": _hex(args.source_tree, 40, label="candidate fixture tree"),
    }
    if _checkout_binding(ROOT) != source:
        raise EvidenceError("candidate fixture source does not match the actual checkout")
    _require_clean_checkout(ROOT)
    template = _json_object(args.template_fixture, label="candidate fixture template")
    _fixture_descriptor(args.template_fixture)
    data = dict(template["data"])
    data["release_commit"] = source["commit"]
    data["release_tree"] = source["tree"]
    payload = {
        **template,
        "fixture_id": f"phase8-formal-{source['commit'][:8]}",
        "data": data,
    }
    ramp_focused_prepare = getattr(args, "ramp_focused_prepare", None)
    if ramp_focused_prepare is not None:
        payload["signed_gui_import_fixtures"] = _signed_gui_import_fixture_rows(
            fixture_template=template,
            template_path=args.template_fixture.resolve(),
            ramp_focused_prepare_path=Path(ramp_focused_prepare).resolve(),
        )
    output = args.output.resolve()
    if output.exists():
        raise EvidenceError(f"candidate fixture output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with output.open("x", encoding="utf-8", newline="\n") as handle:
            created = True
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        descriptor = _fixture_descriptor(output, expected_source=source)
    except Exception:
        if created:
            output.unlink(missing_ok=True)
        raise
    return {"ready": True, "source_binding": source, "fixture": descriptor}


def _expanded_scenarios(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    for raw in contract.get("runtime_scenarios", []):
        if not isinstance(raw, Mapping):
            continue
        template = str(raw.get("id") or "")
        expansion = str(raw.get("expand") or "")
        if expansion:
            values = contract.get(expansion, [])
            token = "view" if expansion == "required_views" else "import_type"
            for value in values if isinstance(values, list) else []:
                item = dict(raw)
                item["id"] = template.format(**{token: value})
                expanded.append(item)
        else:
            expanded.append(dict(raw))
    return expanded


def _path_present(payload: Mapping[str, Any], dotted_path: str) -> bool:
    current: Any = payload
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False
        current = current[part]
    return True


def _validated_observations(
    payload: Mapping[str, Any],
    *,
    kind: str,
    fixture_sha256: str,
    contract: Mapping[str, Any],
    entry_inventory: Mapping[str, Any],
    phase: str,
    expected_runtime_binding: Mapping[str, str],
    expected_driver: Mapping[str, Any],
    required_operation_ids: set[str] | None = None,
    required_scenario_ids: set[str] | None = None,
    runtime_manifest_descriptor: Mapping[str, Any] | None = None,
    performance_child_run: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if payload.get("schema") != OBSERVATIONS_SCHEMA:
        raise EvidenceError(f"harness schema must equal {OBSERVATIONS_SCHEMA}")
    if str(payload.get("fixture_sha256") or "").lower() != fixture_sha256:
        raise EvidenceError("harness fixture SHA-256 does not match collector fixture")
    if payload.get("runtime_binding") != dict(expected_runtime_binding):
        raise EvidenceError("real-UI runtime_binding does not match the actual checkout")
    if payload.get("driver") != dict(expected_driver):
        raise EvidenceError("real-UI driver identity does not match tracked driver bytes")
    expected_evidence_phase = {
        "behavior": "behavior",
        "candidate_behavior": "candidate_behavior",
        "product_operation_performance": "product_operation_performance",
    }.get(phase)
    if (
        expected_evidence_phase is not None
        and payload.get("evidence_phase") != expected_evidence_phase
    ):
        raise EvidenceError(f"{expected_evidence_phase} runner received mismatched observations")
    isolation = payload.get("isolation")
    if not isinstance(isolation, dict) or any(
        isolation.get(field) is not expected
        for field, expected in (
            ("disposable_profile", True),
            ("host_business_data_access", False),
            ("fixture_reset", True),
        )
    ):
        raise EvidenceError("harness did not prove a disposable isolated fixture profile")

    expected_views = {str(item) for item in contract.get("required_views", [])}
    expected_imports = {str(item) for item in contract.get("required_imports", [])}
    actual_views = {str(item) for item in payload.get("views", [])}
    actual_imports = {str(item) for item in payload.get("imports", [])}
    if actual_views != expected_views:
        raise EvidenceError("harness views do not exactly cover the contract")
    if actual_imports != expected_imports:
        raise EvidenceError("harness imports do not exactly cover the contract")

    raw_scenarios = payload.get("scenarios")
    if not isinstance(raw_scenarios, list):
        raise EvidenceError("harness scenarios must be a list")
    scenarios: dict[str, dict[str, Any]] = {}
    for raw in raw_scenarios:
        if not isinstance(raw, dict):
            raise EvidenceError("every harness scenario must be an object")
        scenario_id = str(raw.get("id") or "")
        if not scenario_id or scenario_id in scenarios:
            raise EvidenceError("harness scenario IDs must be non-empty and unique")
        scenarios[scenario_id] = raw

    expected = {str(item.get("id") or ""): item for item in _expanded_scenarios(contract)}
    if required_scenario_ids is not None:
        if not required_scenario_ids <= set(expected):
            raise EvidenceError("runtime manifest references unknown scenario IDs")
        expected = {key: expected[key] for key in sorted(required_scenario_ids)}
    if (
        performance_child_run is not None
        and performance_child_run.get("include_scenarios") is not True
    ):
        expected = {}
    if set(scenarios) != set(expected):
        raise EvidenceError("harness scenarios do not exactly cover the contract")
    for scenario_id, required in expected.items():
        scenario = scenarios[scenario_id]
        if scenario.get("status") != "PASS":
            raise EvidenceError(f"scenario {scenario_id} did not PASS")
        execution = scenario.get("execution")
        if not isinstance(execution, dict) or execution.get("driver") != "real_ui":
            raise EvidenceError(f"scenario {scenario_id} lacks real_ui execution proof")
        if not str(execution.get("entrypoint") or "").strip():
            raise EvidenceError(f"scenario {scenario_id} lacks a UI entrypoint")
        for field in ("actions", "observed_control_ids"):
            values = execution.get(field)
            if (
                not isinstance(values, list)
                or not values
                or any(not str(value or "").strip() for value in values)
            ):
                raise EvidenceError(f"scenario {scenario_id} lacks {field}")
        state = scenario.get("state")
        if not isinstance(state, dict):
            raise EvidenceError(f"scenario {scenario_id} lacks structured state")
        for dotted_path in required.get("required_state_paths", []):
            if not _path_present(state, str(dotted_path)):
                raise EvidenceError(f"scenario {scenario_id} lacks state path {dotted_path}")
    entry_operations, entry_summary = validate_entry_operations(
        payload.get("entry_operations"),
        entry_inventory=entry_inventory,
        contract=contract,
        kind=kind,
        phase=phase,
        expected_operation_ids=required_operation_ids,
        performance_child_run=performance_child_run,
    )
    if runtime_manifest_descriptor is not None:
        observed_descriptor = payload.get("runtime_required_manifest")
        if observed_descriptor != dict(runtime_manifest_descriptor):
            raise EvidenceError("harness runtime-required manifest descriptor mismatch")
    return {
        "isolation": isolation,
        "views": sorted(actual_views),
        "imports": sorted(actual_imports),
        "scenarios": [scenarios[key] for key in sorted(scenarios)],
        "entry_operations": entry_operations,
        "entry_operation_summary": entry_summary,
        "runtime_required_manifest": (
            dict(runtime_manifest_descriptor) if runtime_manifest_descriptor is not None else None
        ),
        "runtime_binding": dict(expected_runtime_binding),
        "driver": dict(expected_driver),
    }


def validate_entry_operations(
    raw_operations: Any,
    *,
    entry_inventory: Mapping[str, Any],
    contract: Mapping[str, Any],
    kind: str,
    phase: str = "terminal",
    expected_operation_ids: set[str] | None = None,
    performance_child_run: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not isinstance(raw_operations, list):
        raise EvidenceError("entry_operations must be a list")
    expected_rows = entry_inventory.get("operations")
    if not isinstance(expected_rows, list):
        raise EvidenceError("entry inventory operations must be a list")
    expected = {
        str(row.get("operation_id") or ""): row for row in expected_rows if isinstance(row, Mapping)
    }
    if expected_operation_ids is not None:
        if not expected_operation_ids <= set(expected):
            raise EvidenceError("runtime manifest references unknown entry operation IDs")
        expected = {key: expected[key] for key in sorted(expected_operation_ids)}
    observed: dict[str, dict[str, Any]] = {}
    for raw in raw_operations:
        if not isinstance(raw, dict):
            raise EvidenceError("every entry operation must be an object")
        operation_id = str(raw.get("operation_id") or "")
        if not operation_id or operation_id in observed:
            raise EvidenceError("entry operation IDs must be non-empty and unique")
        observed[operation_id] = raw
    if set(observed) != set(expected):
        raise EvidenceError("observed operation_ids do not exactly match entry inventory")

    performance_phase = phase in {"product_operation_performance", "terminal"}
    performance = contract.get("performance_contract")
    if kind == "current" and performance_phase:
        if not isinstance(performance, Mapping):
            raise EvidenceError("performance_contract is required for current runner")
    else:
        performance = {}
    performance = performance if isinstance(performance, Mapping) else {}
    dimensions = {
        (str(dataset), str(network))
        for dataset in performance.get("datasets", [])
        for network in performance.get("networks", [])
    }
    validated: list[dict[str, Any]] = []
    slowest: list[dict[str, Any]] = []
    for operation_id in sorted(observed):
        row = observed[operation_id]
        expected_row = expected[operation_id]
        if row.get("scenario_id") != expected_row.get("scenario_id"):
            raise EvidenceError(f"entry operation {operation_id} scenario binding mismatch")
        measurements = row.get("measurements")
        if kind == "old" or phase == "candidate_behavior":
            if row.get("status") != "GREEN":
                raise EvidenceError(f"entry operation {operation_id} is not GREEN")
            if not str(row.get("ui_entrypoint") or "").strip() or not isinstance(
                row.get("state"), dict
            ):
                raise EvidenceError(f"entry operation {operation_id} lacks UI entrypoint/state")
            if not str(row.get("semantic_control_id") or "").strip():
                raise EvidenceError(f"entry operation {operation_id} lacks semantic_control_id")
            if measurements not in (None, []):
                raise EvidenceError("behavior/reference runner must not report performance metrics")
            validated.append(row)
            continue
        resource_path = str(row.get("resource_path") or "")
        source_id = row.get("measurement_source_operation_id")
        source_id = str(source_id) if source_id is not None else None
        basis = row.get("equivalence_basis")
        basis_sha256 = str(row.get("equivalence_basis_sha256") or "")
        if (
            not resource_path
            or not isinstance(basis, Mapping)
            or _canonical_sha256(basis) != basis_sha256
        ):
            raise EvidenceError(f"entry operation {operation_id} mapping is not hash-bound")
        if not isinstance(measurements, list):
            raise EvidenceError(f"entry operation {operation_id} lacks measurements")
        not_applicable = resource_path == "phase5_behavior_only/not_performance_applicable"
        if not_applicable:
            if source_id is not None or row.get("executed") is not False or measurements:
                raise EvidenceError(f"entry operation {operation_id} invalid Phase5-only mapping")
            validated.append(row)
            continue
        source = observed.get(source_id or "")
        if (
            source is None
            or source.get("resource_path") != resource_path
            or source.get("equivalence_basis_sha256") != basis_sha256
        ):
            raise EvidenceError(f"entry operation {operation_id} measurement source drifted")
        executed = operation_id == source_id
        if row.get("executed") is not executed or row.get("status") != (
            "GREEN" if executed else "MAPPED"
        ):
            raise EvidenceError(f"entry operation {operation_id} executed/status is untruthful")
        if executed and (
            not str(row.get("ui_entrypoint") or "").strip()
            or not isinstance(row.get("state"), dict)
            or not str(row.get("semantic_control_id") or "").strip()
        ):
            raise EvidenceError(f"entry operation {operation_id} lacks measured UI evidence")
        if performance_child_run is not None:
            if len(measurements) != 1 or not isinstance(measurements[0], dict):
                raise EvidenceError(
                    f"entry operation {operation_id} must emit one child measurement"
                )
            measurement = measurements[0]
            if (
                measurement.get("dataset") != performance_child_run.get("dataset")
                or measurement.get("network") != performance_child_run.get("network")
                or measurement.get("sample_index") != performance_child_run.get("sample_index")
            ):
                raise EvidenceError(f"entry operation {operation_id} child dimension mismatch")
            if measurement.get("executed") is not executed:
                raise EvidenceError(f"entry operation {operation_id} child mapping drifted")
            if executed:
                _validate_measurement(operation_id, measurement, performance)
            validated.append(row)
            continue
        if len(measurements) != len(dimensions):
            raise EvidenceError(f"entry operation {operation_id} lacks four mapped dimensions")
        measured_dimensions: set[tuple[str, str]] = set()
        max_stable = 0.0
        for measurement in measurements:
            if not isinstance(measurement, dict):
                raise EvidenceError(f"entry operation {operation_id} has invalid measurement")
            dimension = (str(measurement.get("dataset")), str(measurement.get("network")))
            if dimension in measured_dimensions:
                raise EvidenceError(
                    f"entry operation {operation_id} repeats a performance dimension"
                )
            measured_dimensions.add(dimension)
            if any(
                measurement.get(key) != row.get(key)
                for key in (
                    "resource_path",
                    "measurement_source_operation_id",
                    "equivalence_basis",
                    "equivalence_basis_sha256",
                    "executed",
                )
            ):
                raise EvidenceError(f"entry operation {operation_id} measurement mapping drifted")
            if executed:
                _validate_measurement(operation_id, measurement, performance)
                max_stable = max(max_stable, float(measurement["stable_max_ms"]))
            else:
                source_measurement = next(
                    (
                        item
                        for item in source.get("measurements", [])
                        if (item.get("dataset"), item.get("network")) == dimension
                    ),
                    None,
                )
                if not isinstance(source_measurement, Mapping) or measurement.get(
                    "source_measurement_sha256"
                ) != _canonical_sha256(source_measurement):
                    raise EvidenceError(
                        f"entry operation {operation_id} source measurement hash drifted"
                    )
        if measured_dimensions != dimensions:
            raise EvidenceError(
                f"entry operation {operation_id} lacks production/2x normal/3Mbps dimensions"
            )
        validated.append(row)
        if executed:
            slowest.append({"operation_id": operation_id, "stable_ms": max_stable})
    top_n = int(performance.get("top_n") or 20) if isinstance(performance, Mapping) else 0
    slowest.sort(key=lambda item: (-float(item["stable_ms"]), str(item["operation_id"])))
    summary = {
        "expected_count": len(expected),
        "observed_count": len(observed),
        "green_count": sum(row.get("status") == "GREEN" for row in observed.values()),
        "red_count": 0,
    }
    if phase == "candidate_behavior":
        summary["coverage_percent"] = 100 if len(observed) == len(expected) else 0
        return validated, summary
    summary.update(
        {
            "measured_source_count": sum(row.get("executed") is True for row in observed.values()),
            "mapped_count": sum(row.get("status") == "MAPPED" for row in observed.values()),
            "not_performance_applicable_count": sum(
                row.get("status") == "NOT_PERFORMANCE_APPLICABLE" for row in observed.values()
            ),
            "missing_ids": sorted(set(expected) - set(observed)),
        }
    )
    return validated, {
        **summary,
        "slowest_top_n": slowest[:top_n],
        "performance_target": (
            "2.2.2_exact_h"
            if kind == "current" and performance_phase
            else "REFERENCE_ONLY_NOT_MEASURED"
        ),
        "oracle_performance_usage": "REFERENCE_ONLY_NOT_MEASURED",
    }


def _validate_measurement(
    operation_id: str,
    measurement: Mapping[str, Any],
    contract: Mapping[str, Any],
) -> None:
    for field in _PERFORMANCE_NUMERIC_FIELDS:
        value = measurement.get(field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise EvidenceError(f"entry operation {operation_id} lacks numeric {field}")
    for field in _PERFORMANCE_FALSE_FIELDS:
        if measurement.get(field) is not False:
            raise EvidenceError(f"entry operation {operation_id} violates {field}=false")
    if measurement.get("atomic_snapshot") is not True:
        raise EvidenceError(f"entry operation {operation_id} lacks atomic_snapshot")
    for field in (
        "generation_id",
        "cancellation_token",
        "revision_before",
        "revision_after",
        "content_hash_before",
        "content_hash_after",
    ):
        if not str(measurement.get(field) or "").strip():
            raise EvidenceError(f"entry operation {operation_id} lacks {field}")
    cloud_path = measurement.get("cloud_path")
    required_cloud_path = (
        "qt_entry",
        "cloud_runtime",
        "api_client",
        "https",
        "business_api",
        "postgres_or_job",
        "sse",
        "verified_cache",
        "atomic_repaint",
    )
    if not isinstance(cloud_path, Mapping) or any(
        cloud_path.get(field) is not True for field in required_cloud_path
    ):
        raise EvidenceError(f"entry operation {operation_id} lacks complete Qt-to-cloud path")
    if measurement.get("local_business_writes") != 0:
        raise EvidenceError(f"entry operation {operation_id} performed local business writes")
    if float(measurement["feedback_ms"]) > float(contract["feedback_or_progress_max_ms"]) and (
        measurement.get("progress_shown") is not True
    ):
        raise EvidenceError(f"entry operation {operation_id} feedback exceeded threshold")
    if float(measurement["event_loop_p95_gap_ms"]) > float(
        contract["event_loop_p95_gap_max_ms"]
    ) or float(measurement["event_loop_max_gap_ms"]) > float(contract["event_loop_max_gap_max_ms"]):
        raise EvidenceError(f"entry operation {operation_id} blocked the Qt event loop")
    for p95_field, max_field in (
        ("stable_p95_ms", "stable_max_ms"),
        ("server_query_job_p95_ms", "server_query_job_max_ms"),
        ("second_client_visible_p95_ms", "second_client_visible_max_ms"),
        ("incremental_projection_p95_ms", "incremental_projection_max_ms"),
    ):
        if float(measurement[p95_field]) > float(measurement[max_field]):
            raise EvidenceError(f"entry operation {operation_id} has {p95_field} above {max_field}")
    if float(measurement["stable_ms"]) > float(measurement["stable_max_ms"]):
        raise EvidenceError(f"entry operation {operation_id} stable sample exceeds measured max")
    if float(measurement["server_query_job_ms"]) > float(measurement["server_query_job_max_ms"]):
        raise EvidenceError(f"entry operation {operation_id} server sample exceeds measured max")
    if float(measurement["second_client_visible_ms"]) > float(
        measurement["second_client_visible_max_ms"]
    ):
        raise EvidenceError(
            f"entry operation {operation_id} propagation sample exceeds measured max"
        )
    load_kind = str(measurement.get("load_kind") or "")
    stable_limits = {
        "hot": (contract["hot_stable_p95_max_ms"], None),
        "cold": (contract["cold_stable_p95_max_ms"], contract["cold_stable_max_ms"]),
        "mutation": (
            contract["mutation_stable_p95_max_ms"],
            contract["mutation_stable_max_ms"],
        ),
        "long_task": (
            contract["cold_stable_p95_max_ms"],
            contract["cold_stable_max_ms"],
        ),
    }.get(load_kind)
    if stable_limits is None:
        raise EvidenceError(f"entry operation {operation_id} has unknown load_kind")
    stable_p95_limit, stable_max_limit = stable_limits
    if float(measurement["stable_p95_ms"]) > float(stable_p95_limit):
        raise EvidenceError(f"entry operation {operation_id} stable P95 exceeded threshold")
    if stable_max_limit is not None and float(measurement["stable_max_ms"]) > float(
        stable_max_limit
    ):
        raise EvidenceError(f"entry operation {operation_id} stable max exceeded threshold")
    if load_kind == "mutation":
        if float(measurement["server_query_job_p95_ms"]) > float(
            contract["mutation_server_p95_max_ms"]
        ) or float(measurement["server_query_job_max_ms"]) > float(
            contract["mutation_server_max_ms"]
        ):
            raise EvidenceError(f"entry operation {operation_id} mutation server latency exceeded")
        if float(measurement["incremental_projection_p95_ms"]) > float(
            contract["incremental_projection_p95_max_ms"]
        ) or float(measurement["incremental_projection_max_ms"]) > float(
            contract["incremental_projection_max_ms"]
        ):
            raise EvidenceError(f"entry operation {operation_id} incremental projection exceeded")
        if float(measurement["second_client_visible_p95_ms"]) > float(
            contract["second_client_visible_p95_max_ms"]
        ) or float(measurement["second_client_visible_max_ms"]) > float(
            contract["second_client_visible_max_ms"]
        ):
            raise EvidenceError(f"entry operation {operation_id} propagation exceeded")
    if load_kind == "long_task" and float(measurement["progress_interval_ms"]) > float(
        contract["long_task_progress_interval_max_ms"]
    ):
        raise EvidenceError(f"entry operation {operation_id} progress interval exceeded")


def _old_runtime_asset(path: Path, identity_path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    identity = _json_object(identity_path, label="oracle identity")
    assets = identity.get("assets")
    if not isinstance(assets, list) or len(assets) != 1 or not isinstance(assets[0], dict):
        raise EvidenceError("oracle identity must contain exactly one auxiliary runtime asset")
    expected = assets[0]
    package = _descriptor(path)
    if (
        package["size"] != expected.get("size")
        or package["sha256"].upper() != str(expected.get("sha256") or "").upper()
    ):
        raise EvidenceError("old runtime package does not match the confirmed oracle asset")
    if expected.get("source_commit_binding") != "UNBOUND" or expected.get("usage") != (
        "AUXILIARY_ISOLATED_UI_ONLY"
    ):
        raise EvidenceError("old runtime package provenance must remain explicitly UNBOUND")
    embedded = expected.get("embedded_executable")
    if not isinstance(embedded, dict):
        raise EvidenceError("oracle identity lacks embedded executable identity")
    inner_path = str(embedded.get("path") or "")
    try:
        with zipfile.ZipFile(path) as archive:
            executable = archive.read(inner_path)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise EvidenceError("old runtime embedded executable is unreadable") from exc
    actual_executable = {
        "path": inner_path,
        "size": len(executable),
        "sha256": hashlib.sha256(executable).hexdigest(),
    }
    if (
        actual_executable["size"] != embedded.get("size")
        or actual_executable["sha256"].upper() != str(embedded.get("sha256") or "").upper()
    ):
        raise EvidenceError("old runtime embedded executable identity mismatch")
    oracle_source = {
        "commit": _hex(identity.get("commit"), 40, label="oracle commit"),
        "tree": _hex(identity.get("tree"), 40, label="oracle tree"),
    }
    return (
        {
            "source_commit_binding": "UNBOUND",
            "usage": "AUXILIARY_ISOLATED_UI_ONLY",
            "package": package,
            "executable": actual_executable,
        },
        oracle_source,
    )


def _authenticode(path: Path) -> dict[str, str]:
    quoted = str(path.resolve()).replace("'", "''")
    command = (
        "$s=Get-AuthenticodeSignature -LiteralPath '"
        + quoted
        + "'; [ordered]@{status=[string]$s.Status; thumbprint=[string]$s.SignerCertificate.Thumbprint}"
        " | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if completed.returncode != 0:
        return {"status": "", "thumbprint": ""}
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {"status": "", "thumbprint": ""}
    return {
        "status": str(payload.get("status") or ""),
        "thumbprint": str(payload.get("thumbprint") or "").upper(),
    }


def _current_runtime_asset(
    path: Path, *, commit: str, tree: str, signer_thumbprint: str
) -> tuple[dict[str, Any], dict[str, str]]:
    source = {
        "commit": _hex(commit, 40, label="source commit"),
        "tree": _hex(tree, 40, label="source tree"),
    }
    signer = _hex(signer_thumbprint, 40, label="signer thumbprint").upper()
    signature = _authenticode(path)
    if signature != {"status": "Valid", "thumbprint": signer}:
        raise EvidenceError("current runtime asset Authenticode identity mismatch")
    return (
        {
            "source_commit_binding": "BOUND",
            "usage": "FINAL_SIGNED_UI",
            **source,
            "executable": _descriptor(path),
            "signature": signature,
        },
        source,
    )


def _current_source_asset(
    path: Path,
    *,
    commit: str,
    tree: str,
    usage: str = "SOURCE_CANDIDATE_REAL_UI",
) -> tuple[dict[str, Any], dict[str, str]]:
    source = {
        "commit": _hex(commit, 40, label="source commit"),
        "tree": _hex(tree, 40, label="source tree"),
    }
    return (
        {
            "source_commit_binding": "BOUND",
            "usage": usage,
            **source,
            "executable": _descriptor(path),
        },
        source,
    )


def collect(args: argparse.Namespace) -> dict[str, Any]:
    release_version = getattr(args, "release_version", RELEASE_VERSION)
    if release_version not in SUPPORTED_RELEASE_VERSIONS:
        raise EvidenceError("candidate release version is unsupported")
    if release_version != RELEASE_VERSION and (
        args.kind != "current" or args.phase != "candidate_behavior"
    ):
        raise EvidenceError("explicit current release is valid only for candidate collection")
    contract = _json_object(args.contract, label="product behavior contract")
    if contract.get("schema") != CONTRACT_SCHEMA:
        raise EvidenceError(f"contract schema must equal {CONTRACT_SCHEMA}")
    phase = "behavior" if args.kind == "old" else args.phase
    if args.kind == "old":
        if args.oracle_identity is None:
            raise EvidenceError("old collection requires --oracle-identity")
        runtime_asset, source = _old_runtime_asset(args.runtime_asset, args.oracle_identity)
        source_key = "oracle_source"
    elif phase in {"candidate_behavior", "product_operation_performance"}:
        runtime_asset, source = _current_source_asset(
            args.runtime_asset,
            commit=args.source_commit,
            tree=args.source_tree,
            usage=(
                "SOURCE_CANDIDATE_REAL_UI"
                if phase == "candidate_behavior"
                else "SOURCE_OPERATION_PERFORMANCE"
            ),
        )
        source_key = "binding"
    else:
        runtime_asset, source = _current_runtime_asset(
            args.runtime_asset,
            commit=args.source_commit,
            tree=args.source_tree,
            signer_thumbprint=args.signer_thumbprint,
        )
        source_key = "binding"
    formal_phase = phase in {
        "candidate_behavior",
        "product_operation_performance",
    }
    fixture = _fixture_descriptor(
        args.fixture,
        expected_source=source if args.kind == "current" and formal_phase else None,
    )
    if formal_phase:
        if args.business_scenario is None or args.business_gate is None:
            raise EvidenceError(
                "candidate/performance collection requires formal BUSINESS scenario and Gate"
            )
        release_binding, business_evidence = bind_formal_business_evidence(
            args.business_scenario,
            args.business_gate,
            expected_source=source,
            expected_release_version=release_version,
        )
    else:
        release_binding = {}
        business_evidence = {}
    entry_inventory = _json_object(args.entry_inventory, label="entry inventory")
    if (
        entry_inventory.get("schema") != ENTRY_INVENTORY_SCHEMA
        or entry_inventory.get("ready") is not True
    ):
        raise EvidenceError("entry inventory is not ready")
    inventory_binding = (
        entry_inventory.get("binding")
        if isinstance(entry_inventory.get("binding"), Mapping)
        else {}
    )
    if inventory_binding != source:
        raise EvidenceError("entry inventory source binding mismatch")
    runtime_manifest_descriptor: Mapping[str, Any] | None = None
    if args.runtime_required_manifest is not None:
        try:
            runtime_manifest = load_manifest(args.runtime_required_manifest)
            required_operation_ids, required_scenario_ids = required_ids(
                runtime_manifest,
                kind=args.kind,
                binding=source,
                entry_inventory_path=args.entry_inventory,
            )
        except RuntimeManifestError as exc:
            raise EvidenceError(str(exc)) from exc
        runtime_manifest_descriptor = runtime_file_descriptor(args.runtime_required_manifest)
    else:
        required_operation_ids = None
        required_scenario_ids = None

    checkout_binding = _checkout_binding(ROOT)
    if checkout_binding != source:
        raise EvidenceError("PRODUCT source binding does not match the actual checkout")
    if formal_phase:
        _require_clean_checkout(ROOT)
    driver_path = _real_ui_driver_path()
    driver_descriptor = _descriptor(driver_path)
    expected_driver = {
        "kind": "tracked_costflow_source_runtime",
        "path": driver_descriptor["path"],
        "sha256": driver_descriptor["sha256"],
    }

    performance_plan = (
        load_performance_run_plan(args.performance_run_plan, expected_binding=release_binding)
        if phase == "product_operation_performance" and args.performance_run_plan is not None
        else None
    )
    if phase == "product_operation_performance" and performance_plan is None:
        raise EvidenceError("performance collection requires --performance-run-plan")
    if phase != "product_operation_performance" and args.performance_run_plan is not None:
        raise EvidenceError("performance run plan is valid only for performance collection")
    python_runtime: dict[str, Any] | None = None
    semantic_runtime_template: dict[str, Any] | None = None
    semantic_runtime_session_pairs: tuple[tuple[str, str], ...] = ()
    semantic_runtime_contract_env = ""
    candidate_runtime_tokens: dict[str, str] = {}
    candidate_business_dsn = ""
    candidate_admin_dsn = ""
    candidate_template_database = ""
    candidate_proof_dsn = ""
    candidate_working_database = ""
    candidate_release_proof: dict[str, Any] | None = None
    if phase == "candidate_behavior":
        for name in (
            "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN",
            "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B",
            "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN",
        ):
            value = str(os.environ.get(name) or "")
            if not value:
                raise EvidenceError("candidate runtime token environment is incomplete")
            candidate_runtime_tokens[name] = value
    if performance_plan is not None or phase == "candidate_behavior":
        executable = Path(PORTABLE_PYTHON_IDENTITY["path"]).resolve()
        if not executable.is_file():
            raise EvidenceError("portable Python runtime is missing")
        executable_descriptor = _descriptor(executable)
        if executable_descriptor["sha256"] != PORTABLE_PYTHON_IDENTITY["sha256"]:
            raise EvidenceError("portable Python SHA-256 mismatch")
        version_check = subprocess.run(
            [
                str(executable),
                "-c",
                "import platform; print(platform.python_version())",
            ],
            check=False,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
        if (
            version_check.returncode != 0
            or version_check.stdout.strip() != PORTABLE_PYTHON_IDENTITY["version"]
        ):
            raise EvidenceError("portable Python version mismatch")
        python_runtime = {
            **PORTABLE_PYTHON_IDENTITY,
            "path": str(executable),
            "business_worker_count": BUSINESS_WORKER_COUNT,
        }
    if formal_phase:
        business_scenario_payload, _scenario_descriptor = _formal_json_descriptor(
            args.business_scenario,
            label="formal BUSINESS scenario",
        )
        producer_inputs = business_scenario_payload.get("producer_inputs")
        runtime_declared = (
            producer_inputs.get("cloud_runtime_contract")
            if isinstance(producer_inputs, Mapping)
            else None
        )
        if not isinstance(runtime_declared, Mapping):
            raise EvidenceError("formal BUSINESS cloud runtime contract is missing")
        runtime_contract_path = Path(str(runtime_declared.get("path") or "")).resolve()
        runtime_actual = _formal_file_descriptor(
            runtime_contract_path,
            label="formal BUSINESS cloud runtime contract",
        )
        try:
            runtime_declared_bytes = int(runtime_declared.get("bytes"))
        except (TypeError, ValueError):
            raise EvidenceError(
                "formal BUSINESS cloud runtime contract bytes are invalid"
            ) from None
        if (
            runtime_contract_path != Path(runtime_actual["path"])
            or runtime_declared_bytes != runtime_actual["bytes"]
            or str(runtime_declared.get("sha256") or "").strip().lower() != runtime_actual["sha256"]
        ):
            raise EvidenceError("formal BUSINESS cloud runtime contract descriptor mismatched")
        from scripts.phase9_semantic_parity_cloud_adapter import (
            SEMANTIC_LOOPBACK_RUNTIME_ENV,
            _semantic_runtime_contract,
        )

        semantic_runtime_template = _semantic_runtime_contract(
            runtime_contract_path, expected_release_version=release_version, expected_source=source,
        )
        if set(semantic_runtime_template["identities"]) != {
            "account_a",
            "account_b",
            "denied",
        }:
            raise EvidenceError("formal PRODUCT requires A/B/denied runtime identities")
        semantic_runtime_session_pairs = tuple(
            sorted(
                (
                    str(identity.get("session_id") or ""),
                    str(identity.get("user_id") or ""),
                )
                for identity in semantic_runtime_template["identities"].values()
            )
        )
        if any(not all(pair) for pair in semantic_runtime_session_pairs):
            raise EvidenceError("formal PRODUCT runtime session identities are incomplete")
        runtime_release_identity = semantic_runtime_template.get("release_identity")
        if not isinstance(runtime_release_identity, Mapping) or any(
            str(runtime_release_identity.get(field) or "").strip() != release_binding[field]
            for field in _FORMAL_RELEASE_FIELDS
        ):
            raise EvidenceError("formal BUSINESS runtime release identity mismatched")
        semantic_runtime_contract_env = SEMANTIC_LOOPBACK_RUNTIME_ENV
    if phase == "candidate_behavior":
        assert semantic_runtime_template is not None
        if semantic_runtime_template["dsn_env"] != "COSTFLOW_SEMANTIC_CLOUD_DSN":
            raise EvidenceError("candidate BUSINESS runtime DSN binding is invalid")
        candidate_business_dsn = str(os.environ.get("COSTFLOW_SEMANTIC_CLOUD_DSN") or "")
        parsed_candidate_dsn = urlsplit(candidate_business_dsn)
        try:
            candidate_port = parsed_candidate_dsn.port
        except ValueError:
            candidate_port = None
        if (
            parsed_candidate_dsn.scheme not in {"postgres", "postgresql"}
            or str(parsed_candidate_dsn.hostname or "").lower() not in {"127.0.0.1", "localhost"}
            or candidate_port is None
            or str(parsed_candidate_dsn.username or "") != "costflow_business"
            or not parsed_candidate_dsn.path.lstrip("/").startswith("costflow_semantic_")
        ):
            raise EvidenceError("candidate BUSINESS runtime DSN is not least-privilege loopback")
        candidate_template_database = parsed_candidate_dsn.path.lstrip("/")
        candidate_admin_dsn = str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_DSN") or "")
        parsed_candidate_admin = urlsplit(candidate_admin_dsn)
        try:
            candidate_admin_port = parsed_candidate_admin.port
        except ValueError:
            candidate_admin_port = None
        if (
            parsed_candidate_admin.scheme not in {"postgres", "postgresql"}
            or str(parsed_candidate_admin.hostname or "").lower() not in {"127.0.0.1", "localhost"}
            or candidate_admin_port != candidate_port
            or not str(parsed_candidate_admin.username or "")
            or str(parsed_candidate_admin.username or "") == "costflow_business"
            or parsed_candidate_admin.path.lstrip("/") == candidate_template_database
        ):
            raise EvidenceError("candidate clone admin DSN is not isolated loopback PostgreSQL")
        candidate_proof_dsn = parsed_candidate_admin._replace(
            path=f"/{candidate_template_database}", query="", fragment=""
        ).geturl()
        candidate_working_database = (
            f"costflow_semantic_p8_{source['commit'][:8]}_candidate_"
            + hashlib.sha256(str(args.output.resolve()).encode()).hexdigest()[:8]
        )
        candidate_release_proof = _inspect_clone_content(
            candidate_proof_dsn,
            expected_database=candidate_template_database,
            runtime_dsn=candidate_business_dsn,
            required_session_pairs=semantic_runtime_session_pairs,
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    commands: list[list[str]] = []
    validated_children: list[dict[str, Any]] = []
    child_failures: list[dict[str, Any]] = []
    performance_runtime_lifecycles: list[dict[str, Any]] = []
    candidate_runtime_lifecycle: dict[str, Any] = {}
    progress_logs: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="costflow-product-behavior-") as temp_dir:
        child_runs: Sequence[Mapping[str, Any] | None] = (
            performance_plan if performance_plan is not None else (None,)
        )
        for child_index, performance_run in enumerate(child_runs, start=1):
            raw_path = Path(temp_dir) / f"observations-{child_index:02d}.json"
            progress_log_path = args.output.with_name(
                f"{args.output.stem}-real-ui-{child_index:02d}.log"
            )
            if progress_log_path.exists():
                raise EvidenceError("PRODUCT progress log output already exists")
            command = (
                _fixed_real_ui_command(args, raw_path)
                if performance_run is None
                else _fixed_real_ui_command(
                    args,
                    raw_path,
                    performance_run=performance_run,
                )
            )
            commands.append(command)
            env = {
                name: value
                for name, value in os.environ.items()
                if not any(marker in name.upper() for marker in _SENSITIVE_CHILD_ENV_MARKERS)
            }
            env.update(
                {
                    "COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE": str(args.fixture.resolve()),
                    "COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256": str(fixture["sha256"]),
                    "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE": phase,
                    "COSTFLOW_PRODUCT_BEHAVIOR_RELEASE_VERSION": release_version,
                    "COSTFLOW_PRODUCT_BEHAVIOR_SOURCE_COMMIT": source["commit"],
                    "COSTFLOW_PRODUCT_BEHAVIOR_SOURCE_TREE": source["tree"],
                    "COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT": str(raw_path),
                    **candidate_runtime_tokens,
                    **(
                        {"COSTFLOW_SEMANTIC_CLOUD_DSN": candidate_business_dsn}
                        if phase == "candidate_behavior"
                        else {}
                    ),
                    **(
                        {
                            "COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_REQUIRED_MANIFEST": str(
                                args.runtime_required_manifest.resolve()
                            )
                        }
                        if args.runtime_required_manifest is not None
                        else {}
                    ),
                    **(
                        {
                            "COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_DATASET": str(
                                performance_run["dataset"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_NETWORK": str(
                                performance_run["network"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_SAMPLE_INDEX": str(
                                performance_run["sample_index"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_PERFORMANCE_INCLUDE_SCENARIOS": (
                                "true"
                                if performance_run.get("include_scenarios") is True
                                else "false"
                            ),
                        }
                        if performance_run is not None
                        else {}
                    ),
                }
            )
            runtime_receipt: dict[str, Any] = {}
            business_process: subprocess.Popen[bytes] | None = None
            driver_process: subprocess.Popen[str] | None = None
            proof_dsn = ""
            candidate_clone_created = False
            try:
                runtime_run = performance_run
                if phase == "candidate_behavior":
                    assert candidate_release_proof is not None
                    _create_fresh_performance_databases(
                        candidate_admin_dsn,
                        templates={"candidate": candidate_template_database},
                        working_databases=(candidate_working_database,),
                        dataset_sequence=("candidate",),
                    )
                    candidate_clone_created = True
                    parsed_candidate_admin = urlsplit(candidate_admin_dsn)
                    proof_dsn = parsed_candidate_admin._replace(
                        path=f"/{candidate_working_database}", query="", fragment=""
                    ).geturl()
                    parsed_candidate_business = urlsplit(candidate_business_dsn)
                    business_dsn = parsed_candidate_business._replace(
                        path=f"/{candidate_working_database}", query="", fragment=""
                    ).geturl()
                    clone_proof = _inspect_clone_content(
                        proof_dsn,
                        expected_database=candidate_working_database,
                        runtime_dsn=business_dsn,
                        required_session_pairs=semantic_runtime_session_pairs,
                    )
                    if clone_proof != candidate_release_proof:
                        raise EvidenceError("candidate clone content proof mismatch")
                    runtime_run = {
                        "run_index": 1,
                        "working_database": candidate_working_database,
                        "origin_url": (
                            f"http://{BUSINESS_ENDPOINT['host']}:{BUSINESS_ENDPOINT['port']}"
                        ),
                        "fresh_clone": {"content_proof": clone_proof},
                    }
                if runtime_run is not None:
                    assert semantic_runtime_template is not None
                    if performance_run is not None:
                        proof_dsn_env = str(performance_run["runtime_dsn_env"])
                        business_dsn_env = str(performance_run["business_runtime_dsn_env"])
                        proof_dsn = str(os.environ.get(proof_dsn_env) or "")
                        business_dsn = str(os.environ.get(business_dsn_env) or "")
                    working_database = str(runtime_run["working_database"])
                    dsn_ports: list[int] = []
                    dsn_users: list[str] = []
                    for label, dsn in (
                        ("proof", proof_dsn),
                        ("Business", business_dsn),
                    ):
                        parsed = urlsplit(dsn)
                        try:
                            parsed_port = parsed.port
                        except ValueError:
                            parsed_port = None
                        if (
                            parsed.scheme not in {"postgres", "postgresql"}
                            or str(parsed.hostname or "").lower() not in {"127.0.0.1", "localhost"}
                            or parsed_port is None
                            or parsed.path.lstrip("/") != working_database
                        ):
                            raise EvidenceError(
                                f"{label} DSN does not bind the planned working database"
                            )
                        dsn_ports.append(parsed_port)
                        dsn_users.append(str(parsed.username or ""))
                    if dsn_ports[0] != dsn_ports[1]:
                        raise EvidenceError(
                            "proof and Business DSNs must use the same loopback port"
                        )
                    if dsn_users[1] != "costflow_business" or dsn_users[0] == dsn_users[1]:
                        raise EvidenceError(
                            "performance runtime Business role is not least-privilege isolated"
                        )
                    expected_proof = _validated_content_proof(
                        runtime_run["fresh_clone"]["content_proof"]
                    )
                    before_proof = _inspect_clone_content(
                        proof_dsn,
                        expected_database=working_database,
                        runtime_dsn=business_dsn,
                        required_session_pairs=semantic_runtime_session_pairs,
                    )
                    import psycopg

                    with psycopg.connect(proof_dsn) as fingerprint_connection:
                        with fingerprint_connection.cursor() as fingerprint_cursor:
                            fingerprint_cursor.execute("select current_database(),version()")
                            fingerprint_database, fingerprint_version = (
                                fingerprint_cursor.fetchone()
                            )
                    if str(fingerprint_database) != working_database:
                        raise EvidenceError(
                            "performance runtime database fingerprint identity mismatch"
                        )
                    runtime_fingerprint = hashlib.sha256(
                        f"{fingerprint_database}|{fingerprint_version}".encode()
                    ).hexdigest()
                    runtime_contract_path = args.output.with_name(
                        f"{args.output.stem}-semantic-runtime-{child_index:02d}.json"
                    )
                    if runtime_contract_path.exists():
                        raise EvidenceError("performance semantic runtime contract already exists")
                    runtime_contract = {
                        **semantic_runtime_template,
                        "api_url": (
                            f"http://{BUSINESS_ENDPOINT['host']}:{BUSINESS_ENDPOINT['port']}"
                        ),
                        "dsn_env": "COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_DSN",
                        "database_fingerprint": runtime_fingerprint,
                        "release_identity": {
                            **dict(semantic_runtime_template["release_identity"]),
                            "database_fingerprint": runtime_fingerprint,
                        },
                    }
                    with runtime_contract_path.open("x", encoding="utf-8", newline="\n") as handle:
                        json.dump(
                            runtime_contract,
                            handle,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                        handle.write("\n")
                    from scripts.phase9_semantic_parity_cloud_adapter import (
                        _semantic_runtime_contract,
                    )

                    _semantic_runtime_contract(
                        runtime_contract_path, expected_release_version=release_version,
                        expected_source=source,
                    )
                    runtime_contract_descriptor = _formal_file_descriptor(
                        runtime_contract_path,
                        label="performance semantic runtime contract",
                    )
                    runtime_tokens = (
                        {
                            "account_a": candidate_runtime_tokens[
                                "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"
                            ],
                            "account_b": candidate_runtime_tokens[
                                "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B"
                            ],
                            "denied": candidate_runtime_tokens[
                                "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN"
                            ],
                        }
                        if phase == "candidate_behavior"
                        else {
                            name: secrets.token_urlsafe(48)
                            for name in semantic_runtime_template["identities"]
                        }
                    )
                    identities = semantic_runtime_template["identities"]
                    origin_url = str(runtime_run["origin_url"])
                    env.update(
                        {
                            "COSTFLOW_SEMANTIC_CLOUD_DSN": business_dsn,
                            "COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL": origin_url,
                            "COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_URL": origin_url,
                            "COSTFLOW_PRODUCT_BEHAVIOR_ORG_ID": str(
                                semantic_runtime_template["org_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID": str(
                                semantic_runtime_template["project_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN": runtime_tokens["account_a"],
                            "COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID": str(
                                identities["account_a"]["session_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID": str(
                                identities["account_a"]["user_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B": runtime_tokens["account_b"],
                            "COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID_B": str(
                                identities["account_b"]["session_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID_B": str(
                                identities["account_b"]["user_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN": runtime_tokens["denied"],
                            "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_SESSION_ID": str(
                                identities["denied"]["session_id"]
                            ),
                            "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_ACCOUNT_ID": str(
                                identities["denied"]["user_id"]
                            ),
                        }
                    )
                    runtime_receipt.update(
                        {
                            "run_index": runtime_run["run_index"],
                            "working_database": working_database,
                            "expected_content_proof": expected_proof,
                            "content_proof_before": before_proof,
                            "content_proof_after": None,
                            "release_database_fingerprint": release_binding["database_fingerprint"],
                            "python_runtime": python_runtime,
                            "business_endpoint": BUSINESS_ENDPOINT,
                            "semantic_runtime_contract": runtime_contract_descriptor,
                            "auth_mode": "exact_token_loopback",
                            "authority_url": origin_url,
                            "cleanup_steps": [],
                            "lifecycle_entered": False,
                            "lifecycle_exited": False,
                            **(
                                {
                                    "template_database": candidate_template_database,
                                    "release_content_proof_before": candidate_release_proof,
                                    "release_content_proof_after": None,
                                }
                                if phase == "candidate_behavior"
                                else {}
                            ),
                        }
                    )
                    if before_proof != expected_proof:
                        raise EvidenceError("working database content proof mismatch")
                    try:
                        with socket.create_connection(
                            (BUSINESS_ENDPOINT["host"], BUSINESS_ENDPOINT["port"]),
                            timeout=0.25,
                        ):
                            raise EvidenceError("Business endpoint is already in use")
                    except OSError:
                        pass
                    business_env = {
                        name: value
                        for name, value in os.environ.items()
                        if not any(
                            marker in name.upper() for marker in _SENSITIVE_CHILD_ENV_MARKERS
                        )
                    }
                    business_env.update(
                        {
                            "BUSINESS_API_ENVIRONMENT": "semantic_terminal",
                            "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE": phase,
                            "COSTFLOW_PRODUCT_BEHAVIOR_RELEASE_VERSION": release_version,
                            "COSTFLOW_PRODUCT_BEHAVIOR_SOURCE_COMMIT": source["commit"],
                            "COSTFLOW_PRODUCT_BEHAVIOR_SOURCE_TREE": source["tree"],
                            "COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_DSN": business_dsn,
                            semantic_runtime_contract_env: str(runtime_contract_path),
                            "COSTFLOW_SEMANTIC_LOOPBACK_WORKERS": str(BUSINESS_WORKER_COUNT),
                            **{
                                str(identities[name]["token_env"]): token
                                for name, token in runtime_tokens.items()
                            },
                        }
                    )
                    assert python_runtime is not None
                    business_process = subprocess.Popen(
                        [
                            str(python_runtime["path"]),
                            "-m",
                            "scripts.phase9_semantic_parity_cloud_adapter",
                            "--serve-loopback",
                        ],
                        cwd=ROOT,
                        env=business_env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                try:
                    if business_process is not None:
                        deadline = time.monotonic() + 60
                        while True:
                            if business_process.poll() is not None:
                                raise EvidenceError("Business runtime exited before readiness")
                            try:
                                with socket.create_connection(
                                    (
                                        BUSINESS_ENDPOINT["host"],
                                        BUSINESS_ENDPOINT["port"],
                                    ),
                                    timeout=0.25,
                                ):
                                    break
                            except OSError:
                                if time.monotonic() >= deadline:
                                    raise EvidenceError(
                                        "Business runtime readiness timed out"
                                    ) from None
                                time.sleep(0.1)
                        runtime_receipt["lifecycle_entered"] = True
                    with progress_log_path.open("x", encoding="utf-8") as progress_log:
                        driver_process = subprocess.Popen(
                            command,
                            cwd=ROOT,
                            env=env,
                            stdout=progress_log,
                            stderr=subprocess.STDOUT,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                        )
                        started_at = time.monotonic()
                        last_progress_at = started_at
                        last_parent_report_at = started_at
                        last_size = -1
                        progress_state = _progress_log_state(progress_log_path)
                        active_scenario_id = ""
                        active_scenario_started_at: float | None = None
                        business_wait_timeout = float(
                            env.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                        )
                        # The child owns the business wait and its bounded Qt/HTTP
                        # cleanup.  This parent watchdog is only a no-progress
                        # guard; it must not expire while one 30-second business
                        # wait is still unwinding its task-owned workers.
                        operation_stage_timeout = max(60.0, business_wait_timeout * 4.0 + 10.0)
                        try:
                            while driver_process.poll() is None:
                                size = progress_log_path.stat().st_size
                                if size != last_size:
                                    last_size = size
                                    last_progress_at = time.monotonic()
                                    progress_state = _progress_log_state(progress_log_path)
                                now = time.monotonic()
                                scenario_active = progress_state.get(
                                    "current_stage"
                                ) == "scenario" and progress_state.get(
                                    "last_started"
                                ) != progress_state.get("last_completed")
                                scenario_id = (
                                    str(progress_state.get("last_started") or "")
                                    if scenario_active
                                    else ""
                                )
                                if scenario_id and scenario_id != active_scenario_id:
                                    active_scenario_id = scenario_id
                                    active_scenario_started_at = now
                                elif not scenario_id:
                                    active_scenario_id = ""
                                    active_scenario_started_at = None
                                stage_timeout = (
                                    SCENARIO_STAGE_TIMEOUT_SECONDS
                                    if scenario_active
                                    else operation_stage_timeout
                                )
                                if now - started_at >= args.timeout_seconds:
                                    raise subprocess.TimeoutExpired(command, args.timeout_seconds)
                                if (
                                    active_scenario_started_at is not None
                                    and now - active_scenario_started_at
                                    >= SCENARIO_STAGE_TIMEOUT_SECONDS
                                ):
                                    raise subprocess.TimeoutExpired(
                                        command, SCENARIO_STAGE_TIMEOUT_SECONDS
                                    )
                                if (
                                    active_scenario_started_at is None
                                    and now - last_progress_at >= operation_stage_timeout
                                ):
                                    raise subprocess.TimeoutExpired(command, stage_timeout)
                                if now - last_parent_report_at >= PARENT_PROGRESS_INTERVAL_SECONDS:
                                    print(
                                        "PRODUCT_RUNNER_PROGRESS "
                                        + json.dumps(
                                            {
                                                "elapsed_seconds": round(now - started_at, 3),
                                                "last_started": progress_state.get(
                                                    "last_started", ""
                                                ),
                                                "last_completed": progress_state.get(
                                                    "last_completed", ""
                                                ),
                                                "current_stage": progress_state.get(
                                                    "current_stage", ""
                                                ),
                                                "stage_timeout_seconds": stage_timeout,
                                            },
                                            sort_keys=True,
                                            separators=(",", ":"),
                                        ),
                                        flush=True,
                                    )
                                    last_parent_report_at = now
                                time.sleep(0.1)
                            returncode = int(driver_process.returncode or 0)
                        except subprocess.TimeoutExpired:
                            if os.name == "nt":
                                subprocess.run(
                                    ["taskkill", "/PID", str(driver_process.pid), "/T", "/F"],
                                    check=False,
                                    capture_output=True,
                                    timeout=30,
                                )
                            else:
                                driver_process.kill()
                            driver_process.wait(timeout=30)
                            raise
                    progress_state = _progress_log_state(progress_log_path)
                    progress_logs.append(progress_state)
                    completed = subprocess.CompletedProcess(
                        command,
                        returncode,
                        stdout=progress_log_path.read_bytes(),
                        stderr=b"",
                    )
                finally:
                    primary_error = sys.exception()
                    cleanup_failures: list[str] = []
                    cleanup_steps = runtime_receipt.setdefault("cleanup_steps", [])
                    if driver_process is not None:
                        try:
                            driver_code = "driver_tree_already_exited"
                            if driver_process.poll() is None:
                                try:
                                    if os.name == "nt":
                                        taskkill = subprocess.run(
                                            [
                                                "taskkill",
                                                "/PID",
                                                str(driver_process.pid),
                                                "/T",
                                                "/F",
                                            ],
                                            check=False,
                                            capture_output=True,
                                            timeout=30,
                                        )
                                        if (
                                            taskkill.returncode != 0
                                            and driver_process.poll() is None
                                        ):
                                            raise EvidenceError(
                                                "driver taskkill returned nonzero"
                                            )
                                    else:
                                        driver_process.kill()
                                    driver_process.wait(timeout=30)
                                    driver_code = "driver_tree_stopped"
                                except Exception:
                                    if driver_process.poll() is not None:
                                        driver_code = "driver_tree_stopped"
                                    else:
                                        driver_process.kill()
                                        driver_process.wait(timeout=30)
                                        driver_code = "driver_tree_fallback_stopped"
                            if driver_process.poll() is None:
                                raise EvidenceError("driver process remained live after cleanup")
                            cleanup_steps.append(
                                {"step": "driver_tree", "status": "GREEN", "code": driver_code}
                            )
                        except Exception:
                            cleanup_failures.append("driver_tree_failed")
                            cleanup_steps.append(
                                {
                                    "step": "driver_tree",
                                    "status": "RED",
                                    "code": "driver_tree_failed",
                                }
                            )
                    if business_process is not None:
                        try:
                            cleanup_code = "task_tree_already_exited"
                            if business_process.poll() is None:
                                if os.name != "nt":
                                    raise EvidenceError("taskkill requires Windows")
                                taskkill = subprocess.run(
                                    [
                                        "taskkill",
                                        "/PID",
                                        str(business_process.pid),
                                        "/T",
                                        "/F",
                                    ],
                                    check=False,
                                    capture_output=True,
                                    timeout=30,
                                )
                                if taskkill.returncode != 0 and business_process.poll() is None:
                                    raise EvidenceError("taskkill returned nonzero")
                                cleanup_code = "taskkill_tree_ok"
                            cleanup_steps.append(
                                {
                                    "step": "taskkill_tree",
                                    "status": "GREEN",
                                    "code": cleanup_code,
                                }
                            )
                        except Exception:
                            cleanup_failures.append("taskkill_tree_failed")
                            cleanup_steps.append(
                                {
                                    "step": "taskkill_tree",
                                    "status": "RED",
                                    "code": "taskkill_tree_failed",
                                }
                            )
                        try:
                            business_process.wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            try:
                                business_process.kill()
                                business_process.wait(timeout=10)
                            except Exception:
                                cleanup_failures.append("parent_wait_failed")
                        except Exception:
                            cleanup_failures.append("parent_wait_failed")
                        cleanup_steps.append(
                            {
                                "step": "parent_wait",
                                "status": (
                                    "RED" if "parent_wait_failed" in cleanup_failures else "GREEN"
                                ),
                                "code": (
                                    "parent_wait_failed"
                                    if "parent_wait_failed" in cleanup_failures
                                    else "parent_wait_ok"
                                ),
                            }
                        )
                        try:
                            with socket.create_connection(
                                (BUSINESS_ENDPOINT["host"], BUSINESS_ENDPOINT["port"]),
                                timeout=0.25,
                            ):
                                raise EvidenceError("Business endpoint remained live after cleanup")
                        except OSError:
                            cleanup_steps.append(
                                {
                                    "step": "listener_absence",
                                    "status": "GREEN",
                                    "code": "listener_zero",
                                }
                            )
                        except Exception:
                            cleanup_failures.append("listener_absence_failed")
                            cleanup_steps.append(
                                {
                                    "step": "listener_absence",
                                    "status": "RED",
                                    "code": "listener_absence_failed",
                                }
                            )
                    if phase == "candidate_behavior" and candidate_clone_created:
                        try:
                            _drop_task_databases(
                                candidate_admin_dsn,
                                (candidate_working_database,),
                            )
                            candidate_clone_created = False
                            cleanup_steps.append(
                                {
                                    "step": "candidate_clone_drop",
                                    "status": "GREEN",
                                    "code": "candidate_clone_remaining_zero",
                                }
                            )
                            release_after = _inspect_clone_content(
                                candidate_proof_dsn,
                                expected_database=candidate_template_database,
                                runtime_dsn=candidate_business_dsn,
                                required_session_pairs=semantic_runtime_session_pairs,
                            )
                            runtime_receipt["release_content_proof_after"] = release_after
                            if release_after != candidate_release_proof:
                                raise EvidenceError(
                                    "candidate release database content changed during run"
                                )
                            cleanup_steps.append(
                                {
                                    "step": "release_content_proof",
                                    "status": "GREEN",
                                    "code": "release_content_proof_match",
                                }
                            )
                        except Exception:
                            cleanup_failures.append("candidate_clone_cleanup_failed")
                            cleanup_steps.append(
                                {
                                    "step": "candidate_clone_cleanup",
                                    "status": "RED",
                                    "code": "candidate_clone_cleanup_failed",
                                }
                            )
                    elif business_process is not None and phase != "candidate_behavior":
                        try:
                            after_proof = _inspect_clone_content(
                                proof_dsn,
                                expected_database=runtime_receipt["working_database"],
                            )
                            runtime_receipt["content_proof_after"] = after_proof
                            if (
                                after_proof != expected_proof
                                or after_proof != runtime_receipt["content_proof_before"]
                            ):
                                raise EvidenceError("working database content changed during run")
                            cleanup_steps.append(
                                {
                                    "step": "after_content_proof",
                                    "status": "GREEN",
                                    "code": "after_content_proof_match",
                                }
                            )
                        except Exception:
                            cleanup_failures.append("after_content_proof_failed")
                            cleanup_steps.append(
                                {
                                    "step": "after_content_proof",
                                    "status": "RED",
                                    "code": "after_content_proof_failed",
                                }
                            )
                    if runtime_receipt:
                        runtime_receipt["lifecycle_exited"] = not cleanup_failures
                    if cleanup_failures:
                        if primary_error is not None:
                            primary_error.cleanup_failures = cleanup_failures
                        else:
                            raise EvidenceError(
                                "Business runtime cleanup failed:" + ",".join(cleanup_failures)
                            )
            except Exception as exc:
                if candidate_clone_created:
                    try:
                        _drop_task_databases(
                            candidate_admin_dsn,
                            (candidate_working_database,),
                        )
                        candidate_clone_created = False
                        release_after = _inspect_clone_content(
                            candidate_proof_dsn,
                            expected_database=candidate_template_database,
                            runtime_dsn=candidate_business_dsn,
                            required_session_pairs=semantic_runtime_session_pairs,
                        )
                        if release_after != candidate_release_proof:
                            raise EvidenceError(
                                "candidate release database changed after child setup error"
                            )
                    except EvidenceError as cleanup_exc:
                        exc = EvidenceError(
                            "candidate clone cleanup failed after child error:"
                            f"primary={type(exc).__name__};cleanup={type(cleanup_exc).__name__}"
                        )
                progress_state = _progress_log_state(progress_log_path)
                if progress_state not in progress_logs:
                    progress_logs.append(progress_state)
                if performance_run is not None and runtime_receipt:
                    performance_runtime_lifecycles.append(runtime_receipt)
                elif phase == "candidate_behavior" and runtime_receipt:
                    candidate_runtime_lifecycle = runtime_receipt
                failure = (
                    safe_subprocess_evidence(
                        "product_real_ui",
                        stage="real_ui_driver",
                        returncode=None,
                        stdout=getattr(exc, "stdout", None),
                        stderr=getattr(exc, "stderr", None),
                        error=exc,
                        environment=env,
                    )
                    | progress_state
                    | {"run_index": child_index}
                )
                child_failures.append(failure)
                continue
            if performance_run is not None:
                performance_runtime_lifecycles.append(runtime_receipt)
            elif phase == "candidate_behavior":
                candidate_runtime_lifecycle = runtime_receipt
            child_output: Any = None
            if raw_path.is_file():
                try:
                    child_output = json.loads(raw_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    child_output = {"status": "unreadable"}
            child_outcome = safe_subprocess_evidence(
                "product_real_ui",
                stage="real_ui_driver",
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
                environment=env,
            )
            if completed.returncode != 0 or not raw_path.is_file():
                failure = {
                    **child_outcome,
                    "child_output": safe_evidence_value(child_output),
                    "run_index": child_index,
                }
                child_failures.append(failure)
                continue
            try:
                child_observations = _validated_observations(
                    _json_object(raw_path, label="harness observations"),
                    kind=args.kind,
                    fixture_sha256=str(fixture["sha256"]),
                    contract=contract,
                    entry_inventory=entry_inventory,
                    phase=phase,
                    expected_runtime_binding=source,
                    expected_driver=expected_driver,
                    required_operation_ids=required_operation_ids,
                    required_scenario_ids=required_scenario_ids,
                    runtime_manifest_descriptor=runtime_manifest_descriptor,
                    performance_child_run=performance_run,
                )
            except EvidenceError as exc:
                failure = {
                    **child_outcome,
                    "child_output": safe_evidence_value(child_output),
                    "run_index": child_index,
                    "exception": safe_exception_evidence(
                        "product_real_ui_validation",
                        exc,
                    ),
                }
                child_failures.append(failure)
                continue
            validated_children.append(child_observations)

    if child_failures:
        failure = {
            "schema": {
                "candidate_behavior": CANDIDATE_BEHAVIOR_RUNNER_SCHEMA,
                "product_operation_performance": OPERATION_PERFORMANCE_RUNNER_SCHEMA,
            }.get(phase, RUNNER_SCHEMA),
            "runner_kind": args.kind,
            "runner_phase": phase,
            "ready": False,
            "execution_failure": child_failures[0],
            "execution_failures": child_failures,
            "performance_runtime_lifecycles": performance_runtime_lifecycles,
            "candidate_runtime_lifecycle": candidate_runtime_lifecycle,
            "driver_progress_logs": progress_logs,
        }
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(failure, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        raise EvidenceError("one or more real-UI child runs failed")

    if performance_plan is not None:
        merged = merge_performance_runs(
            [
                {
                    "run": performance_run,
                    "entry_operations": observations["entry_operations"],
                    "scenarios": observations["scenarios"],
                }
                for performance_run, observations in zip(
                    performance_plan,
                    validated_children,
                    strict=True,
                )
            ]
        )
        entry_operations, entry_summary = validate_entry_operations(
            merged["entry_operations"],
            entry_inventory=entry_inventory,
            contract=contract,
            kind=args.kind,
            phase=phase,
            expected_operation_ids=required_operation_ids,
        )
        observations = {
            **validated_children[0],
            "entry_operations": entry_operations,
            "entry_operation_summary": entry_summary,
            "scenarios": merged["scenarios"],
            "performance_run_summary": {
                key: value
                for key, value in merged.items()
                if key not in {"entry_operations", "scenarios"}
            },
        }
    else:
        observations = validated_children[0]
    if phase == "candidate_behavior" and (
        candidate_runtime_lifecycle.get("lifecycle_entered") is not True
        or candidate_runtime_lifecycle.get("lifecycle_exited") is not True
        or candidate_runtime_lifecycle.get("release_content_proof_before")
        != candidate_runtime_lifecycle.get("release_content_proof_after")
    ):
        raise EvidenceError("candidate task-owned runtime lifecycle is not closed")
    command = commands if len(commands) > 1 else commands[0]

    command_sha256 = hashlib.sha256(
        json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    payload = {
        "schema": {
            "candidate_behavior": CANDIDATE_BEHAVIOR_RUNNER_SCHEMA,
            "product_operation_performance": OPERATION_PERFORMANCE_RUNNER_SCHEMA,
        }.get(phase, RUNNER_SCHEMA),
        "runner_kind": args.kind,
        "runner_phase": phase,
        source_key: source,
        "fixture": fixture,
        "entry_inventory": {**_descriptor(args.entry_inventory), "binding": source},
        "runtime_required_manifest": runtime_manifest_descriptor,
        "harness": {
            "module": REAL_UI_DRIVER_MODULE,
            "path": driver_descriptor["path"],
            "bytes": driver_descriptor["size"],
            "sha256": driver_descriptor["sha256"],
            "cwd": str(ROOT),
            "command_sha256": command_sha256,
            "exit_code": 0,
            "structured_real_ui": True,
        },
        "driver_progress_logs": progress_logs,
        **observations,
    }
    if phase == "candidate_behavior":
        payload["evidence_type"] = "candidate_behavior"
        payload["source_asset"] = runtime_asset
        payload["release_version"] = release_version
        payload["release_binding"] = release_binding
        payload["business_evidence"] = business_evidence
        payload["candidate_runtime_lifecycle"] = candidate_runtime_lifecycle
    elif phase == "product_operation_performance":
        performance_contract = contract.get("performance_contract")
        if not isinstance(performance_contract, Mapping):
            raise EvidenceError("performance_contract is required for performance evidence")
        payload["evidence_type"] = "product_operation_performance"
        payload["source_asset"] = runtime_asset
        payload["release_version"] = RELEASE_VERSION
        payload["release_binding"] = release_binding
        payload["business_evidence"] = business_evidence
        payload["performance_contract"] = dict(performance_contract)
        payload["performance_contract_sha256"] = _canonical_sha256(performance_contract)
        payload["performance_runtime_lifecycles"] = performance_runtime_lifecycles
    else:
        payload["runtime_asset"] = runtime_asset
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    binding_parser = subparsers.add_parser(
        "bind-business-evidence",
        help="Rehash full BUSINESS evidence for an explicitly pinned release; execute no gate.",
    )
    binding_parser.add_argument("--release-version", choices=SUPPORTED_RELEASE_VERSIONS, required=True)
    binding_parser.add_argument("--source-commit", required=True)
    binding_parser.add_argument("--source-tree", required=True)
    binding_parser.add_argument("--business-scenario", type=Path, required=True)
    binding_parser.add_argument("--business-gate", type=Path, required=True)
    binding_parser.add_argument("--output", type=Path, required=True)
    collect_parser = subparsers.add_parser("collect")
    collect_parser.add_argument(
        "--release-version", choices=SUPPORTED_RELEASE_VERSIONS, default=RELEASE_VERSION,
    )
    # The 2.2.0 feature baseline and 2.1.27 recognition observations are
    # immutable reference-only inputs.  This formal collector may execute only
    # the current exact-H application.
    collect_parser.add_argument("--kind", choices=("current",), required=True)
    collect_parser.add_argument(
        "--phase",
        choices=(
            "candidate_behavior",
            "product_operation_performance",
            "terminal",
        ),
        default="terminal",
    )
    collect_parser.add_argument("--contract", type=Path, required=True)
    collect_parser.add_argument("--fixture", type=Path, required=True)
    collect_parser.add_argument("--entry-inventory", type=Path, required=True)
    collect_parser.add_argument("--runtime-required-manifest", type=Path)
    collect_parser.add_argument("--performance-run-plan", type=Path)
    collect_parser.add_argument("--business-scenario", type=Path)
    collect_parser.add_argument("--business-gate", type=Path)
    collect_parser.add_argument("--runtime-asset", type=Path, required=True)
    collect_parser.add_argument("--oracle-identity", type=Path)
    collect_parser.add_argument("--source-commit", default="")
    collect_parser.add_argument("--source-tree", default="")
    collect_parser.add_argument("--signer-thumbprint", default="")
    collect_parser.add_argument("--timeout-seconds", type=int, default=3600)
    collect_parser.add_argument("--output", type=Path, required=True)
    prepare_parser = subparsers.add_parser("prepare-performance-run-plan")
    prepare_parser.add_argument("--business-scenario", type=Path, required=True)
    prepare_parser.add_argument("--business-gate", type=Path, required=True)
    prepare_parser.add_argument("--source-commit", required=True)
    prepare_parser.add_argument("--source-tree", required=True)
    prepare_parser.add_argument("--admin-dsn-env", required=True)
    prepare_parser.add_argument("--production-template-database", required=True)
    prepare_parser.add_argument("--synthetic-template-database", required=True)
    prepare_parser.add_argument("--working-database-prefix", required=True)
    prepare_parser.add_argument(
        "--proof-dsn-env-template",
        default="COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_PROOF_DSN",
    )
    prepare_parser.add_argument(
        "--business-dsn-env-template",
        default="COSTFLOW_P8_M_PRODUCT_RUN_{run_index:02d}_BUSINESS_DSN",
    )
    prepare_parser.add_argument("--origin-url", default="https://localhost:63511")
    prepare_parser.add_argument("--normal-proxy-url", default="http://127.0.0.1:63512")
    prepare_parser.add_argument("--weak-proxy-url", default="http://127.0.0.1:63513")
    prepare_parser.add_argument("--ca-path", type=Path, required=True)
    prepare_parser.add_argument("--output", type=Path, required=True)
    fixture_parser = subparsers.add_parser("prepare-candidate-fixture")
    fixture_parser.add_argument("--template-fixture", type=Path, required=True)
    fixture_parser.add_argument("--source-commit", required=True)
    fixture_parser.add_argument("--source-tree", required=True)
    fixture_parser.add_argument("--ramp-focused-prepare", type=Path)
    fixture_parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "prepare-performance-run-plan":
            prepare_performance_run_plan(args)
        elif args.command == "prepare-candidate-fixture":
            prepare_candidate_fixture(args)
        elif args.command == "bind-business-evidence":
            payload = prepare_business_evidence_binding(args)
            with args.output.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
        else:
            payload = collect(args)
            with args.output.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
    except (EvidenceError, OSError, subprocess.TimeoutExpired) as exc:
        if not args.output.exists():
            failure = {
                "schema": (
                    "costflow.product_operation_performance.run_plan.v1"
                    if args.command == "prepare-performance-run-plan"
                    else FIXTURE_SCHEMA
                    if args.command == "prepare-candidate-fixture"
                    else "costflow.product_business_evidence_binding.v1"
                    if args.command == "bind-business-evidence"
                    else RUNNER_SCHEMA
                ),
                "runner_kind": getattr(args, "kind", ""),
                "runner_phase": getattr(args, "phase", ""),
                "ready": False,
                "execution_failure": {
                    "stage": "product_runner",
                    "id": "product_runner",
                    "exception": safe_exception_evidence("product_runner", exc),
                },
            }
            try:
                with args.output.open("x", encoding="utf-8") as handle:
                    json.dump(failure, handle, ensure_ascii=False, indent=2, sort_keys=True)
                    handle.write("\n")
            except OSError:
                pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
