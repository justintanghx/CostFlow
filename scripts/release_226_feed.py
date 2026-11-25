#!/usr/bin/env python3
"""Build the immutable 2.4.6 feed from a verified 2.4.5 public baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

RELEASE_VERSION = "2.4.6"
PREVIOUS_VERSION = "2.4.5"
_HEX40 = re.compile(r"[0-9a-fA-F]{40}\Z")
_HEX64 = re.compile(r"[0-9a-fA-F]{64}\Z")
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_SEMVER = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)\Z")


def _digest(path: Path, algorithm: str) -> str:
    hasher = hashlib.new(algorithm)
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def _load_feed(path: Path, *, label: str) -> list[dict[str, Any]]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"{label} is missing")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is unreadable") from exc
    rows = payload.get("Assets") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{label} has no assets")
    normalized = [_validate_asset(row, label=f"{label} Assets[{index}]") for index, row in enumerate(rows)]
    names = [row["FileName"] for row in normalized]
    identities = [(row["Version"], row["Type"]) for row in normalized]
    if len(names) != len(set(names)) or len(identities) != len(set(identities)):
        raise ValueError(f"{label} contains duplicate assets")
    return normalized


def _validate_asset(value: object, *, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object")
    row = dict(value)
    name = str(row.get("FileName") or "")
    version = str(row.get("Version") or "")
    package_type = str(row.get("Type") or "")
    sha1 = str(row.get("SHA1") or "")
    sha256 = str(row.get("SHA256") or "")
    size = row.get("Size")
    if (
        row.get("PackageId") != "CostFlow"
        or _SEMVER.fullmatch(version) is None
        or package_type not in {"Full", "Delta"}
        or _SAFE_NAME.fullmatch(name) is None
        or Path(name).name != name
        or _HEX40.fullmatch(sha1) is None
        or _HEX64.fullmatch(sha256) is None
        or type(size) is not int
        or size <= 0
    ):
        raise ValueError(f"{label} is invalid")
    return {
        **row,
        "FileName": name,
        "Version": version,
        "Type": package_type,
        "SHA1": sha1.upper(),
        "SHA256": sha256.upper(),
        "Size": size,
    }


def _version_key(value: str) -> tuple[int, int, int]:
    matched = _SEMVER.fullmatch(value)
    if matched is None:
        raise ValueError("feed version is invalid")
    return tuple(int(part) for part in matched.groups())  # type: ignore[return-value]


def _local_identity(path: Path) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file() or resolved.stat().st_size <= 0:
        raise ValueError(f"release package is missing: {resolved}")
    return {
        "path": resolved,
        "Size": resolved.stat().st_size,
        "SHA1": _digest(resolved, "sha1").upper(),  # noqa: S324 - Velopack compatibility field
        "SHA256": _digest(resolved, "sha256").upper(),
    }


def _require_matching_row(
    rows: list[dict[str, Any]],
    *,
    version: str,
    package_type: str,
    local: Mapping[str, Any],
    expected_name: str | None = None,
) -> dict[str, Any]:
    matches = [row for row in rows if row["Version"] == version and row["Type"] == package_type]
    if len(matches) != 1:
        raise ValueError(f"feed must contain one {version} {package_type} asset")
    row = matches[0]
    if expected_name is not None and row["FileName"] != expected_name:
        raise ValueError(f"generated {package_type} package name mismatch")
    if any(row[field] != local[field] for field in ("Size", "SHA1", "SHA256")):
        raise ValueError(f"{version} {package_type} package bytes do not match the feed")
    return row


def validate_release_baseline(
    *, previous_feed_path: Path, baseline_full_nupkg_path: Path,
    previous_version: str = PREVIOUS_VERSION,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate the prior public feed before generating or signing release bytes."""
    previous = _load_feed(previous_feed_path, label="previous public feed")
    if max(_version_key(row["Version"]) for row in previous) != _version_key(previous_version):
        raise ValueError(f"previous public feed latest version must equal {previous_version}")
    baseline = _local_identity(baseline_full_nupkg_path)
    _require_matching_row(
        previous, version=previous_version, package_type="Full", local=baseline
    )
    return previous, baseline


def first_bundled_business_edition(full: Path, baseline: Path) -> bool:
    """Older clients need the initial database once and cannot patch multi-GB packages reliably."""
    member = "lib/app/_internal/costflow/assets/business.sqlite"
    with zipfile.ZipFile(full) as archive:
        if member not in archive.namelist():
            return False
    with zipfile.ZipFile(baseline) as archive:
        return member not in archive.namelist()


def prepare_release_feed(
    *,
    previous_feed_path: Path,
    generated_feed_path: Path,
    baseline_full_nupkg_path: Path,
    full_nupkg_path: Path,
    delta_nupkg_path: Path,
    release_version: str = RELEASE_VERSION,
    previous_version: str = PREVIOUS_VERSION,
) -> dict[str, Path]:
    """Preserve history and content-address only the newly generated packages."""

    if _version_key(release_version) <= _version_key(previous_version):
        raise ValueError("release version must be newer than the previous version")
    previous, baseline = validate_release_baseline(
        previous_feed_path=previous_feed_path,
        baseline_full_nupkg_path=baseline_full_nupkg_path,
        previous_version=previous_version,
    )
    generated = _load_feed(generated_feed_path, label="generated feed")
    full = _local_identity(full_nupkg_path)
    delta = _local_identity(delta_nupkg_path)
    _require_matching_row(
        generated,
        version=previous_version,
        package_type="Full",
        local=baseline,
        expected_name=Path(baseline_full_nupkg_path).name,
    )
    current_full = _require_matching_row(
        generated,
        version=release_version,
        package_type="Full",
        local=full,
        expected_name=Path(full_nupkg_path).name,
    )
    from costflow.services.package_content import package_content_digest

    current_full["ContentDigest"] = package_content_digest(full_nupkg_path)
    current_delta = _require_matching_row(
        generated,
        version=release_version,
        package_type="Delta",
        local=delta,
        expected_name=Path(delta_nupkg_path).name,
    )
    if any(row["Version"] not in {previous_version, release_version} for row in generated):
        raise ValueError("generated feed contains an unexpected version")

    full_target = full["path"].with_name(
        f"CostFlow-{release_version}-{str(full['SHA256']).lower()[:12]}-full.nupkg"
    )
    delta_target = delta["path"].with_name(
        f"CostFlow-{release_version}-{str(delta['SHA256']).lower()[:12]}-delta.nupkg"
    )
    for target in (full_target, delta_target):
        if target.exists():
            raise ValueError(f"content-addressed release target already exists: {target}")
    next_feed = Path(generated_feed_path).resolve().with_name("releases.win.next.json")
    if next_feed.exists():
        raise ValueError("next release feed staging path already exists")
    merged = [{**current_full, "FileName": full_target.name}]
    if not first_bundled_business_edition(full["path"], baseline["path"]):
        merged.append({**current_delta, "FileName": delta_target.name})
    merged.extend(previous)
    with next_feed.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump({"Assets": merged}, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    full["path"].rename(full_target)
    delta["path"].rename(delta_target)
    next_feed.replace(Path(generated_feed_path).resolve())
    return {
        "feed": Path(generated_feed_path).resolve(),
        "full": full_target,
        "delta": delta_target,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate-baseline-only", action="store_true")
    parser.add_argument("--release-version", default=RELEASE_VERSION)
    parser.add_argument("--previous-version", default=PREVIOUS_VERSION)
    parser.add_argument("--previous-feed", type=Path, required=True)
    parser.add_argument("--generated-feed", type=Path)
    parser.add_argument("--baseline-full-nupkg", type=Path, required=True)
    parser.add_argument("--full-nupkg", type=Path)
    parser.add_argument("--delta-nupkg", type=Path)
    args = parser.parse_args(argv)
    if _version_key(args.release_version) <= _version_key(args.previous_version):
        raise ValueError("release version must be newer than the previous version")
    if args.validate_baseline_only:
        validate_release_baseline(
            previous_feed_path=args.previous_feed,
            baseline_full_nupkg_path=args.baseline_full_nupkg,
            previous_version=args.previous_version,
        )
        print("RELEASE_BASELINE_OK")
        return 0
    if any(value is None for value in (args.generated_feed, args.full_nupkg, args.delta_nupkg)):
        parser.error("feed preparation requires --generated-feed, --full-nupkg and --delta-nupkg")
    result = prepare_release_feed(
        previous_feed_path=args.previous_feed,
        generated_feed_path=args.generated_feed,
        baseline_full_nupkg_path=args.baseline_full_nupkg,
        full_nupkg_path=args.full_nupkg,
        delta_nupkg_path=args.delta_nupkg,
        release_version=args.release_version,
        previous_version=args.previous_version,
    )
    print(result["feed"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
