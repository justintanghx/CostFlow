#!/usr/bin/env python3
"""Build the immutable 2.4.6 feed from a verified 2.4.5 public baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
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


class FeedReadbackError(ValueError):
    """Preserve a fixed readback predicate code for sanitized callers."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _digest(path: Path, algorithm: str) -> str:
    hasher = hashlib.new(algorithm)
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def _load_feed(path: Path, *, label: str, preserve_rows: bool = False,
               package_id: str = "CostFlow") -> list[dict[str, Any]]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise FeedReadbackError(f"{label} is missing", "FEED_FILE_MISSING")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FeedReadbackError(f"{label} is unreadable", "FEED_FILE_UNREADABLE") from exc
    rows = payload.get("Assets") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise FeedReadbackError(f"{label} has no assets", "FEED_ASSETS_REQUIRED")
    normalized = [_validate_asset(row, label=f"{label} Assets[{index}]", package_id=package_id)
                  for index, row in enumerate(rows)]
    names = [row["FileName"] for row in normalized]
    identities = [(row["Version"], row["Type"]) for row in normalized]
    if len(names) != len(set(names)):
        raise FeedReadbackError(f"{label} contains duplicate assets", "FEED_DUPLICATE_NAMES")
    if len(identities) != len(set(identities)):
        raise FeedReadbackError(f"{label} contains duplicate assets", "FEED_DUPLICATE_IDENTITIES")
    return [dict(row) for row in rows] if preserve_rows else normalized


def _validate_asset(value: object, *, label: str, package_id: str = "CostFlow",
                    candidate_prerelease: bool = False) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise FeedReadbackError(f"{label} must be an object", "FEED_ASSET_OBJECT_REQUIRED")
    row = dict(value)
    name = str(row.get("FileName") or "")
    version = str(row.get("Version") or "")
    package_type = str(row.get("Type") or "")
    sha1 = str(row.get("SHA1") or "")
    sha256 = str(row.get("SHA256") or "")
    size = row.get("Size")
    for condition, code in (
        (row.get("PackageId") == package_id, "FEED_PACKAGE_ID_REJECTED"),
        (_SEMVER.fullmatch(version) is not None or (candidate_prerelease is True
          and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-rc\.[1-9][0-9]*", version) is not None), "FEED_VERSION_REJECTED"),
        (package_type in {"Full", "Delta"}, "FEED_TYPE_REJECTED"),
        (_SAFE_NAME.fullmatch(name) is not None and Path(name).name == name, "FEED_NAME_REJECTED"),
        (_HEX40.fullmatch(sha1) is not None, "FEED_SHA1_FORMAT_REJECTED"),
        (_HEX64.fullmatch(sha256) is not None, "FEED_SHA256_FORMAT_REJECTED"),
        (type(size) is int and size > 0, "FEED_SIZE_REJECTED"),
    ):
        if not condition:
            raise FeedReadbackError(f"{label} is invalid", code)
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


def release_versions(release_version: str | None = None,
                     previous_version: str | None = None, *,
                     candidate_prerelease: bool = False) -> tuple[str, str]:
    """Explicit local preparation versions; historical promotion stays frozen."""
    current = RELEASE_VERSION if release_version is None else release_version
    previous = PREVIOUS_VERSION if previous_version is None else previous_version
    comparison = current
    if candidate_prerelease and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-rc\.[1-9][0-9]*", current):
        comparison = current.split("-rc.", 1)[0]
    if _version_key(comparison) <= _version_key(previous):
        raise ValueError("release version must be greater than the baseline version")
    return current, previous


def _local_identity(path: Path) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file() or resolved.stat().st_size <= 0:
        raise FeedReadbackError(f"release package is missing: {resolved}", "FEED_LOCAL_FILE_REJECTED")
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
        raise FeedReadbackError(f"feed must contain one {version} {package_type} asset", "FEED_MATCH_COUNT_REJECTED")
    row = matches[0]
    if expected_name is not None and row["FileName"] != expected_name:
        raise FeedReadbackError(f"generated {package_type} package name mismatch", "FEED_MATCH_NAME_REJECTED")
    for field, code in (("Size", "FEED_MATCH_SIZE_REJECTED"), ("SHA1", "FEED_MATCH_SHA1_REJECTED"),
                        ("SHA256", "FEED_MATCH_SHA256_REJECTED")):
        if row[field] != local[field]:
            raise FeedReadbackError(f"{version} {package_type} package bytes do not match the feed", code)
    return row


def validate_release_baseline(
    *, previous_feed_path: Path, baseline_full_nupkg_path: Path,
    previous_version: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate the prior public feed before generating or signing release bytes."""
    previous_version = PREVIOUS_VERSION if previous_version is None else previous_version
    previous = _load_feed(previous_feed_path, label="previous public feed")
    if max(_version_key(row["Version"]) for row in previous) != _version_key(previous_version):
        raise ValueError(f"previous public feed latest version must equal {previous_version}")
    baseline = _local_identity(baseline_full_nupkg_path)
    _require_matching_row(
        previous, version=previous_version, package_type="Full", local=baseline
    )
    return previous, baseline


def prepare_release_feed(
    *,
    previous_feed_path: Path,
    generated_feed_path: Path,
    baseline_full_nupkg_path: Path,
    full_nupkg_path: Path,
    delta_nupkg_path: Path,
    release_version: str | None = None,
    previous_version: str | None = None,
) -> dict[str, Path]:
    """Preserve history and content-address only the newly generated packages."""

    release_version, previous_version = release_versions(release_version, previous_version)
    previous_sha256 = _digest(Path(previous_feed_path), "sha256")
    _, baseline = validate_release_baseline(
        previous_feed_path=previous_feed_path,
        baseline_full_nupkg_path=baseline_full_nupkg_path,
        previous_version=previous_version,
    )
    previous_raw = _load_feed(previous_feed_path, label="previous public feed", preserve_rows=True)
    if _digest(Path(previous_feed_path), "sha256") != previous_sha256:
        raise ValueError("previous public feed changed during preparation")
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
    merged = [
        {**current_full, "FileName": full_target.name},
        {**current_delta, "FileName": delta_target.name},
        *previous_raw,
    ]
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
    parser.add_argument("--previous-feed", type=Path, required=True)
    parser.add_argument("--generated-feed", type=Path)
    parser.add_argument("--baseline-full-nupkg", type=Path, required=True)
    parser.add_argument("--full-nupkg", type=Path)
    parser.add_argument("--delta-nupkg", type=Path)
    parser.add_argument("--release-version", help="Explicit local preparation only")
    parser.add_argument("--previous-version", help="Explicit local preparation baseline")
    args = parser.parse_args(argv)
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
