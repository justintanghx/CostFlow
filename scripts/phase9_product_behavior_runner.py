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
import os
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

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
from business_api.performance_evidence_binding import collect_all_readiness  # noqa: E402
from scripts.phase9_terminal_credentials import (  # noqa: E402
    safe_evidence_value,
    safe_exception_evidence,
    safe_subprocess_evidence,
)

REAL_UI_DRIVER_MODULE = "scripts.phase9_product_behavior_real_ui"
REAL_UI_DRIVER_PATH = ROOT / "scripts" / "phase9_product_behavior_real_ui.py"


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


def _real_ui_driver_path() -> Path:
    return REAL_UI_DRIVER_PATH.resolve()


def _fixed_real_ui_command(args: argparse.Namespace, raw_path: Path) -> list[str]:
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
) -> tuple[dict[str, str], dict[str, Any]]:
    """Recompute the formal BUSINESS input descriptors and release identity."""

    scenario, scenario_descriptor = _formal_json_descriptor(
        scenario_path,
        label="formal BUSINESS scenario",
    )
    gate, gate_descriptor = _formal_json_descriptor(
        gate_path,
        label="formal BUSINESS Gate",
    )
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
    if (
        Path(identity["source_archive_path"]).resolve()
        != Path(verified_inputs["source_archive"]["path"])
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
) -> dict[str, str]:
    scenario = business_evidence.get("scenario")
    gate = business_evidence.get("gate")
    if not isinstance(scenario, Mapping) or not isinstance(gate, Mapping):
        raise EvidenceError("formal BUSINESS scenario/Gate descriptors are missing")
    identity, actual = bind_formal_business_evidence(
        Path(str(scenario.get("path") or "")),
        Path(str(gate.get("path") or "")),
        expected_source=expected_source,
    )
    if dict(release_binding) != identity or dict(business_evidence) != actual:
        raise EvidenceError("formal BUSINESS evidence was not emitted from actual input bytes")
    return identity


def _fixture_descriptor(path: Path) -> dict[str, Any]:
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
    return {"schema": FIXTURE_SCHEMA, "fixture_id": fixture_id, **_descriptor(path)}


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
    if expected_evidence_phase is not None and payload.get(
        "evidence_phase"
    ) != expected_evidence_phase:
        raise EvidenceError(
            f"{expected_evidence_phase} runner received mismatched observations"
        )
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
        if row.get("status") != "GREEN":
            raise EvidenceError(f"entry operation {operation_id} is not GREEN")
        if not str(row.get("ui_entrypoint") or "").strip() or not isinstance(
            row.get("state"), dict
        ):
            raise EvidenceError(f"entry operation {operation_id} lacks UI entrypoint/state")
        if not str(row.get("semantic_control_id") or "").strip():
            raise EvidenceError(f"entry operation {operation_id} lacks semantic_control_id")
        measurements = row.get("measurements")
        if kind == "old" or phase == "candidate_behavior":
            if measurements not in (None, []):
                raise EvidenceError("behavior/reference runner must not report performance metrics")
            validated.append(row)
            continue
        if not isinstance(measurements, list):
            raise EvidenceError(f"entry operation {operation_id} lacks measurements")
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
            _validate_measurement(operation_id, measurement, performance)
            max_stable = max(max_stable, float(measurement["stable_max_ms"]))
        if measured_dimensions != dimensions:
            raise EvidenceError(
                f"entry operation {operation_id} lacks production/2x normal/3Mbps dimensions"
            )
        validated.append(row)
        slowest.append({"operation_id": operation_id, "stable_ms": max_stable})
    top_n = int(performance.get("top_n") or 20) if isinstance(performance, Mapping) else 0
    slowest.sort(key=lambda item: (-float(item["stable_ms"]), str(item["operation_id"])))
    summary = {
        "expected_count": len(expected),
        "observed_count": len(observed),
        "green_count": len(observed),
        "red_count": 0,
    }
    if phase == "candidate_behavior":
        summary["coverage_percent"] = (
            100 if len(observed) == len(expected) else 0
        )
        return validated, summary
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
    contract = _json_object(args.contract, label="product behavior contract")
    if contract.get("schema") != CONTRACT_SCHEMA:
        raise EvidenceError(f"contract schema must equal {CONTRACT_SCHEMA}")
    fixture = _fixture_descriptor(args.fixture)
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
    if formal_phase:
        if args.business_scenario is None or args.business_gate is None:
            raise EvidenceError(
                "candidate/performance collection requires formal BUSINESS scenario and Gate"
            )
        release_binding, business_evidence = bind_formal_business_evidence(
            args.business_scenario,
            args.business_gate,
            expected_source=source,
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
    driver_path = _real_ui_driver_path()
    driver_descriptor = _descriptor(driver_path)
    expected_driver = {
        "kind": "tracked_costflow_source_runtime",
        "path": driver_descriptor["path"],
        "sha256": driver_descriptor["sha256"],
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="costflow-product-behavior-") as temp_dir:
        raw_path = Path(temp_dir) / "observations.json"
        command = _fixed_real_ui_command(args, raw_path)
        env = os.environ.copy()
        env.update(
            {
                "COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE": str(args.fixture.resolve()),
                "COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256": str(fixture["sha256"]),
                "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE": phase,
                "COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT": str(raw_path),
                **(
                    {
                        "COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_REQUIRED_MANIFEST": str(
                            args.runtime_required_manifest.resolve()
                        )
                    }
                    if args.runtime_required_manifest is not None
                    else {}
                ),
            }
        )
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            check=False,
            capture_output=True,
            timeout=args.timeout_seconds,
        )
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
        )
        if completed.returncode != 0 or not raw_path.is_file():
            failure = {
                "schema": {
                    "candidate_behavior": CANDIDATE_BEHAVIOR_RUNNER_SCHEMA,
                    "product_operation_performance": OPERATION_PERFORMANCE_RUNNER_SCHEMA,
                }.get(phase, RUNNER_SCHEMA),
                "runner_kind": args.kind,
                "runner_phase": phase,
                "ready": False,
                "execution_failure": {
                    **child_outcome,
                    "child_output": safe_evidence_value(child_output),
                },
            }
            with args.output.open("x", encoding="utf-8") as handle:
                json.dump(failure, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            raise EvidenceError("real-UI harness failed or produced no observation file")
        try:
            observations = _validated_observations(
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
            )
        except EvidenceError as exc:
            failure = {
                "schema": {
                    "candidate_behavior": CANDIDATE_BEHAVIOR_RUNNER_SCHEMA,
                    "product_operation_performance": OPERATION_PERFORMANCE_RUNNER_SCHEMA,
                }.get(phase, RUNNER_SCHEMA),
                "runner_kind": args.kind,
                "runner_phase": phase,
                "ready": False,
                "execution_failure": {
                    **child_outcome,
                    "child_output": safe_evidence_value(child_output),
                    "exception": safe_exception_evidence(
                        "product_real_ui_validation",
                        exc,
                    ),
                },
            }
            with args.output.open("x", encoding="utf-8") as handle:
                json.dump(failure, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            raise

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
        **observations,
    }
    if phase == "candidate_behavior":
        payload["evidence_type"] = "candidate_behavior"
        payload["source_asset"] = runtime_asset
        payload["release_version"] = RELEASE_VERSION
        payload["release_binding"] = release_binding
        payload["business_evidence"] = business_evidence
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
    else:
        payload["runtime_asset"] = runtime_asset
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    collect_parser = subparsers.add_parser("collect")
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
    collect_parser.add_argument("--business-scenario", type=Path)
    collect_parser.add_argument("--business-gate", type=Path)
    collect_parser.add_argument("--runtime-asset", type=Path, required=True)
    collect_parser.add_argument("--oracle-identity", type=Path)
    collect_parser.add_argument("--source-commit", default="")
    collect_parser.add_argument("--source-tree", default="")
    collect_parser.add_argument("--signer-thumbprint", default="")
    collect_parser.add_argument("--timeout-seconds", type=int, default=3600)
    collect_parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = collect(args)
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except (EvidenceError, OSError, subprocess.TimeoutExpired) as exc:
        if not args.output.exists():
            failure = {
                "schema": RUNNER_SCHEMA,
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
