#!/usr/bin/env python3
"""Fail-closed, 2.4.6-only release-tail adapter for CostFlow.

The module deliberately separates immutable local preparation from external
effects.  Object-store writes are possible only through an injected adapter,
only after a complete remote preflight, and only with an exact confirmation.
Finalization consumes readback receipts; it never manufactures Git, tag, floor,
or GitHub evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

try:
    from scripts.release_226_feed import PREVIOUS_VERSION, RELEASE_VERSION
except ImportError:  # Direct script execution.
    from release_226_feed import PREVIOUS_VERSION, RELEASE_VERSION  # type: ignore[no-redef]
SIGNED_BUILD_SCHEMA = "costflow.product_recovery_signed_build.v1"
PROMOTION_SCHEMA = "costflow.product_recovery_promotion.v1"
FEED_READBACK_SCHEMA = "costflow.product_recovery_feed_readback.v1"
FEED_BASELINE_SCHEMA = "costflow.product_recovery_feed_baseline.v1"
CANARY_SCHEMA = "costflow.product_recovery_canary.v1"
RELEASE_SCHEMA = "costflow.product_recovery_release.v1"
FEED_NAME = "releases.win.json"
PROMOTION_LOCK_NAME = "release-promotion.lock.json"
APPLY_CONFIRMATION = f"PROMOTE COSTFLOW {RELEASE_VERSION} FEED LAST"
RESTORE_CONFIRMATION = f"RESTORE COSTFLOW {PREVIOUS_VERSION} FEED"
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_FEED_HEX40 = re.compile(r"[0-9a-fA-F]{40}")
_FEED_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SAFE_BUCKET = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
_SAFE_REGION = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_SEMVER = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)")
_REQUIRED_ASSET_LABELS = {
    "setup",
    "portable",
    "full_setup",
    "baseline_full_nupkg",
    "full_nupkg",
    "delta_nupkg",
    "feed",
}
_PHASE_SCHEMAS = {
    "deploy": "costflow.product_recovery_deploy.v1",
    "smoke": "costflow.product_recovery_smoke.v1",
}


class ObjectStore(Protocol):
    """Exclusive release-channel object-store seam used by :func:`promote_assets`.

    Immutable objects are create-only. Feed replacement requires the held
    channel lock and a fresh expected-hash check; it is not provider-side CAS.
    Locks never expire and uncertain operations never unlock automatically.
    """

    def acquire_lock(self, key: str, owner: Mapping[str, Any]) -> None: ...

    def adopt_orphan_lock(self, key: str, owner: Mapping[str, Any], *,
                          expected_body_sha256: str) -> None: ...

    def assert_lock_owned(self, key: str, owner: Mapping[str, Any]) -> None: ...

    def release_lock(self, key: str, owner: Mapping[str, Any]) -> None: ...

    def inspect(self, key: str) -> Mapping[str, Any] | None: ...

    def upload_if_unchanged(
        self,
        source: Path,
        key: str,
        *,
        expected_remote_sha256: str | None,
    ) -> None: ...

    def readback(self, key: str, *, cache_bypass: bool) -> Mapping[str, Any]: ...


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_hex(value: object, length: int, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    matcher = _HEX40 if length == 40 else _HEX64
    if matcher.fullmatch(clean) is None:
        raise ValueError(f"{field} must be a {length}-character hexadecimal value")
    return clean


def _require_mapping(value: object, *, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    return dict(value)


def _load_json(path: Path, *, label: str) -> tuple[Path, dict[str, Any]]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"{label} is missing: {resolved}")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is unreadable: {resolved}") from exc
    return resolved, _require_mapping(payload, field=label)


def _file_descriptor(path: Path) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"receipt or artifact is missing: {resolved}")
    return {
        "path": str(resolved),
        "bytes": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _normalize_binding(value: object, *, label: str) -> dict[str, str]:
    raw = _require_mapping(value, field=f"{label} binding")
    archive_text = str(raw.get("source_archive_path") or "").strip()
    if not archive_text:
        raise ValueError(f"{label} source_archive_path is missing")
    archive = Path(archive_text).resolve()
    archive_sha256 = _require_hex(
        raw.get("source_archive_sha256"),
        64,
        field=f"{label}.source_archive_sha256",
    )
    if not archive.is_file() or _sha256(archive) != archive_sha256:
        raise ValueError(f"{label} source archive changed or is missing")
    return {
        "commit": _require_hex(raw.get("commit"), 40, field=f"{label}.commit"),
        "tree": _require_hex(raw.get("tree"), 40, field=f"{label}.tree"),
        "source_archive_path": str(archive),
        "source_archive_sha256": archive_sha256,
    }


def _normalize_asset(item: object, *, label: str) -> dict[str, Any]:
    raw = _require_mapping(item, field=label)
    asset_label = str(raw.get("label") or "").strip()
    path_text = str(raw.get("path") or "").strip()
    if not asset_label or not path_text:
        raise ValueError(f"{label} must include label and path")
    path = Path(path_text).resolve()
    if not path.is_file():
        raise ValueError(f"{label} is missing: {path}")
    try:
        expected_bytes = int(raw.get("bytes"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}.bytes is invalid") from exc
    expected_sha = _require_hex(raw.get("sha256"), 64, field=f"{label}.sha256")
    if expected_bytes <= 0 or path.stat().st_size != expected_bytes:
        raise ValueError(f"{label} size changed")
    if _sha256(path) != expected_sha:
        raise ValueError(f"{label} hash changed")
    return {
        "label": asset_label,
        "name": path.name,
        "path": str(path),
        "bytes": expected_bytes,
        "sha256": expected_sha,
    }


def _normalize_file_descriptor(value: object, *, label: str) -> dict[str, Any]:
    raw = _require_mapping(value, field=label)
    path_text = str(raw.get("path") or "").strip()
    if not path_text:
        raise ValueError(f"{label}.path is missing")
    path = Path(path_text).resolve()
    if not path.is_file():
        raise ValueError(f"{label} is missing: {path}")
    try:
        expected_bytes = int(raw.get("bytes"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}.bytes is invalid") from exc
    expected_sha256 = _require_hex(raw.get("sha256"), 64, field=f"{label}.sha256")
    if expected_bytes <= 0 or path.stat().st_size != expected_bytes:
        raise ValueError(f"{label} size changed")
    if _sha256(path) != expected_sha256:
        raise ValueError(f"{label} hash changed")
    return {"path": str(path), "bytes": expected_bytes, "sha256": expected_sha256}


def _version_key(value: object, *, label: str) -> tuple[int, int, int]:
    text = str(value or "").strip()
    match = _SEMVER.fullmatch(text)
    if match is None:
        raise ValueError(f"{label} version is invalid")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _load_feed_rows(path: Path, *, label: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    resolved = Path(path).resolve()
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is not valid JSON") from exc
    raw_rows = payload.get("Assets") if isinstance(payload, Mapping) else None
    if not isinstance(raw_rows, list) or not raw_rows:
        raise ValueError(f"{label} has no asset rows")
    normalized: list[dict[str, Any]] = []
    for index, value in enumerate(raw_rows):
        row = _require_mapping(value, field=f"{label}.Assets[{index}]")
        name = str(row.get("FileName") or "").strip()
        version = str(row.get("Version") or "").strip()
        package_type = str(row.get("Type") or "").strip()
        sha1 = str(row.get("SHA1") or "").strip().upper()
        sha256 = str(row.get("SHA256") or "").strip().upper()
        size = row.get("Size")
        _version_key(version, label=f"{label}.Assets[{index}]")
        if (
            row.get("PackageId") != "CostFlow"
            or package_type not in {"Full", "Delta"}
            or _SAFE_NAME.fullmatch(name) is None
            or Path(name).name != name
            or _FEED_HEX40.fullmatch(sha1) is None
            or _FEED_HEX64.fullmatch(sha256) is None
            or type(size) is not int
            or size <= 0
        ):
            raise ValueError(f"{label}.Assets[{index}] is invalid")
        normalized.append(
            {
                "name": name,
                "version": version,
                "type": package_type,
                "bytes": size,
                "sha256": sha256.lower(),
            }
        )
    names = [row["name"] for row in normalized]
    identities = [(row["version"], row["type"]) for row in normalized]
    if len(names) != len(set(names)) or len(identities) != len(set(identities)):
        raise ValueError(f"{label} contains duplicate assets")
    return [dict(row) for row in raw_rows], normalized


def _single_feed_row(
    rows: list[dict[str, Any]], *, version: str, package_type: str, label: str
) -> dict[str, Any]:
    matches = [
        row for row in rows if row["version"] == version and row["type"] == package_type
    ]
    if len(matches) != 1:
        raise ValueError(f"{label} must contain one {version} {package_type} asset")
    return matches[0]


def _require_feed_matches_local(
    row: Mapping[str, Any], asset: Mapping[str, Any], *, label: str
) -> None:
    if (
        row.get("name") != asset.get("name")
        or row.get("bytes") != asset.get("bytes")
        or row.get("sha256") != asset.get("sha256")
    ):
        raise ValueError(f"{label} does not match the signed local asset")


def _asset_set_identity(assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "label": item["label"],
            "name": item["name"],
            "bytes": item["bytes"],
            "sha256": item["sha256"],
        }
        for item in assets
    ]


def _validate_signed_build(
    path: Path,
) -> tuple[dict[str, Any], dict[str, str], list[dict[str, Any]], str]:
    resolved, payload = _load_json(path, label="signed build manifest")
    if payload.get("schema") != SIGNED_BUILD_SCHEMA:
        raise ValueError(f"signed build schema must equal {SIGNED_BUILD_SCHEMA}")
    if payload.get("ready") is not True:
        raise ValueError("signed build is not ready")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"signed build release_version must equal {RELEASE_VERSION}")
    if payload.get("remote_writes") is not False:
        raise ValueError("signed build must prove remote_writes=false")
    if payload.get("pfx_used") is not False:
        raise ValueError("signed build must prove pfx_used=false")
    binding = _normalize_binding(payload.get("binding"), label="signed build")
    _require_hex(payload.get("signer_thumbprint"), 40, field="signer_thumbprint")

    gate = _require_mapping(payload.get("full_gate"), field="full_gate")
    if gate.get("status") == "passed":
        gate_path = Path(str(gate.get("path") or "")).resolve()
        gate_sha = _require_hex(gate.get("sha256"), 64, field="full_gate.sha256")
        if not gate_path.is_file() or _sha256(gate_path) != gate_sha:
            raise ValueError("signed build full Gate evidence changed or is missing")
        full_gate = {"status": "passed", "path": str(gate_path), "sha256": gate_sha}
    elif gate.get("status") == "waived":
        reason = gate.get("reason")
        if (
            gate.get("authority") != "explicit_product_owner_instruction"
            or not isinstance(reason, str)
            or not reason.strip()
        ):
            raise ValueError("full Gate waiver requires explicit product owner authority and reason")
        full_gate = {
            "status": "waived",
            "authority": "explicit_product_owner_instruction",
            "reason": reason.strip(),
        }
    else:
        raise ValueError("signed build full Gate must be passed or explicitly waived")

    previous_feed = _normalize_file_descriptor(
        payload.get("previous_feed"), label="signed build previous_feed"
    )

    raw_assets = payload.get("assets")
    if not isinstance(raw_assets, list):
        raise ValueError("signed build assets must be an array")
    assets = [
        _normalize_asset(item, label=f"signed build assets[{index}]")
        for index, item in enumerate(raw_assets)
    ]
    labels = [str(item["label"]) for item in assets]
    names = [str(item["name"]) for item in assets]
    paths = [str(item["path"]) for item in assets]
    if set(labels) != _REQUIRED_ASSET_LABELS or len(labels) != len(_REQUIRED_ASSET_LABELS):
        raise ValueError("signed build asset labels are incomplete or duplicated")
    if len(names) != len(set(names)) or len(paths) != len(set(paths)):
        raise ValueError("signed build asset names or paths are duplicated")
    by_label = {str(item["label"]): item for item in assets}
    expected_fixed_names = {
        "setup": f"CostFlow-win-Setup-{RELEASE_VERSION}.exe",
        "portable": f"CostFlow-win-Portable-{RELEASE_VERSION}.zip",
        "full_setup": f"CostFlow-Full-Setup-{RELEASE_VERSION}.exe",
        "baseline_full_nupkg": f"CostFlow-{PREVIOUS_VERSION}-full.nupkg",
        "feed": FEED_NAME,
    }
    if any(by_label[label]["name"] != name for label, name in expected_fixed_names.items()):
        raise ValueError("signed build contains a non-versioned or unexpected release asset name")
    for label, package_type in (("full_nupkg", "full"), ("delta_nupkg", "delta")):
        item = by_label[label]
        match = re.fullmatch(
            rf"CostFlow-{re.escape(RELEASE_VERSION)}-([0-9a-f]{{12}})-{package_type}\.nupkg",
            str(item["name"]),
        )
        if match is None or match.group(1) != str(item["sha256"])[:12]:
            raise ValueError(f"signed build {label} is not content-addressed by its SHA256")

    previous_raw, previous_rows = _load_feed_rows(
        Path(previous_feed["path"]), label="signed build previous feed"
    )
    if max(_version_key(row["version"], label="previous feed") for row in previous_rows) != (
        _version_key(PREVIOUS_VERSION, label="previous release")
    ):
        raise ValueError(f"signed build previous feed latest version must equal {PREVIOUS_VERSION}")
    previous_full = _single_feed_row(
        previous_rows,
        version=PREVIOUS_VERSION,
        package_type="Full",
        label="signed build previous feed",
    )
    baseline = by_label["baseline_full_nupkg"]
    if (
        previous_full["bytes"] != baseline["bytes"]
        or previous_full["sha256"] != baseline["sha256"]
    ):
        raise ValueError("signed build 2.4.5 baseline bytes do not match the previous feed")

    current_raw, current_rows = _load_feed_rows(
        Path(by_label["feed"]["path"]), label="signed build release feed"
    )
    if current_raw[2:] != previous_raw:
        raise ValueError("signed build release feed does not preserve the prior feed history")
    if [(row["version"], row["type"]) for row in current_rows[:2]] != [
        (RELEASE_VERSION, "Full"),
        (RELEASE_VERSION, "Delta"),
    ]:
        raise ValueError("signed build release feed must begin with the 2.4.6 Full and Delta")
    _require_feed_matches_local(
        _single_feed_row(
            current_rows,
            version=RELEASE_VERSION,
            package_type="Full",
            label="signed build release feed",
        ),
        by_label["full_nupkg"],
        label="signed build release feed Full",
    )
    _require_feed_matches_local(
        _single_feed_row(
            current_rows,
            version=RELEASE_VERSION,
            package_type="Delta",
            label="signed build release feed",
        ),
        by_label["delta_nupkg"],
        label="signed build release feed Delta",
    )
    asset_set_sha256 = _canonical_sha256(_asset_set_identity(assets))
    payload_descriptor = {
        **_file_descriptor(resolved),
        "schema": SIGNED_BUILD_SCHEMA,
        "release_version": RELEASE_VERSION,
        "signer_thumbprint": str(payload["signer_thumbprint"]).strip().upper(),
        "full_gate": full_gate,
        "previous_feed": previous_feed,
        "previous_full_nupkg": dict(previous_full),
    }
    return payload_descriptor, binding, assets, asset_set_sha256


def _validate_phase(
    path: Path,
    *,
    phase: str,
    binding: Mapping[str, str],
    asset_set_sha256: str,
) -> dict[str, Any]:
    resolved, payload = _load_json(path, label=f"{phase} evidence")
    if payload.get("schema") != _PHASE_SCHEMAS[phase]:
        raise ValueError(f"{phase} evidence schema is invalid")
    if payload.get("ready") is not True or payload.get("terminal_status") != "passed":
        raise ValueError(f"{phase} evidence is not terminal passed")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"{phase} evidence release_version must equal {RELEASE_VERSION}")
    if _normalize_binding(payload.get("binding"), label=phase) != dict(binding):
        raise ValueError(f"{phase} evidence release binding mismatch")
    if (
        _require_hex(
            payload.get("asset_set_sha256"),
            64,
            field=f"{phase}.asset_set_sha256",
        )
        != asset_set_sha256
    ):
        raise ValueError(f"{phase} evidence asset-set binding mismatch")
    descriptor: dict[str, Any] = {
        **_file_descriptor(resolved),
        "schema": _PHASE_SCHEMAS[phase],
        "release_version": RELEASE_VERSION,
    }
    return descriptor


def _normalize_destination(value: object, *, label: str) -> dict[str, str]:
    raw = _require_mapping(value, field=label)
    provider = str(raw.get("provider") or "").strip()
    environment = str(raw.get("environment") or "").strip()
    bucket = str(raw.get("bucket") or "").strip()
    region = str(raw.get("region") or "").strip()
    prefix = str(raw.get("prefix") or "").strip("/")
    if provider != "tencent-cos":
        raise ValueError(f"{label} provider must equal tencent-cos")
    if environment != "production":
        raise ValueError(f"{label} must bind the production environment")
    if _SAFE_BUCKET.fullmatch(bucket) is None or _SAFE_REGION.fullmatch(region) is None:
        raise ValueError(f"{label} bucket or region is invalid")
    _remote_key(prefix, FEED_NAME)
    return {
        "provider": provider,
        "environment": environment,
        "bucket": bucket,
        "region": region,
        "prefix": prefix,
    }


def _public_origin(destination: Mapping[str, str]) -> str:
    return f"https://{destination['bucket']}.cos.{destination['region']}.myqcloud.com"


def _validate_feed_baseline(
    path: Path,
    *,
    binding: Mapping[str, str],
    asset_set_sha256: str,
    signed_build: Mapping[str, Any],
    assets: list[dict[str, Any]],
) -> dict[str, Any]:
    resolved, payload = _load_json(path, label="feed baseline evidence")
    if payload.get("schema") != FEED_BASELINE_SCHEMA:
        raise ValueError(f"feed baseline schema must equal {FEED_BASELINE_SCHEMA}")
    if payload.get("ready") is not True or payload.get("terminal_status") != "passed":
        raise ValueError("feed baseline evidence is not terminal passed")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"feed baseline release_version must equal {RELEASE_VERSION}")
    if payload.get("previous_release_version") != PREVIOUS_VERSION:
        raise ValueError("feed baseline previous release must equal 2.4.5")
    if _normalize_binding(payload.get("binding"), label="feed baseline") != dict(binding):
        raise ValueError("feed baseline release binding mismatch")
    if (
        _require_hex(
            payload.get("asset_set_sha256"),
            64,
            field="feed_baseline.asset_set_sha256",
        )
        != asset_set_sha256
    ):
        raise ValueError("feed baseline asset-set binding mismatch")
    if (
        payload.get("cache_bypassed") is not True
        or not str(payload.get("verified_at") or "").strip()
    ):
        raise ValueError("feed baseline is not a no-cache verified receipt")
    if payload.get("remote_writes") is not False:
        raise ValueError("feed baseline must prove remote_writes=false")
    destination = _normalize_destination(
        payload.get("destination"), label="feed baseline destination"
    )
    expected_feed_key = _remote_key(destination["prefix"], FEED_NAME)
    previous_feed = _require_mapping(
        signed_build.get("previous_feed"), field="signed build previous_feed descriptor"
    )
    if (
        payload.get("remote_key") != expected_feed_key
        or payload.get("feed_bytes") != previous_feed.get("bytes")
        or payload.get("feed_sha256") != previous_feed.get("sha256")
    ):
        raise ValueError("feed baseline public feed identity does not match the signed build")
    baseline_local = next(item for item in assets if item["label"] == "baseline_full_nupkg")
    previous_full = _require_mapping(
        signed_build.get("previous_full_nupkg"),
        field="signed build previous full-package descriptor",
    )
    baseline_remote = _require_mapping(
        payload.get("baseline_full_nupkg"), field="feed baseline full package"
    )
    expected_baseline_key = _remote_key(destination["prefix"], str(previous_full.get("name")))
    if (
        baseline_remote.get("name") != previous_full.get("name")
        or baseline_remote.get("remote_key") != expected_baseline_key
        or baseline_remote.get("bytes") != baseline_local["bytes"]
        or baseline_remote.get("sha256") != baseline_local["sha256"]
        or baseline_remote.get("bytes") != previous_full.get("bytes")
        or baseline_remote.get("sha256") != previous_full.get("sha256")
        or baseline_remote.get("cache_bypassed") is not True
        or not str(baseline_remote.get("verified_at") or "").strip()
    ):
        raise ValueError("feed baseline 2.4.5 full-package identity is incomplete or drifted")
    if "verification" in baseline_remote:
        proof = _remote_descriptor(baseline_remote, label="baseline verification")["verification"]
        identity = _require_mapping(proof.get("object"), field="baseline object verification")
        if (identity.get("remote_key") != expected_baseline_key
                or identity.get("release_version") != PREVIOUS_VERSION
                or any(identity.get(field) != destination[field] for field in ("bucket", "region", "environment"))):
            raise ValueError("feed baseline object verification identity differs")
    return {
        **_file_descriptor(resolved),
        "schema": FEED_BASELINE_SCHEMA,
        "release_version": RELEASE_VERSION,
        "previous_release_version": PREVIOUS_VERSION,
        "destination": destination,
        "remote_key": expected_feed_key,
        "feed_bytes": int(payload["feed_bytes"]),
        "feed_sha256": _require_hex(
            payload.get("feed_sha256"),
            64,
            field="feed_baseline.feed_sha256",
        ),
        "cache_bypassed": True,
        "verified_at": str(payload["verified_at"]),
        "baseline_full_nupkg": {
            "name": str(baseline_remote["name"]),
            "remote_key": str(baseline_remote["remote_key"]),
            "bytes": int(baseline_remote["bytes"]),
            "sha256": _require_hex(
                baseline_remote.get("sha256"),
                64,
                field="feed_baseline.baseline_full_nupkg.sha256",
            ),
            "cache_bypassed": True,
            "verified_at": str(baseline_remote["verified_at"]),
            **({"verification": dict(baseline_remote["verification"])} if "verification" in baseline_remote else {}),
        },
    }


def prepare_promotion(
    *,
    signed_build_path: Path,
    deploy_path: Path,
    smoke_path: Path,
    feed_baseline_path: Path,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Bind the immutable signed build and all pre-promotion evidence."""

    signed, binding, all_assets, asset_set_sha256 = _validate_signed_build(signed_build_path)
    evidence: dict[str, dict[str, Any]] = {
        phase: _validate_phase(
            path,
            phase=phase,
            binding=binding,
            asset_set_sha256=asset_set_sha256,
        )
        for phase, path in {
            "deploy": deploy_path,
            "smoke": smoke_path,
        }.items()
    }
    evidence["feed_baseline"] = _validate_feed_baseline(
        feed_baseline_path,
        binding=binding,
        asset_set_sha256=asset_set_sha256,
        signed_build=signed,
        assets=all_assets,
    )
    baseline = next(item for item in all_assets if item["label"] == "baseline_full_nupkg")
    publish_assets = [dict(item) for item in all_assets if item["label"] != "baseline_full_nupkg"]
    feed = next(item for item in publish_assets if item["label"] == "feed")
    upload_order = [item["name"] for item in publish_assets if item["label"] != "feed"] + [
        FEED_NAME
    ]
    manifest = {
        "schema": PROMOTION_SCHEMA,
        "manifest_type": "prepared",
        "ready": True,
        "release_version": RELEASE_VERSION,
        "binding": binding,
        "signer_thumbprint": signed["signer_thumbprint"],
        "asset_set_sha256": asset_set_sha256,
        "destination": dict(evidence["feed_baseline"]["destination"]),
        "signed_build": signed,
        "evidence": evidence,
        "baseline": baseline,
        "assets": publish_assets,
        "upload_order": upload_order,
        "feed": dict(feed),
        "feed_upload_planned_last": True,
        "expected_previous_feed_sha256": evidence["feed_baseline"]["feed_sha256"],
        "remote_writes": False,
    }
    if output_path is not None:
        _write_json(output_path, manifest)
    return manifest


def load_prepared_manifest(path: Path) -> dict[str, Any]:
    """Reload a prepared manifest and rehash every bound local input."""

    _resolved, payload = _load_json(path, label="prepared promotion manifest")
    if payload.get("schema") != PROMOTION_SCHEMA or payload.get("manifest_type") != "prepared":
        raise ValueError("unsupported prepared promotion manifest schema")
    if payload.get("ready") is not True or payload.get("remote_writes") is not False:
        raise ValueError("prepared promotion manifest is not a no-write ready receipt")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"prepared promotion release_version must equal {RELEASE_VERSION}")

    signed_raw = _require_mapping(payload.get("signed_build"), field="signed_build descriptor")
    signed_path = Path(str(signed_raw.get("path") or ""))
    signed, binding, all_assets, asset_set_sha256 = _validate_signed_build(signed_path)
    if signed != signed_raw:
        raise ValueError("signed build changed after promotion preparation")
    if payload.get("binding") != binding:
        raise ValueError("prepared promotion release binding changed")
    if payload.get("asset_set_sha256") != asset_set_sha256:
        raise ValueError("prepared promotion asset-set binding changed")
    if payload.get("signer_thumbprint") != signed["signer_thumbprint"]:
        raise ValueError("prepared promotion signer binding changed")

    evidence_raw = _require_mapping(payload.get("evidence"), field="prepared evidence")
    if set(evidence_raw) != {*_PHASE_SCHEMAS, "feed_baseline"}:
        raise ValueError("prepared evidence matrix is incomplete")
    evidence: dict[str, dict[str, Any]] = {}
    for phase in _PHASE_SCHEMAS:
        declared = _require_mapping(evidence_raw.get(phase), field=f"{phase} descriptor")
        actual = _validate_phase(
            Path(str(declared.get("path") or "")),
            phase=phase,
            binding=binding,
            asset_set_sha256=asset_set_sha256,
        )
        if actual != declared:
            raise ValueError(f"{phase} evidence changed after promotion preparation")
        evidence[phase] = actual
    baseline_declared = _require_mapping(
        evidence_raw.get("feed_baseline"),
        field="feed baseline descriptor",
    )
    baseline_actual = _validate_feed_baseline(
        Path(str(baseline_declared.get("path") or "")),
        binding=binding,
        asset_set_sha256=asset_set_sha256,
        signed_build=signed,
        assets=all_assets,
    )
    if baseline_actual != baseline_declared:
        raise ValueError("feed baseline evidence changed after promotion preparation")
    evidence["feed_baseline"] = baseline_actual

    baseline = next(item for item in all_assets if item["label"] == "baseline_full_nupkg")
    publish_assets = [dict(item) for item in all_assets if item["label"] != "baseline_full_nupkg"]
    feed = next(item for item in publish_assets if item["label"] == "feed")
    expected_order = [item["name"] for item in publish_assets if item["label"] != "feed"] + [
        FEED_NAME
    ]
    if payload.get("baseline") != baseline or payload.get("assets") != publish_assets:
        raise ValueError("prepared promotion assets changed")
    if payload.get("feed") != feed:
        raise ValueError("prepared promotion feed identity changed")
    if payload.get("upload_order") != expected_order:
        raise ValueError("prepared promotion upload order changed")
    if payload.get("feed_upload_planned_last") is not True or expected_order[-1] != FEED_NAME:
        raise ValueError("feed must be the final upload")
    if payload.get("expected_previous_feed_sha256") != evidence["feed_baseline"]["feed_sha256"]:
        raise ValueError("prepared promotion prior-feed binding changed")
    if payload.get("destination") != evidence["feed_baseline"]["destination"]:
        raise ValueError("prepared promotion production destination changed")
    return payload


def _remote_descriptor(value: object, *, label: str) -> dict[str, Any]:
    raw = _require_mapping(value, field=label)
    try:
        size = int(raw.get("bytes"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}.bytes is invalid") from exc
    if size < 0:
        raise ValueError(f"{label}.bytes is invalid")
    result = {
        "bytes": size,
        "sha256": _require_hex(raw.get("sha256"), 64, field=f"{label}.sha256"),
    }
    if "cache_bypassed" in raw:
        result["cache_bypassed"] = raw.get("cache_bypassed") is True
    if "verified_at" in raw:
        result["verified_at"] = str(raw.get("verified_at") or "")
    if "public_url_origin" in raw:
        result["public_url_origin"] = str(raw.get("public_url_origin") or "").rstrip("/")
    if "cache_control" in raw:
        result["cache_control"] = str(raw.get("cache_control") or "").strip()
    if "verification" in raw:
        proof = dict(_require_mapping(raw["verification"], field=f"{label}.verification"))
        full = proof.get("method") in {"public_full_body_sha256", "provider_full_body_sha256"}
        if (proof.get("method") not in {
            "public_full_body_sha256", "provider_full_body_sha256", "local_sha256_cos_crc64",
            "upload_crc64_local_sha256", "trusted_receipt_head",
        } or proof.get("remote_full_body_sha256_verified") is not full
                or proof.get("body_bytes_downloaded") != (size if full else 0)):
            raise ValueError(f"{label}.verification evidence type is invalid")
        if not full:
            identity = _require_mapping(proof.get("object"), field=f"{label}.verification.object")
            crc = str(identity.get("crc64ecma") or "")
            if (identity.get("bytes") != size or not str(identity.get("etag") or "")
                    or not str(identity.get("last_modified") or "")
                    or not crc.isdecimal() or not 0 <= int(crc) < 2**64
                    or proof.get("sha256_source") not in {"local_file", "trusted_receipt"}):
                raise ValueError(f"{label}.verification object evidence is invalid")
        result["verification"] = proof
    return result


def _remote_key(prefix: str, name: str) -> str:
    clean = str(prefix or "").strip("/")
    if "\\" in clean or any(part in {"", ".", ".."} for part in clean.split("/")):
        if clean:
            raise ValueError("object-store prefix is invalid")
    return f"{clean}/{name}" if clean else name


def _cache_control_tokens(value: object) -> set[str]:
    return {part.strip().lower() for part in str(value or "").split(",") if part.strip()}


def _readback_cache_is_safe(*, name: str, value: object) -> bool:
    tokens = _cache_control_tokens(value)
    if name == FEED_NAME:
        return {"no-cache", "no-store", "max-age=0"}.issubset(tokens)
    return {"public", "max-age=31536000", "immutable"}.issubset(tokens)


def _publication_output_paths(output_path: Path | None) -> tuple[Path, Path]:
    if output_path is None:
        raise ValueError("publication apply requires a new durable receipt output path")
    final = Path(output_path).resolve()
    locked = Path(str(final) + ".locked.json")
    if final.exists() or locked.exists():
        raise ValueError("publication final and locked receipt paths must both be new")
    return final, locked


def _complete_locked_publication(
    receipt: Mapping[str, Any], *, output_path: Path, object_store: ObjectStore,
    lock_key: str, owner: Mapping[str, Any],
) -> dict[str, Any]:
    final_path, locked_path = _publication_output_paths(output_path)
    object_store.assert_lock_owned(lock_key, owner)
    pending = {
        **receipt, "ready": False,
        "promotion_lock": {"remote_key": lock_key, "owner": dict(owner), "release_state": "not_attempted"},
    }
    _write_json(locked_path, pending)
    # Never finally-unlock and never retry a DELETE with an unknown outcome.
    # The locked record cannot authorize downstream canary/floor/finalization.
    object_store.release_lock(lock_key, owner)
    complete = {
        **pending, "ready": True,
        "promotion_lock": {**pending["promotion_lock"], "release_state": "released"},
    }
    _write_json(final_path, complete)
    return complete


def promote_assets(prepared_manifest_path: Path, *, object_store: ObjectStore,
                   prefix: str | None = None, apply: bool = False,
                   confirmation: str | None = None, output_path: Path | None = None,
                   recovery: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Explicitly approved orphan adoption; evidence is a reviewed attestation.

    Terminal records do not prove possession of the original nonce.
    A consumed nonce must never be reset by deleting its marker.
    Operators must independently review the exact command, executor exit record and
    cross-machine exclusive control. No remote lock is replaced or deleted here.
    """
    if recovery is None:
        return _promote_assets(prepared_manifest_path, object_store=object_store,
                               prefix=prefix, apply=apply, confirmation=confirmation,
                               output_path=output_path)
    if (not apply or confirmation != APPLY_CONFIRMATION
            or recovery.get("approval") != "ADOPT ORPHAN LOCK UNDER EXCLUSIVE CONTROL"
            or recovery.get("exclusive_publishers_stopped") is not True):
        raise ValueError("explicit exclusive orphan recovery approval required")
    nonce = recovery.get("owner", {}).get("nonce", "")
    if re.fullmatch(r"[0-9a-f]{32}", str(nonce)) is None:
        raise ValueError("recovery lock nonce invalid")
    terminal = recovery.get("failed_execution", {})
    if (terminal.get("state") != "exited" or terminal.get("exit_code") != 1
            or not all(isinstance(terminal.get(k), str) and terminal[k].strip()
                       for k in ("executor_session", "command", "exit_record"))):
        raise ValueError("reviewed failed execution terminal evidence required")
    record_path = Path(terminal["exit_record"])
    record_sha = _sha256(record_path)
    if (terminal.get("exit_record_sha256") != record_sha
            or terminal.get("failure_stage") != "payload_readback"
            or terminal.get("release_attempted") is not False):
        raise ValueError("failed execution record or pre-release stage mismatch")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if (str(record.get("native_exec_session")) != terminal["executor_session"]
            or record.get("actual_exit_code") != 1
            or record.get("module") != "scripts.release_226_cos"
            or record.get("operation") != terminal["command"]
            or Path(record.get("prepared_manifest", "")).resolve() != Path(prepared_manifest_path).resolve()
            or not terminal.get("output")
            or Path(record.get("output", "")).resolve() != Path(terminal["output"]).resolve()
            or Path(terminal["output"]).exists()
            or Path(str(terminal["output"]) + ".locked.json").exists()
            or record.get("failure_type") != "CosObjectStoreError"
            or record.get("failure_message") != "COS public HEAD verification failed"
            or not any("object_store.readback" in str(frame) for frame in record.get("stack_frames", []))):
        raise ValueError("terminal record conflicts with reviewed failed promotion")
    prepared = load_prepared_manifest(Path(prepared_manifest_path).resolve())
    destination = prepared["destination"]
    target = "prod" if destination["environment"] == "production" else "staging"
    expected_operation = f"promote --target {target} --prefix {destination['prefix']} --apply"
    if record["operation"] != expected_operation:
        raise ValueError("terminal operation differs from recovery destination")
    if recovery.get("prepared_manifest_sha256") != _sha256(Path(prepared_manifest_path)):
        raise ValueError("recovery prepared manifest changed")
    if recovery.get("owner", {}).get("destination") != prepared["destination"]:
        raise ValueError("recovery destination mismatch")
    if not isinstance(recovery.get("existing_assets"), list) or not recovery["existing_assets"]:
        raise ValueError("explicit existing immutable assets required")
    identity = hashlib.sha256(json.dumps(prepared["destination"], sort_keys=True).encode()).hexdigest()
    claim_root = Path.home() / ".costflow-release-recovery"
    claim_root.mkdir(exist_ok=True)
    claim = claim_root / (identity + ".lock")
    # OS-held lock covers preflight, adoption, publication and final release.
    # Files are never unlinked, so waiters cannot lock a different inode.
    with claim.open("a+b") as handle:
        handle.seek(0)
        if not handle.read(1):
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            # Consume before any remote work. A failure needs fresh review;
            # the same nonce must never re-arm an uncertain DELETE, even
            # with a different terminal record. Further recovery is manual.
            consumed = claim.with_name(claim.name + "." + nonce + ".consumed")
            with consumed.open("x", encoding="utf-8") as evidence:
                json.dump(dict(recovery), evidence, sort_keys=True)
                evidence.flush()
                os.fsync(evidence.fileno())
            return _promote_assets(prepared_manifest_path, object_store=object_store,
                                   prefix=prefix, apply=apply, confirmation=confirmation,
                                   output_path=output_path, recovery=recovery)
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _promote_assets(
    prepared_manifest_path: Path,
    *,
    object_store: ObjectStore,
    prefix: str | None = None,
    apply: bool = False,
    confirmation: str | None = None,
    output_path: Path | None = None,
    recovery: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Preflight, hold the channel lock, publish feed last, persist, then release."""

    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = load_prepared_manifest(prepared_path)
    destination = _normalize_destination(
        prepared.get("destination"), label="prepared promotion destination"
    )
    effective_prefix = destination["prefix"] if prefix is None else str(prefix).strip("/")
    _remote_key(effective_prefix, FEED_NAME)
    if effective_prefix != destination["prefix"]:
        raise ValueError("promotion prefix does not match the prepared production destination")
    if apply and confirmation != APPLY_CONFIRMATION:
        raise ValueError(f"promotion apply requires exact confirmation: {APPLY_CONFIRMATION}")
    by_name = {str(item["name"]): dict(item) for item in prepared["assets"]}
    bind_assets = getattr(object_store, "bind_local_assets", None)
    if callable(bind_assets):
        bind_assets(list(by_name.values()), prefix=effective_prefix, release_version=RELEASE_VERSION)
    actions: list[dict[str, Any]] = []
    for name in prepared["upload_order"]:
        item = by_name[name]
        key = _remote_key(effective_prefix, name)
        observed_raw = object_store.inspect(key)
        observed = (
            None
            if observed_raw is None
            else _remote_descriptor(observed_raw, label=f"remote {name}")
        )
        if name == FEED_NAME:
            prior_sha = str(prepared["expected_previous_feed_sha256"])
            if observed is None:
                raise ValueError("remote feed drift: expected the feed-baseline-bound prior feed")
            if observed["sha256"] == item["sha256"] and observed["bytes"] == item["bytes"]:
                action = "skip"
                expected_remote_sha = item["sha256"]
            elif observed["sha256"] == prior_sha:
                action = "upload"
                expected_remote_sha = prior_sha
            else:
                raise ValueError("remote feed drift: same name has an unbound hash")
        elif observed is None:
            action = "upload"
            expected_remote_sha = None
        elif observed["sha256"] == item["sha256"] and observed["bytes"] == item["bytes"]:
            action = "skip"
            expected_remote_sha = item["sha256"]
        else:
            raise ValueError(f"remote asset drift: {name} has a different hash or size")
        actions.append(
            {
                "name": name,
                "remote_key": key,
                "action": action,
                "expected_remote_sha256": expected_remote_sha,
                "target_bytes": item["bytes"],
                "target_sha256": item["sha256"],
            }
        )

    feed_action = actions[-1]
    if feed_action["name"] != FEED_NAME:
        raise ValueError("feed must be the final promotion action")
    if feed_action["action"] == "skip" and any(item["action"] == "upload" for item in actions[:-1]):
        raise ValueError("remote feed drift: target feed exists before all target assets")
    plan = {
        "schema": "costflow.product_recovery_promotion_plan.v1",
        "ready": True,
        "mode": "apply" if apply else "dry-run",
        "release_version": RELEASE_VERSION,
        "binding": dict(prepared["binding"]),
        "asset_set_sha256": prepared["asset_set_sha256"],
        "destination": destination,
        "prepared_manifest": _file_descriptor(prepared_path),
        "actions": actions,
        "feed_upload_planned_last": True,
        "remote_writes": False,
    }
    if not apply:
        if output_path is not None:
            _write_json(output_path, plan)
        return plan

    final_path, _locked_path = _publication_output_paths(output_path)
    lock_key = _remote_key(effective_prefix, PROMOTION_LOCK_NAME)
    owner = {
        "schema": "costflow.release_promotion_lock.v1",
        "nonce": uuid.uuid4().hex,
        "binding": dict(prepared["binding"]),
        "prepared_manifest_sha256": plan["prepared_manifest"]["sha256"],
        "destination": destination,
        "previous_feed_sha256": prepared["expected_previous_feed_sha256"],
        "target_feed_sha256": by_name[FEED_NAME]["sha256"],
    }
    if recovery is None:
        object_store.acquire_lock(lock_key, owner)
    else:
        prior_owner = dict(recovery["owner"])
        if any(prior_owner.get(k) != v for k, v in owner.items() if k != "nonce"):
            raise ValueError("orphan lock differs from prepared promotion")
        if feed_action["expected_remote_sha256"] != owner["previous_feed_sha256"]:
            raise ValueError("recovery requires unchanged prior feed")
        existing = [a["name"] for a in actions[:-1] if a["action"] == "skip"]
        if existing != recovery["existing_assets"]:
            raise ValueError("recovery asset presence changed")
        owner = prior_owner
        object_store.adopt_orphan_lock(
            lock_key, owner, expected_body_sha256=recovery["lock_body_sha256"])
    # No finally-unlock: an interrupted write or failed readback is uncertain.
    object_store.assert_lock_owned(lock_key, owner)
    current_feed = object_store.inspect(str(feed_action["remote_key"]))
    if current_feed is None or current_feed.get("sha256") != feed_action["expected_remote_sha256"]:
        raise ValueError("remote feed drift after acquiring promotion lock")
    readbacks: list[dict[str, Any]] = []
    write_order: list[str] = []
    for action in actions:
        name = str(action["name"])
        key = str(action["remote_key"])
        item = by_name[name]
        object_store.assert_lock_owned(lock_key, owner)
        if name == FEED_NAME:
            current = object_store.inspect(key)
            if current is None or current.get("sha256") != action["expected_remote_sha256"]:
                raise ValueError("remote feed drift while holding promotion lock")
        if action["action"] == "upload":
            object_store.upload_if_unchanged(
                Path(item["path"]),
                key,
                expected_remote_sha256=action["expected_remote_sha256"],
            )
            write_order.append(key)
        observed = _remote_descriptor(
            object_store.readback(key, cache_bypass=True),
            label=f"remote readback {name}",
        )
        if observed["bytes"] != item["bytes"] or observed["sha256"] != item["sha256"]:
            raise ValueError(f"remote readback drift after promotion: {name}")
        if observed.get("cache_bypassed") is not True or not observed.get("verified_at"):
            raise ValueError(f"remote readback is not no-cache verified: {name}")
        if observed.get("public_url_origin") != _public_origin(destination):
            raise ValueError(f"remote readback did not use the prepared public origin: {name}")
        if not _readback_cache_is_safe(name=name, value=observed.get("cache_control")):
            raise ValueError(f"remote readback cache policy is unsafe: {name}")
        readbacks.append(
            {
                "name": name,
                "remote_key": key,
                "bytes": observed["bytes"],
                "sha256": observed["sha256"],
                "cache_bypassed": True,
                "public_url_origin": observed["public_url_origin"],
                "cache_control": observed["cache_control"],
                "verified_at": observed["verified_at"],
                **({"verification": observed["verification"]} if "verification" in observed else {}),
            }
        )
    if write_order and write_order[-1] != actions[-1]["remote_key"]:
        raise ValueError("feed was not the final remote write")
    feed = readbacks[-1]
    receipt = {
        "schema": FEED_READBACK_SCHEMA,
        "ready": True,
        "release_version": RELEASE_VERSION,
        "binding": dict(prepared["binding"]),
        "asset_set_sha256": prepared["asset_set_sha256"],
        "destination": destination,
        "public_url_origin": _public_origin(destination),
        "cache_control": {
            "feed": "no-cache, no-store, max-age=0",
            "versioned_assets": "public, max-age=31536000, immutable",
        },
        "prepared_manifest": _file_descriptor(prepared_path),
        "remote_writes": bool(write_order),
        "write_order": write_order,
        "upload_order": list(prepared["upload_order"]),
        "feed_published_last": not write_order or write_order[-1] == feed["remote_key"],
        "feed_readback": {
            "release_version": RELEASE_VERSION,
            "remote_key": feed["remote_key"],
            "bytes": feed["bytes"],
            "sha256": feed["sha256"],
            "cache_bypassed": True,
            "public_url_origin": feed["public_url_origin"],
            "cache_control": feed["cache_control"],
            "download_ready": True,
            "verified_at": feed["verified_at"],
            **({"verification": feed["verification"]} if "verification" in feed else {}),
        },
        "asset_readbacks": readbacks,
    }
    return _complete_locked_publication(
        receipt, output_path=final_path, object_store=object_store,
        lock_key=lock_key, owner=owner,
    )


def restore_previous_feed(
    prepared_manifest_path: Path,
    *,
    object_store: ObjectStore,
    prefix: str | None = None,
    apply: bool = False,
    confirmation: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Restore only the bound prior feed under the same publication lock.

    This does not roll back server images or the minimum client version.
    An interrupted publication must be resolved explicitly before acquiring
    this lock; this entry never steals or expires an existing lock.
    """
    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = load_prepared_manifest(prepared_path)
    destination = _normalize_destination(prepared["destination"], label="feed restore destination")
    effective_prefix = destination["prefix"] if prefix is None else str(prefix).strip("/")
    if effective_prefix != destination["prefix"]:
        raise ValueError("feed restore prefix does not match the prepared destination")
    if apply and confirmation != RESTORE_CONFIRMATION:
        raise ValueError(f"feed restore requires exact confirmation: {RESTORE_CONFIRMATION}")
    prior = dict(prepared["signed_build"]["previous_feed"])
    candidate_feed = dict(prepared["feed"])
    baseline = dict(prepared["evidence"]["feed_baseline"]["baseline_full_nupkg"])
    bind_baseline = getattr(object_store, "bind_local_asset", None)
    if callable(bind_baseline):
        local_baseline = prepared["baseline"]
        bind_baseline(
            baseline["remote_key"], path=Path(local_baseline["path"]),
            sha256=local_baseline["sha256"], size=local_baseline["bytes"],
            release_version=PREVIOUS_VERSION,
        )
    feed_key = _remote_key(effective_prefix, FEED_NAME)
    lock_key = _remote_key(effective_prefix, PROMOTION_LOCK_NAME)
    prepared_descriptor = _file_descriptor(prepared_path)
    owner = {
        "schema": "costflow.release_promotion_lock.v1",
        "operation": "restore_previous_feed",
        "nonce": uuid.uuid4().hex,
        "binding": dict(prepared["binding"]),
        "prepared_manifest_sha256": prepared_descriptor["sha256"],
        "destination": destination,
        "previous_feed_sha256": candidate_feed["sha256"],
        "target_feed_sha256": prior["sha256"],
    }
    if apply:
        final_path, _locked_path = _publication_output_paths(output_path)
        object_store.acquire_lock(lock_key, owner)
        object_store.assert_lock_owned(lock_key, owner)
    current_raw = object_store.inspect(feed_key)
    if current_raw is None:
        raise ValueError("feed restore drift: current feed is missing")
    current = _remote_descriptor(current_raw, label="feed restore current feed")
    observed_identity = (current["bytes"], current["sha256"])
    if observed_identity == (prior["bytes"], prior["sha256"]):
        action = "skip"
    elif observed_identity == (candidate_feed["bytes"], candidate_feed["sha256"]):
        action = "restore"
    else:
        raise ValueError("feed restore drift: current feed is not bound to this release")

    def verified_readback(key: str, expected: Mapping[str, Any], label: str) -> dict[str, Any]:
        observed = _remote_descriptor(
            object_store.readback(key, cache_bypass=True), label=f"feed restore {label}"
        )
        if (observed["bytes"], observed["sha256"]) != (expected["bytes"], expected["sha256"]):
            raise ValueError(f"feed restore {label} drift")
        if (
            observed.get("cache_bypassed") is not True
            or not observed.get("verified_at")
            or observed.get("public_url_origin") != _public_origin(destination)
            or not _readback_cache_is_safe(
                name=key.rsplit("/", 1)[-1], value=observed.get("cache_control")
            )
        ):
            raise ValueError(f"feed restore {label} public readback is not verified")
        return {"remote_key": key, **observed}

    # Never restore a feed pointing at an absent or changed rollback package.
    baseline_readback = verified_readback(baseline["remote_key"], baseline, "baseline")
    receipt = {
        "schema": "costflow.product_recovery_feed_restore.v1",
        "ready": False,
        "mode": "apply" if apply else "dry-run",
        "scope": "feed_only",
        "release_version": RELEASE_VERSION,
        "restored_version": PREVIOUS_VERSION,
        "binding": dict(prepared["binding"]),
        "destination": destination,
        "prepared_manifest": prepared_descriptor,
        "action": action,
        "remote_writes": False,
        "baseline_readback": baseline_readback,
    }
    if not apply:
        if output_path is not None:
            _write_json(output_path, receipt)
        return receipt
    object_store.assert_lock_owned(lock_key, owner)
    if action == "restore":
        object_store.upload_if_unchanged(
            Path(prior["path"]), feed_key,
            expected_remote_sha256=candidate_feed["sha256"],
        )
        receipt["remote_writes"] = True
    receipt["feed_readback"] = verified_readback(feed_key, prior, "feed")
    return _complete_locked_publication(
        receipt, output_path=final_path, object_store=object_store,
        lock_key=lock_key, owner=owner,
    )


def _validate_common_receipt(
    path: Path,
    *,
    label: str,
    schema: str,
    prepared: Mapping[str, Any],
) -> tuple[Path, dict[str, Any]]:
    resolved, payload = _load_json(path, label=label)
    if payload.get("schema") != schema or payload.get("ready") is not True:
        raise ValueError(f"{label} is not a ready {schema} receipt")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"{label} release_version must equal {RELEASE_VERSION}")
    if _normalize_binding(payload.get("binding"), label=label) != prepared["binding"]:
        raise ValueError(f"{label} release binding mismatch")
    if payload.get("asset_set_sha256") != prepared["asset_set_sha256"]:
        raise ValueError(f"{label} asset-set binding mismatch")
    return resolved, payload


def _validate_feed_readback(
    path: Path, *, prepared_path: Path, prepared: Mapping[str, Any]
) -> dict[str, Any]:
    resolved, payload = _validate_common_receipt(
        path,
        label="feed readback",
        schema=FEED_READBACK_SCHEMA,
        prepared=prepared,
    )
    lock = _require_mapping(payload.get("promotion_lock"), field="feed promotion lock")
    if lock.get("release_state") != "released":
        raise ValueError("feed promotion lock release is not confirmed")
    if payload.get("prepared_manifest") != _file_descriptor(prepared_path):
        raise ValueError("feed readback prepared-manifest binding mismatch")
    destination = _normalize_destination(
        payload.get("destination"), label="feed readback destination"
    )
    if destination != prepared["destination"]:
        raise ValueError("feed readback production destination mismatch")
    if payload.get("feed_published_last") is not True:
        raise ValueError("feed readback does not prove feed-last promotion")
    if payload.get("upload_order") != prepared["upload_order"]:
        raise ValueError("feed readback upload order mismatch")
    rows = payload.get("asset_readbacks")
    if not isinstance(rows, list) or len(rows) != len(prepared["assets"]):
        raise ValueError("feed readback asset matrix is incomplete")
    expected_by_name = {item["name"]: item for item in prepared["assets"]}
    if [row.get("name") for row in rows if isinstance(row, Mapping)] != prepared["upload_order"]:
        raise ValueError("feed readback asset order mismatch")
    for raw in rows:
        row = _require_mapping(raw, field="asset readback")
        name = str(row.get("name") or "")
        expected = expected_by_name.get(name)
        if expected is None:
            raise ValueError("feed readback contains an unknown asset")
        if row.get("bytes") != expected["bytes"] or row.get("sha256") != expected["sha256"]:
            raise ValueError(f"feed readback asset drift: {name}")
        if row.get("remote_key") != _remote_key(destination["prefix"], name):
            raise ValueError(f"feed readback remote key drift: {name}")
        if row.get("cache_bypassed") is not True or not str(row.get("verified_at") or ""):
            raise ValueError(f"feed readback is not no-cache verified: {name}")
        if row.get("public_url_origin") != _public_origin(destination):
            raise ValueError(f"feed readback public origin mismatch: {name}")
        if not _readback_cache_is_safe(name=name, value=row.get("cache_control")):
            raise ValueError(f"feed readback cache policy is unsafe: {name}")
        if "verification" in row:
            proof = _remote_descriptor(row, label=f"asset verification {name}")["verification"]
            if name != FEED_NAME:
                identity = _require_mapping(proof.get("object"), field="asset object verification")
                if (identity.get("remote_key") != row["remote_key"]
                        or identity.get("release_version") != RELEASE_VERSION
                        or any(identity.get(field) != destination[field] for field in ("bucket", "region", "environment"))):
                    raise ValueError(f"feed readback object verification differs: {name}")
            elif proof.get("remote_full_body_sha256_verified") is not True:
                raise ValueError("feed must retain its full content verification")
    feed = _require_mapping(payload.get("feed_readback"), field="feed_readback")
    expected_feed = prepared["feed"]
    if (
        feed.get("release_version") != RELEASE_VERSION
        or feed.get("bytes") != expected_feed["bytes"]
        or feed.get("sha256") != expected_feed["sha256"]
        or feed.get("cache_bypassed") is not True
        or feed.get("remote_key") != _remote_key(destination["prefix"], FEED_NAME)
        or feed.get("public_url_origin") != _public_origin(destination)
        or not _readback_cache_is_safe(name=FEED_NAME, value=feed.get("cache_control"))
        or feed.get("download_ready") is not True
        or not str(feed.get("verified_at") or "")
    ):
        raise ValueError("feed readback identity mismatch")
    return {**_file_descriptor(resolved), "schema": FEED_READBACK_SCHEMA}


def _validate_floor(
    path: Path,
    *,
    prepared: Mapping[str, Any],
    canary_path: Path,
) -> dict[str, Any]:
    resolved, payload = _validate_common_receipt(
        path,
        label="minimum-client floor",
        schema="costflow.product_recovery_floor.v1",
        prepared=prepared,
    )
    if payload.get("mode") == "retained_compatible_floor":
        # An image-only compatible patch can retain the floor without pretending
        # that the application image was retained or restarting it a second time.
        deploy = prepared["evidence"]["deploy"]
        _path, deployed = _load_json(Path(deploy["path"]), label="image deployment")
        image = str(deployed.get("installed_image") or "")
        expected = {
            "before": "2.4.0", "requested": "2.4.0",
            "remote_env_readback": "2.4.0", "business_api_readback": "2.4.0",
            "remote_writes": False, "service_restart_readback": False,
            "verified_after_canary": True,
            "feed_sha256": prepared["feed"]["sha256"],
            "deployment_evidence": deploy,
            "post_promotion_canary": _file_descriptor(canary_path),
            "server_image": image,
        }
        if (
            deployed.get("mode") != "image_only_deployment"
            or deployed.get("remote_writes") is not True
            or deployed.get("min_client_version_before") != "2.4.0"
            or deployed.get("min_client_version") != "2.4.0"
            or deployed.get("migration_changed") is not False
            or re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None
            or any(payload.get(field) != value for field, value in expected.items())
        ):
            raise ValueError("retained compatible floor after image deployment is incomplete or drifted")
        return {**_file_descriptor(resolved), "schema": payload["schema"]}
    if payload.get("mode") == "retained_compatible_server":
        # A desktop-only patch need not restart or raise the compatible server's
        # floor. Bind this exception to its independently retained-server proof.
        deploy = prepared["evidence"]["deploy"]
        _path, retained = _load_json(Path(deploy["path"]), label="retained server")
        expected = {
            "before": "2.4.0",
            "requested": "2.4.0",
            "remote_env_readback": "2.4.0",
            "business_api_readback": "2.4.0",
            "remote_writes": False,
            "service_restart_readback": False,
            "verified_after_canary": True,
            "feed_sha256": prepared["feed"]["sha256"],
            "retained_server_evidence": deploy,
            "post_promotion_canary": _file_descriptor(canary_path),
        }
        if (
            retained.get("mode") != "retained_compatible_server"
            or retained.get("server_contract_unchanged") is not True
            or retained.get("remote_writes") is not False
            or retained.get("min_client_version") != "2.4.0"
            or any(payload.get(field) != value for field, value in expected.items())
        ):
            raise ValueError("retained minimum-client floor evidence is incomplete or drifted")
        return {**_file_descriptor(resolved), "schema": payload["schema"]}
    expected = {
        "before": PREVIOUS_VERSION,
        "requested": RELEASE_VERSION,
        "remote_env_readback": RELEASE_VERSION,
        "business_api_readback": RELEASE_VERSION,
        "changed_after_feed_readback": True,
        "service_restart_readback": True,
        "feed_sha256": prepared["feed"]["sha256"],
    }
    if any(payload.get(field) != value for field, value in expected.items()):
        raise ValueError("minimum-client floor readback is incomplete or drifted")
    if payload.get("changed_after_canary") is not True:
        raise ValueError("minimum-client floor was not changed after the update canary")
    if payload.get("post_promotion_canary") != _file_descriptor(canary_path):
        raise ValueError("minimum-client floor canary binding is incomplete or drifted")
    return {**_file_descriptor(resolved), "schema": payload["schema"]}


def _validate_canary(path: Path, *, prepared: Mapping[str, Any]) -> dict[str, Any]:
    resolved, payload = _validate_common_receipt(
        path,
        label="post-promotion update canary",
        schema=CANARY_SCHEMA,
        prepared=prepared,
    )
    expected_package_hashes = {
        item["sha256"]
        for item in prepared["assets"]
        if item["label"] in {"full_nupkg", "delta_nupkg"}
    }
    downloaded_package_sha256 = _require_hex(
        payload.get("downloaded_package_sha256"),
        64,
        field="post-promotion update canary.downloaded_package_sha256",
    )
    if (
        payload.get("terminal_status") != "passed"
        or payload.get("previous_release_version") != PREVIOUS_VERSION
        or payload.get("installed_release_version") != RELEASE_VERSION
        or payload.get("feed_sha256") != prepared["feed"]["sha256"]
        or downloaded_package_sha256 not in expected_package_hashes
        or payload.get("update_applied") is not True
        or payload.get("self_test_ok") is not True
        or payload.get("second_launch_ok") is not True
        or payload.get("cache_bypassed") is not True
        or not str(payload.get("verified_at") or "").strip()
    ):
        raise ValueError("post-promotion update canary is incomplete or drifted")
    try:
        from scripts.release_226_canary import validate_shipping_canary_receipt
    except ImportError:  # Direct script execution; avoid a top-level import cycle.
        from release_226_canary import validate_shipping_canary_receipt

    validate_shipping_canary_receipt(payload, prepared=prepared)
    return {
        **_file_descriptor(resolved),
        "schema": CANARY_SCHEMA,
        "previous_release_version": PREVIOUS_VERSION,
        "installed_release_version": RELEASE_VERSION,
        "feed_sha256": prepared["feed"]["sha256"],
        "downloaded_package_sha256": downloaded_package_sha256,
    }


def _validate_main(path: Path, *, prepared: Mapping[str, Any]) -> dict[str, Any]:
    resolved, payload = _validate_common_receipt(
        path,
        label="main readback",
        schema="costflow.product_recovery_main.v1",
        prepared=prepared,
    )
    before = _require_hex(payload.get("before_commit"), 40, field="main.before_commit")
    target = _require_hex(payload.get("commit"), 40, field="main.commit")
    if (
        payload.get("ref") != "refs/heads/main"
        or target != prepared["binding"]["commit"]
        or payload.get("fast_forward") is not True
        or payload.get("ancestor_verified") is not True
    ):
        raise ValueError("main readback does not prove a fast-forward to exact H")
    return {
        **_file_descriptor(resolved),
        "schema": payload["schema"],
        "before_commit": before,
        "commit": target,
    }


def _validate_tag(path: Path, *, prepared: Mapping[str, Any]) -> dict[str, Any]:
    resolved, payload = _validate_common_receipt(
        path,
        label="annotated tag readback",
        schema="costflow.product_recovery_tag.v1",
        prepared=prepared,
    )
    target = _require_hex(payload.get("target_commit"), 40, field="tag.target_commit")
    if (
        payload.get("name") != f"v{RELEASE_VERSION}"
        or target != prepared["binding"]["commit"]
        or payload.get("object_type") != "tag"
        or payload.get("annotated") is not True
    ):
        raise ValueError("tag readback is not the exact annotated release tag")
    return {
        **_file_descriptor(resolved),
        "schema": payload["schema"],
        "name": payload["name"],
        "target_commit": target,
    }


def _validate_github_release(path: Path, *, prepared: Mapping[str, Any]) -> dict[str, Any]:
    resolved, payload = _validate_common_receipt(
        path,
        label="GitHub Release readback",
        schema="costflow.product_recovery_github_release.v1",
        prepared=prepared,
    )
    if (
        payload.get("tag") != f"v{RELEASE_VERSION}"
        or _require_hex(payload.get("target_commit"), 40, field="github_release.target_commit")
        != prepared["binding"]["commit"]
        or payload.get("draft") is not False
        or payload.get("prerelease") is not False
        or payload.get("immutable") is not True
    ):
        raise ValueError("GitHub Release identity is incomplete or mutable")
    expected = [
        {"name": item["name"], "bytes": item["bytes"], "sha256": item["sha256"]}
        for item in prepared["assets"]
        if item["label"] != "feed"
    ]
    if payload.get("assets") != expected:
        raise ValueError("GitHub Release asset hashes drifted")
    return {**_file_descriptor(resolved), "schema": payload["schema"], "tag": payload["tag"]}


def finalize_release(
    *,
    prepared_manifest_path: Path,
    feed_readback_path: Path,
    floor_path: Path,
    canary_path: Path,
    main_path: Path,
    tag_path: Path,
    github_release_path: Path,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Validate the complete post-promotion release readback matrix."""

    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = load_prepared_manifest(prepared_path)
    evidence = {
        "prepared": {**_file_descriptor(prepared_path), "schema": PROMOTION_SCHEMA},
        "feed": _validate_feed_readback(
            feed_readback_path,
            prepared_path=prepared_path,
            prepared=prepared,
        ),
        "canary": _validate_canary(canary_path, prepared=prepared),
        "floor": _validate_floor(
            floor_path,
            prepared=prepared,
            canary_path=canary_path,
        ),
        "main": _validate_main(main_path, prepared=prepared),
        "tag": _validate_tag(tag_path, prepared=prepared),
        "github_release": _validate_github_release(github_release_path, prepared=prepared),
    }
    receipt = {
        "schema": RELEASE_SCHEMA,
        "stage": "finalized",
        "terminal_status": "validated",
        "ready": True,
        "release_version": RELEASE_VERSION,
        "binding": dict(prepared["binding"]),
        "asset_set_sha256": prepared["asset_set_sha256"],
        "feed_sha256": prepared["feed"]["sha256"],
        "full_gate": dict(prepared["signed_build"]["full_gate"]),
        "main_ref": "refs/heads/main",
        "annotated_tag": f"v{RELEASE_VERSION}",
        "evidence": evidence,
        "remote_writes": False,
    }
    if output_path is not None:
        _write_json(output_path, receipt)
    return receipt


def terminal_release(
    *,
    finalized_path: Path,
    prepared_manifest_path: Path,
    feed_readback_path: Path,
    floor_path: Path,
    canary_path: Path,
    main_path: Path,
    tag_path: Path,
    github_release_path: Path,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Independently revalidate a finalized receipt and every source receipt."""

    finalized_resolved, finalized = _load_json(finalized_path, label="finalized release receipt")
    expected = finalize_release(
        prepared_manifest_path=prepared_manifest_path,
        feed_readback_path=feed_readback_path,
        floor_path=floor_path,
        canary_path=canary_path,
        main_path=main_path,
        tag_path=tag_path,
        github_release_path=github_release_path,
    )
    if finalized != expected:
        raise ValueError("finalized release receipt changed or does not match current readbacks")
    terminal = {
        **expected,
        "stage": "terminal",
        "terminal_status": "passed",
        "finalized_receipt": _file_descriptor(finalized_resolved),
    }
    if output_path is not None:
        _write_json(output_path, terminal)
    return terminal


def _add_finalize_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--prepared-manifest", type=Path, required=True)
    parser.add_argument("--feed-readback", type=Path, required=True)
    parser.add_argument("--canary", type=Path, required=True)
    parser.add_argument("--floor", type=Path, required=True)
    parser.add_argument("--main-readback", type=Path, required=True)
    parser.add_argument("--tag-readback", type=Path, required=True)
    parser.add_argument("--github-release-readback", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)


def main(argv: list[str] | None = None, *, object_store: ObjectStore | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    prepare = commands.add_parser("prepare")
    prepare.add_argument("--signed-build", type=Path, required=True)
    prepare.add_argument("--deploy", type=Path, required=True)
    prepare.add_argument("--smoke", type=Path, required=True)
    prepare.add_argument("--feed-baseline", type=Path, required=True)
    prepare.add_argument("--json-out", type=Path, required=True)

    promote = commands.add_parser("promote")
    promote.add_argument("--prepared-manifest", type=Path, required=True)
    promote.add_argument("--prefix")
    promote.add_argument("--apply", action="store_true")
    promote.add_argument("--confirm")
    promote.add_argument("--json-out", type=Path, required=True)

    finalize = commands.add_parser("finalize")
    _add_finalize_arguments(finalize)

    terminal = commands.add_parser("terminal")
    terminal.add_argument("--finalized", type=Path, required=True)
    _add_finalize_arguments(terminal)

    args = parser.parse_args(argv)
    if args.command == "prepare":
        prepare_promotion(
            signed_build_path=args.signed_build,
            deploy_path=args.deploy,
            smoke_path=args.smoke,
            feed_baseline_path=args.feed_baseline,
            output_path=args.json_out,
        )
    elif args.command == "promote":
        if object_store is None:
            raise ValueError(
                "promotion requires an injected conditional ObjectStore; no implicit network adapter exists"
            )
        promote_assets(
            args.prepared_manifest,
            object_store=object_store,
            prefix=args.prefix,
            apply=args.apply,
            confirmation=args.confirm,
            output_path=args.json_out,
        )
    elif args.command == "finalize":
        finalize_release(
            prepared_manifest_path=args.prepared_manifest,
            feed_readback_path=args.feed_readback,
            floor_path=args.floor,
            canary_path=args.canary,
            main_path=args.main_readback,
            tag_path=args.tag_readback,
            github_release_path=args.github_release_readback,
            output_path=args.json_out,
        )
    else:
        terminal_release(
            finalized_path=args.finalized,
            prepared_manifest_path=args.prepared_manifest,
            feed_readback_path=args.feed_readback,
            floor_path=args.floor,
            canary_path=args.canary,
            main_path=args.main_readback,
            tag_path=args.tag_readback,
            github_release_path=args.github_release_readback,
            output_path=args.json_out,
        )
    print(args.json_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
