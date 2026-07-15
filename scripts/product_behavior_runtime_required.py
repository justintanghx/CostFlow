"""Shared validation for generated product-behavior runtime-required manifests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCHEMA = "costflow.product_behavior_runtime_required.v1"


class RuntimeManifestError(ValueError):
    """Raised when a runtime-required manifest cannot be trusted."""


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_descriptor(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": hashlib.sha256(resolved.read_bytes()).hexdigest(),
    }


def load_manifest(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise RuntimeManifestError(f"runtime-required manifest schema must equal {SCHEMA}")
    unsigned = dict(payload)
    fingerprint = str(unsigned.pop("content_fingerprint", "") or "")
    if fingerprint != canonical_sha256(unsigned):
        raise RuntimeManifestError("runtime-required manifest content fingerprint mismatch")
    if payload.get("ready") is not True or payload.get("errors") != []:
        raise RuntimeManifestError("runtime-required manifest is not ready")
    return payload


def _validate_descriptor(descriptor: Mapping[str, Any], *, label: str) -> Path:
    path = Path(str(descriptor.get("path") or ""))
    if not path.is_file():
        raise RuntimeManifestError(f"{label} path is missing")
    actual = file_descriptor(path)
    for field in ("size", "sha256"):
        if str(descriptor.get(field) or "").casefold() != str(actual[field]).casefold():
            raise RuntimeManifestError(f"{label} {field} mismatch")
    return path


def required_ids(
    manifest: Mapping[str, Any],
    *,
    kind: str,
    binding: Mapping[str, Any],
    entry_inventory_path: Path,
) -> tuple[set[str], set[str]]:
    if kind not in {"old", "current"}:
        raise RuntimeManifestError("runtime manifest kind must be old or current")
    bindings = manifest.get("binding")
    if not isinstance(bindings, Mapping) or bindings.get(kind) != dict(binding):
        raise RuntimeManifestError(f"runtime manifest {kind} binding mismatch")
    inputs = manifest.get("inputs")
    if not isinstance(inputs, Mapping):
        raise RuntimeManifestError("runtime manifest inputs are missing")
    descriptor = inputs.get(f"{kind}_entry_inventory")
    if not isinstance(descriptor, Mapping):
        raise RuntimeManifestError(f"runtime manifest {kind} entry inventory is missing")
    bound_inventory = _validate_descriptor(descriptor, label=f"{kind} entry inventory")
    if bound_inventory.resolve() != entry_inventory_path.resolve():
        raise RuntimeManifestError(f"runtime manifest {kind} entry inventory path mismatch")
    required = manifest.get("runtime_required")
    kind_required = required.get(kind) if isinstance(required, Mapping) else None
    if not isinstance(kind_required, Mapping):
        raise RuntimeManifestError(f"runtime manifest {kind} required set is missing")
    operations = kind_required.get("operation_ids")
    scenarios = kind_required.get("scenario_ids")
    if not isinstance(operations, list) or not isinstance(scenarios, list):
        raise RuntimeManifestError(f"runtime manifest {kind} required IDs must be lists")
    operation_ids = {str(item) for item in operations if str(item)}
    scenario_ids = {str(item) for item in scenarios if str(item)}
    if len(operation_ids) != len(operations) or len(scenario_ids) != len(scenarios):
        raise RuntimeManifestError(f"runtime manifest {kind} required IDs are invalid")
    return operation_ids, scenario_ids
