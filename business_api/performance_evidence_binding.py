"""Validate the formal BUSINESS evidence binding used by performance gates."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from costflow.constants import FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS
from scripts.phase9_terminal_credentials import safe_exception_evidence

RELEASE_IDENTITY_FIELDS = (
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
SUPPORTED_RELEASE_VERSIONS = ("2.2.2", "2.4.6", "2.4.7-rc.1")
_FILE_INPUTS = (
    "canonical_raw",
    "source_archive",
    "canonical_snapshot",
    "migration_ledger",
    "fixture_manifest",
    "runtime_manifest",
)
_IDENTITY_DESCRIPTOR_HASHES = {
    "source_archive": "source_archive_sha256",
    "canonical_snapshot": "canonical_snapshot_sha256",
    "migration_ledger": "migration_ledger_hash",
    "fixture_manifest": "fixture_manifest_sha256",
    "runtime_manifest": "runtime_manifest_sha256",
}
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

READINESS_FAMILIES = (
    "Semantic",
    "PRODUCT",
    "FULL-CLOUD",
    "Restore",
    "Performance",
    "Release",
)

RELEASE_2_2_1_BINARY_ASSET_REFERENCE = {
    "reference_id": "release_2_2_1_binary_asset_reference",
    "feed": {
        "name": "releases.win.json",
        "bytes": 251,
        "sha256": "fbd4a02babd9e5e7dccdff6a0328e15c1683ed3ed665b67119019d874c2f9bf0",
    },
    "assets": {
        "CostFlow-2.2.1-full.nupkg": {
            "bytes": 173_251_001,
            "sha256": "23040d967ecb41ce7f9a041fcc66f1052436171c53e6dd738a578299a9c0bc28",
        },
        "CostFlow-win-Setup.exe": {
            "bytes": 177_714_904,
            "sha256": "eb9df9b28afd8f00fd9a8e9ad243c2d467e36063841c7435de70307c4e3f3d4e",
        },
        "CostFlow-win-Portable.zip": {
            "bytes": 173_249_825,
            "sha256": "6be7ce04d4e10c4379dde648a5689ad986cc7e34c8e87fbb99abaae88c073d60",
        },
    },
}
RELEASE_2_2_1_PROVISIONAL_DELTA_MANIFEST_SHA256 = (
    "ef7b873ea2efa99f50f0357da0e8b963fd317b713f959826f2d1cf3de713133e"
)
RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING = {
    "source_identity_status": "UNBOUND",
    "commit": "f353dc1c0ccbcafdee6474a3076eca16656ee497",
    "tree": "9da186cc3aee70bcd99009c443979b4a3949f202",
}
CANONICAL_PLAN_SHA256 = (
    "4e57952f3899acdba5bb3fb8eab2cf8d34c1a632b5685c78463c2edae8beb28b"
)


class BusinessPerformanceBindingError(ValueError):
    """The formal BUSINESS scenario/Gate binding is missing or has drifted."""


def collect_all_readiness(
    *,
    family: str,
    expected_ids: Sequence[str],
    validator: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Visit a finite top-level readiness inventory without first-fail exit."""
    if family not in READINESS_FAMILIES:
        raise ValueError("readiness_family_invalid")
    normalized = tuple(str(item).strip() for item in expected_ids)
    if not normalized or any(not item for item in normalized) or len(set(normalized)) != len(
        normalized
    ):
        raise ValueError("readiness_expected_ids_invalid")

    visited: list[str] = []
    failed_ids: list[str] = []
    blocked_ids: list[str] = []
    green_ids: list[str] = []
    technical_errors: list[dict[str, Any]] = []
    semantic_differences: list[dict[str, Any]] = []
    root_cause_batches: list[dict[str, Any]] = []
    blocked_dependencies: list[dict[str, Any]] = []
    classification_counts = {
        "collector_crash": 0,
        "environment_red": 0,
        "semantic_business_red": 0,
        "blocked": 0,
        "green": 0,
    }
    failure_count = 0
    contract_complete = True

    for item_id in normalized:
        visited.append(item_id)
        try:
            result = validator(item_id)
            payload = dict(result or {})
        except Exception as exc:  # diagnostic boundary: sanitize and continue
            failure_count += 1
            error_type = type(exc).__name__
            classification_counts["collector_crash"] += 1
            failed_ids.append(item_id)
            technical_errors.append(safe_exception_evidence(item_id, exc))
            root_cause_batches.append(
                {
                    "id": f"technical:{error_type}",
                    "classification": "collector_crash",
                    "affected_ids": [item_id],
                }
            )
            continue

        item_differences = payload.get("semantic_differences")
        if isinstance(item_differences, list):
            semantic_differences.extend(
                {"id": item_id, "difference": difference}
                for difference in item_differences
            )
        item_batches = payload.get("root_cause_batches")
        if isinstance(item_batches, list):
            root_cause_batches.extend(
                {"source_id": item_id, **dict(batch)}
                for batch in item_batches
                if isinstance(batch, Mapping)
            )
        classification = str(payload.get("classification") or "").strip().lower()
        if classification not in {
            "environment_red",
            "semantic_business_red",
            "blocked",
            "green",
        }:
            classification = (
                "semantic_business_red"
                if (
                    payload.get("status") in {"failed", "red"}
                    or payload.get("ready") is False
                    or payload.get("passed") is False
                    or bool(item_differences)
                )
                else "green"
            )
        blocked_by = payload.get("blocked_by")
        if classification == "blocked":
            blocked_ids.append(item_id)
            dependencies = (
                [str(item).strip() for item in blocked_by if str(item).strip()]
                if isinstance(blocked_by, list)
                else []
            )
            blocked_dependencies.append({"id": item_id, "blocked_by": dependencies})
            if not dependencies:
                contract_complete = False
                technical_errors.append(
                    {"id": item_id, "error_type": "BlockedDependencyMissing"}
                )
                root_cause_batches.append(
                    {
                        "id": "contract:blocked_dependency_missing",
                        "classification": "collector_crash",
                        "affected_ids": [item_id],
                    }
                )
        classification_counts[classification] += 1
        failed = (
            classification != "green"
            or payload.get("status") in {"failed", "red", "blocked"}
        )
        if failed:
            failure_count += 1
            if classification != "blocked":
                failed_ids.append(item_id)
        else:
            green_ids.append(item_id)

    missing = [item for item in normalized if item not in visited]
    uncovered_count = len(missing)
    complete = (
        list(normalized) == visited
        and not missing
        and uncovered_count == 0
        and contract_complete
    )
    return {
        "family": family,
        "expected_ids": list(normalized),
        "visited_ids": visited,
        "missing_ids": missing,
        "extra_ids": [],
        "failed_ids": failed_ids,
        "blocked_ids": blocked_ids,
        "green_ids": green_ids,
        "input_count": len(normalized),
        "visited_count": len(visited),
        "failure_count": failure_count,
        "uncovered_count": uncovered_count,
        "uncovered": uncovered_count,
        "technical_errors": technical_errors,
        "semantic_differences": semantic_differences,
        "blocked_dependencies": blocked_dependencies,
        "classification_counts": classification_counts,
        "root_cause_batches": root_cause_batches,
        "collect_all_complete": complete,
    }


def validate_release_2_2_1_foundation_binding(value: Any) -> dict[str, Any]:
    """Validate the binary-first 2.2.1 provenance and canonical-plan binding."""
    if not isinstance(value, Mapping):
        raise BusinessPerformanceBindingError("release_2_2_1_binding_invalid")
    expected_assets = RELEASE_2_2_1_BINARY_ASSET_REFERENCE["assets"]
    expected = {
        "release_2_2_1_binary_asset_reference": RELEASE_2_2_1_BINARY_ASSET_REFERENCE,
        "release_2_2_1_feed_sha256": RELEASE_2_2_1_BINARY_ASSET_REFERENCE["feed"][
            "sha256"
        ],
        "release_2_2_1_asset_hashes": {
            name: descriptor["sha256"]
            for name, descriptor in expected_assets.items()
        },
        "release_2_2_1_provisional_delta_manifest_sha256": (
            RELEASE_2_2_1_PROVISIONAL_DELTA_MANIFEST_SHA256
        ),
        "release_2_2_1_source_identity_status": (
            RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING["source_identity_status"]
        ),
        "provisional_source_ceiling_commit": (
            RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING["commit"]
        ),
        "provisional_source_ceiling_tree": (
            RELEASE_2_2_1_PROVISIONAL_SOURCE_CEILING["tree"]
        ),
        "canonical_plan_sha256": CANONICAL_PLAN_SHA256,
    }
    normalized = json.loads(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    if normalized != expected:
        raise BusinessPerformanceBindingError("release_2_2_1_binding_invalid")
    return expected


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _file_descriptor(path: Path, *, error: str) -> dict[str, Any]:
    resolved = path.resolve(strict=False)
    if not resolved.is_file():
        raise BusinessPerformanceBindingError(error)
    before = resolved.stat()
    digest = hashlib.sha256()
    with resolved.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    after = resolved.stat()
    if (before.st_size, before.st_mtime_ns) != (
        after.st_size,
        after.st_mtime_ns,
    ):
        raise BusinessPerformanceBindingError(error)
    return {
        "path": str(resolved),
        "bytes": after.st_size,
        "sha256": digest.hexdigest(),
    }


def _json_object(path: Path, *, error: str) -> tuple[dict[str, Any], dict[str, Any]]:
    descriptor = _file_descriptor(path, error=error)
    try:
        payload = json.loads(Path(descriptor["path"]).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BusinessPerformanceBindingError(error) from exc
    if not isinstance(payload, dict):
        raise BusinessPerformanceBindingError(error)
    return payload, descriptor


def _release_identity(
    value: Any, *, expected_release_version: str = "2.2.2"
) -> dict[str, Any]:
    if expected_release_version not in SUPPORTED_RELEASE_VERSIONS:
        raise BusinessPerformanceBindingError("business_release_version_unsupported")
    required_fields = set(RELEASE_IDENTITY_FIELDS)
    canonical_count_field = "canonical_snapshot_row_count"
    if not isinstance(value, Mapping) or set(value) not in (
        required_fields,
        required_fields | {canonical_count_field},
    ):
        raise BusinessPerformanceBindingError("business_release_identity_invalid")
    identity = {
        field: str(value.get(field) or "").strip()
        for field in RELEASE_IDENTITY_FIELDS
    }
    if canonical_count_field in value:
        canonical_count = value.get(canonical_count_field)
        if (
            isinstance(canonical_count, bool)
            or not isinstance(canonical_count, int)
            or canonical_count != sum(FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS.values())
        ):
            raise BusinessPerformanceBindingError("business_release_identity_invalid")
        identity[canonical_count_field] = canonical_count
    for field in (
        "commit",
        "tree",
        "source_archive_sha256",
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    ):
        identity[field] = identity[field].lower()
    if (
        identity["release_version"] != expected_release_version
        or _HEX40.fullmatch(identity["commit"]) is None
        or _HEX40.fullmatch(identity["tree"]) is None
        or not identity["source_archive_path"]
        or any(
            _HEX64.fullmatch(identity[field]) is None
            for field in (
                "source_archive_sha256",
                "migration_ledger_hash",
                "canonical_snapshot_sha256",
                "fixture_manifest_sha256",
                "runtime_manifest_sha256",
                "oracle_profile_hash",
                "database_fingerprint",
            )
        )
    ):
        raise BusinessPerformanceBindingError("business_release_identity_invalid")
    return identity


def _producer_file_descriptor(label: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BusinessPerformanceBindingError("producer_inputs_incomplete")
    actual = _file_descriptor(
        Path(str(value.get("path") or "")),
        error=f"producer_file_descriptor_mismatch:{label}",
    )
    declared_path = str(value.get("path") or "").strip()
    if (
        value.get("bytes") != actual["bytes"]
        or str(value.get("sha256") or "").strip().lower() != actual["sha256"]
        or not declared_path
    ):
        raise BusinessPerformanceBindingError(
            f"producer_file_descriptor_mismatch:{label}"
        )
    return {**actual, "path": declared_path}


def _oracle_root(value: Any, *, profile_id: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise BusinessPerformanceBindingError("producer_inputs_incomplete")
    result = {
        "path": str(value.get("path") or "").strip(),
        "profile_id": str(value.get("profile_id") or "").strip(),
        "version": str(value.get("version") or "").strip(),
        "commit": str(value.get("commit") or "").strip().lower(),
        "tree": str(value.get("tree") or "").strip().lower(),
    }
    tag = str(value.get("tag") or "").strip()
    if tag:
        result["tag"] = tag
    if (
        not result["path"]
        or result["profile_id"] != profile_id
        or not result["version"]
        or _HEX40.fullmatch(result["commit"]) is None
        or _HEX40.fullmatch(result["tree"]) is None
    ):
        raise BusinessPerformanceBindingError("producer_oracle_binding_invalid")
    return result


def _business_gate_is_green(gate: Mapping[str, Any]) -> bool:
    matrix = gate.get("matrix")
    leaf = gate.get("leaf_multiset")
    return (
        gate.get("gate") == "BUSINESS_SEMANTIC_PARITY_GATE"
        and gate.get("ready") is True
        and isinstance(matrix, Mapping)
        and matrix.get("ready") is True
        and isinstance(leaf, Mapping)
        and leaf.get("ready") is True
        and gate.get("operation_differences") == []
        and gate.get("view_differences") == []
        and gate.get("uncovered") == []
        and gate.get("unauthorized_changes") == 0
    )


def load_business_performance_binding(
    scenario_path: Path,
    gate_path: Path,
    *,
    expected_release_version: str = "2.2.2",
    expected_source: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Re-hash formal BUSINESS inputs; current-version callers must pin source.

    The evidence structure and business checks are unchanged. Historical callers
    retain the 2.2.2 default; accepting 2.4.6 requires an explicit version and
    commit/tree, so this compatibility entry cannot promote stale evidence.
    """
    if expected_release_version not in SUPPORTED_RELEASE_VERSIONS:
        raise BusinessPerformanceBindingError("business_release_version_unsupported")
    if expected_release_version != "2.2.2" and expected_source is None:
        raise BusinessPerformanceBindingError("business_expected_source_required")
    if expected_source is not None and (
        not isinstance(expected_source, Mapping)
        or set(expected_source) != {"commit", "tree"}
        or any(_HEX40.fullmatch(str(expected_source[field])) is None for field in expected_source)
    ):
        raise BusinessPerformanceBindingError("business_expected_source_invalid")
    scenario, scenario_descriptor = _json_object(
        scenario_path,
        error="business_scenario_invalid",
    )
    gate, gate_descriptor = _json_object(
        gate_path,
        error="business_gate_invalid",
    )
    if any(
        item.get("schema") == "costflow.product_business_evidence_binding.v1"
        or item.get("execution_performed") is False
        or str(item.get("acceptance_status") or "").casefold() == "unverified"
        or str(item.get("terminal_status") or "").casefold() == "unverified"
        for item in (scenario, gate)
    ):
        raise BusinessPerformanceBindingError("business_evidence_not_executed")
    identity = _release_identity(
        scenario.get("release_identity"), expected_release_version=expected_release_version
    )
    if expected_source is not None and any(
        identity[field] != expected_source[field] for field in ("commit", "tree")
    ):
        raise BusinessPerformanceBindingError("business_source_identity_mismatch")
    if not _business_gate_is_green(gate):
        raise BusinessPerformanceBindingError("business_gate_not_green")
    if gate.get("release_identity") != identity:
        raise BusinessPerformanceBindingError("business_gate_identity_mismatch")

    source_manifest = scenario.get("active_source_manifest")
    expected_counts = dict(FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS)
    if (
        scenario.get("all_active_source") is not True
        or not isinstance(source_manifest, Mapping)
        or source_manifest.get("record_count") != sum(expected_counts.values())
        or source_manifest.get("source_counts") != expected_counts
        or _HEX64.fullmatch(
            str(source_manifest.get("content_hash") or "").strip().lower()
        )
        is None
    ):
        raise BusinessPerformanceBindingError("business_source_snapshot_invalid")

    producer_inputs = scenario.get("producer_inputs")
    if not isinstance(producer_inputs, Mapping) or any(
        key not in producer_inputs
        for key in (
            *_FILE_INPUTS,
            "recognition_root",
            "calculation_root",
            "oracle_profile_hash",
            "legacy_oracle_db",
            "operation_inputs",
            "runtime_scope",
        )
    ):
        raise BusinessPerformanceBindingError("producer_inputs_incomplete")

    producer_files = {
        label: _producer_file_descriptor(label, producer_inputs[label])
        for label in _FILE_INPUTS
    }
    for label, identity_field in _IDENTITY_DESCRIPTOR_HASHES.items():
        if producer_files[label]["sha256"] != identity[identity_field]:
            raise BusinessPerformanceBindingError(
                f"producer_identity_hash_mismatch:{label}"
            )
    if identity["source_archive_path"] != producer_files["source_archive"]["path"]:
        raise BusinessPerformanceBindingError("producer_identity_path_mismatch")

    legacy = producer_inputs.get("legacy_oracle_db")
    components = legacy.get("components") if isinstance(legacy, Mapping) else None
    component_names = set(components) if isinstance(components, Mapping) else set()
    if (
        not isinstance(legacy, Mapping)
        or legacy.get("schema_version") != "costflow.sqlite_wal_triplet.v1"
        or not isinstance(components, Mapping)
        or component_names not in ({"db", "wal", "shm"}, {"database", "wal", "shm"})
    ):
        raise BusinessPerformanceBindingError("legacy_oracle_binding_invalid")
    validated_components = {
        name: _producer_file_descriptor(
            f"legacy_oracle_db.{name}",
            components[name],
        )
        for name in sorted(component_names)
    }
    if legacy.get("binding_sha256") != _canonical_hash(validated_components):
        raise BusinessPerformanceBindingError("legacy_oracle_binding_invalid")
    producer_files.update(
        {
            f"legacy_oracle_db.{name}": descriptor
            for name, descriptor in validated_components.items()
        }
    )

    oracle_roots = {
        "recognition_root": _oracle_root(
            producer_inputs["recognition_root"],
            profile_id="recognition_2_1_27",
        ),
        "calculation_root": _oracle_root(
            producer_inputs["calculation_root"],
            profile_id="calculation_2_2_0_p1",
        ),
    }
    if producer_inputs.get("oracle_profile_hash") != identity["oracle_profile_hash"]:
        raise BusinessPerformanceBindingError("producer_oracle_binding_invalid")
    if not isinstance(producer_inputs.get("operation_inputs"), Mapping) or not isinstance(
        producer_inputs.get("runtime_scope"),
        Mapping,
    ):
        raise BusinessPerformanceBindingError("producer_inputs_incomplete")

    return {
        "binding": identity,
        "business_evidence": {
            "scenario": scenario_descriptor,
            "gate": gate_descriptor,
            "producer_inputs": dict(sorted(producer_files.items())),
        },
        "host_validation": {
            "producer_inputs_sha256": _canonical_hash(producer_inputs),
            "producer_files": producer_files,
            "oracle_roots": oracle_roots,
        },
    }
