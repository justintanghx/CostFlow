"""Validate the formal BUSINESS evidence binding used by performance gates."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from costflow.constants import FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS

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


class BusinessPerformanceBindingError(ValueError):
    """The formal BUSINESS scenario/Gate binding is missing or has drifted."""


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


def _release_identity(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != set(RELEASE_IDENTITY_FIELDS):
        raise BusinessPerformanceBindingError("business_release_identity_invalid")
    identity = {
        field: str(value.get(field) or "").strip()
        for field in RELEASE_IDENTITY_FIELDS
    }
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
        identity["release_version"] != "2.2.2"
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
    if (
        value.get("bytes") != actual["bytes"]
        or str(value.get("sha256") or "").strip().lower() != actual["sha256"]
        or str(Path(str(value.get("path") or "")).resolve(strict=False))
        != actual["path"]
    ):
        raise BusinessPerformanceBindingError(
            f"producer_file_descriptor_mismatch:{label}"
        )
    return actual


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
) -> dict[str, Any]:
    """Re-hash and validate the formal BUSINESS scenario, Gate and input files."""
    scenario, scenario_descriptor = _json_object(
        scenario_path,
        error="business_scenario_invalid",
    )
    gate, gate_descriptor = _json_object(
        gate_path,
        error="business_gate_invalid",
    )
    identity = _release_identity(scenario.get("release_identity"))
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
    if (
        str(Path(identity["source_archive_path"]).resolve(strict=False))
        != producer_files["source_archive"]["path"]
    ):
        raise BusinessPerformanceBindingError("producer_identity_path_mismatch")

    legacy = producer_inputs.get("legacy_oracle_db")
    components = legacy.get("components") if isinstance(legacy, Mapping) else None
    if (
        not isinstance(legacy, Mapping)
        or legacy.get("schema_version") != "costflow.sqlite_wal_triplet.v1"
        or not isinstance(components, Mapping)
        or set(components) != {"db", "wal", "shm"}
    ):
        raise BusinessPerformanceBindingError("legacy_oracle_binding_invalid")
    validated_components = {
        name: _producer_file_descriptor(
            f"legacy_oracle_db.{name}",
            components[name],
        )
        for name in ("db", "wal", "shm")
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
