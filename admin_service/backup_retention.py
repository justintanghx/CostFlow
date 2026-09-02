#!/usr/bin/env python3
"""Plan and apply exact, approval-gated CostFlow backup retention.

The planner is read-only.  It inventories only the configured backup tiers and
the configured rclone destinations, then writes an exclusive manifest.  The
applier reads that manifest once, verifies its caller-approved SHA-256, checks
every candidate again, and performs only per-file unlink/deletefile operations.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

MANIFEST_SCHEMA = "costflow.backup_retention_manifest.v1"
RESULT_SCHEMA = "costflow.backup_retention_result.v1"
STATUS_NAMES = (
    "hourly.latest.json",
    "daily.latest.json",
    "monthly.latest.json",
    "release.latest.json",
)
REQUIRED_STATUS_NAMES = {"hourly.latest.json", "daily.latest.json"}
LOCAL_AGE_POLICY = {"hourly": timedelta(hours=48), "daily": timedelta(days=14)}
CLOUD_AGE_POLICY = {
    ("cos", "hourly"): timedelta(days=7),
    ("cos", "daily"): timedelta(days=180),
    ("onedrive", "daily"): timedelta(days=180),
}
CLOUD_MONTHLY_DESTINATIONS = {"cos", "onedrive"}
MONTHLY_PERIODS_TO_KEEP = 12
MONTHLY_DATABASE_SUFFIX = "-database.dump.gpg"
MONTHLY_GLOBALS_SUFFIX = "-globals.sql.gpg"
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
APPROVAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{2,127}$")
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MONTHLY_ID_RE = re.compile(r"^monthly-(\d{6})")

RunCommand = Callable[..., subprocess.CompletedProcess[str]]
UnlinkFile = Callable[[Path], None]


class RetentionError(RuntimeError):
    """A fail-closed validation error."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise RetentionError("timestamp must include a timezone")
    return value.astimezone(UTC)


def _parse_time(value: object, *, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise RetentionError(f"{label} must be a non-empty timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RetentionError(f"{label} is not valid RFC3339") from exc
    return _as_utc(parsed)


def _format_time(value: datetime) -> str:
    return _as_utc(value).isoformat().replace("+00:00", "Z")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write_immutable_json(path: Path, payload: Mapping[str, object]) -> None:
    raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    with path.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _read_regular_once(path: Path, *, label: str) -> tuple[bytes, os.stat_result]:
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise RetentionError(f"{label} must be a regular non-symlink file")
    raw = path.read_bytes()
    after = path.lstat()
    if (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise RetentionError(f"{label} changed while it was being read")
    if len(raw) != after.st_size:
        raise RetentionError(f"{label} read length does not match its identity")
    return raw, after


def _regular_file_identity(path: Path, *, include_hash: bool = False) -> dict[str, object]:
    raw, metadata = _read_regular_once(path, label=str(path))
    identity: dict[str, object] = {
        "path": str(path),
        "size": metadata.st_size,
        "mtime": _format_time(datetime.fromtimestamp(metadata.st_mtime, UTC)),
        "mtime_ns": metadata.st_mtime_ns,
        "device": metadata.st_dev,
        "inode": metadata.st_ino,
    }
    if include_hash:
        identity["sha256"] = _sha256(raw)
    return identity


def _resolved_directory(path: Path, *, label: str) -> Path:
    if path.is_symlink():
        raise RetentionError(f"{label} must not be a symlink")
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise RetentionError(f"{label} must be a directory")
    return resolved


def _resolved_regular(path: Path, *, label: str) -> Path:
    if path.is_symlink():
        raise RetentionError(f"{label} must not be a symlink")
    resolved = path.resolve(strict=True)
    _read_regular_once(resolved, label=label)
    return resolved


def _normalize_remote(value: str) -> str:
    if not isinstance(value, str) or value.count(":") != 1:
        raise RetentionError("rclone remote must use the exact name:path form")
    name, remote_path = value.split(":", 1)
    if not REMOTE_NAME_RE.fullmatch(name):
        raise RetentionError("rclone remote name is invalid")
    remote_path = remote_path.rstrip("/")
    if not remote_path or remote_path.startswith(("/", "\\")) or "\\" in remote_path:
        raise RetentionError("rclone remote path must be a non-root POSIX path")
    parts = PurePosixPath(remote_path).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise RetentionError("rclone remote path contains an unsafe segment")
    return f"{name}:{'/'.join(parts)}"


def _safe_relative_object(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or value.startswith("/"):
        raise RetentionError(f"{label} is not a safe relative object")
    path = PurePosixPath(value)
    if any(part in {"", ".", ".."} for part in path.parts) or ":" in value:
        raise RetentionError(f"{label} contains an unsafe segment")
    return path.as_posix()


def _join_remote(remote: str, *parts: str) -> str:
    return f"{remote}/{'/'.join(part.strip('/') for part in parts)}"


def _rclone_json(
    run: RunCommand,
    command: list[str],
    *,
    label: str,
) -> list[dict[str, object]]:
    try:
        completed = run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RetentionError(f"{label} execution failed") from exc
    if completed.returncode != 0:
        raise RetentionError(f"{label} failed with exit code {completed.returncode}")
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise RetentionError(f"{label} did not return valid JSON") from exc
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise RetentionError(f"{label} must return a JSON list of objects")
    return payload


def _rclone_sha256(
    run: RunCommand,
    *,
    rclone_bin: str,
    rclone_config: Path,
    exact_object: str,
) -> str:
    try:
        completed = run(
            [
                rclone_bin,
                "--config",
                str(rclone_config),
                "hashsum",
                "SHA-256",
                exact_object,
                "--download",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RetentionError("rclone SHA-256 readback execution failed") from exc
    if completed.returncode != 0:
        raise RetentionError(
            f"rclone SHA-256 readback failed with exit code {completed.returncode}"
        )
    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    if len(lines) != 1:
        raise RetentionError("rclone SHA-256 readback must identify exactly one object")
    digest = lines[0].split(maxsplit=1)[0].lower()
    if not SHA256_RE.fullmatch(digest):
        raise RetentionError("rclone SHA-256 readback is invalid")
    return digest


def _cloud_listing(
    *,
    run: RunCommand,
    rclone_bin: str,
    rclone_config: Path,
    remote: str,
    destination: str,
    tier: str,
) -> list[dict[str, object]]:
    target = _join_remote(remote, tier)
    payload = _rclone_json(
        run,
        [
            rclone_bin,
            "--config",
            str(rclone_config),
            "lsjson",
            target,
            "--recursive",
            "--files-only",
        ],
        label=f"rclone lsjson {destination}/{tier}",
    )
    result: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in payload:
        relative_path = _safe_relative_object(item.get("Path"), label="rclone Path")
        if relative_path in seen:
            raise RetentionError(f"rclone listing contains duplicate object: {relative_path}")
        seen.add(relative_path)
        if item.get("IsDir") is True:
            raise RetentionError(f"rclone files-only listing returned a directory: {relative_path}")
        size = item.get("Size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise RetentionError(f"rclone object has invalid size: {relative_path}")
        modtime = item.get("ModTime")
        _parse_time(modtime, label=f"rclone ModTime for {relative_path}")
        result.append(
            {
                "kind": "cloud",
                "destination": destination,
                "tier": tier,
                "remote": remote,
                "relative_path": relative_path,
                "object": _join_remote(remote, tier, relative_path),
                "size": size,
                "modtime": modtime,
            }
        )
    return sorted(result, key=lambda item: str(item["relative_path"]))


def _extract_status_references(
    statuses: Iterable[Mapping[str, object]],
    *,
    backup_root: Path,
    remotes: Mapping[str, str],
) -> tuple[set[str], set[str], set[str]]:
    local_paths: set[str] = set()
    cloud_objects: set[str] = set()
    backup_ids: set[str] = set()
    root_prefix = f"{backup_root}{os.sep}"
    remote_prefixes = tuple(f"{remote}/" for remote in remotes.values())

    def visit(value: object, key: str | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                visit(child, str(child_key))
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif isinstance(value, str):
            if key == "backup_id" and value:
                backup_ids.add(value)
            if value.startswith(root_prefix):
                local_paths.add(value)
            if value.startswith(remote_prefixes):
                cloud_objects.add(value)

    for status_payload in statuses:
        visit(status_payload)
    cloud_objects.update(f"{value}.sha256" for value in tuple(cloud_objects))
    return local_paths, cloud_objects, backup_ids


def _status_snapshots(
    backup_root: Path,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[str]]:
    snapshots: list[dict[str, object]] = []
    payloads: list[dict[str, object]] = []
    errors: list[str] = []
    status_dir = backup_root / "status"
    if status_dir.is_symlink() or not status_dir.is_dir():
        return [], [], ["status directory must be an existing non-symlink directory"]

    for name in STATUS_NAMES:
        path = status_dir / name
        if not path.exists():
            snapshots.append({"name": name, "path": str(path), "present": False})
            if path.is_symlink():
                errors.append(f"latest status is a broken symlink: {name}")
            if name in REQUIRED_STATUS_NAMES:
                errors.append(f"required latest status is missing: {name}")
            continue
        try:
            raw, metadata = _read_regular_once(path, label=f"latest status {name}")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise RetentionError("latest status root must be an object")
            if payload.get("schema") != "costflow.backup_status.v2":
                raise RetentionError("latest status schema is invalid")
            if payload.get("kind") != name.split(".", 1)[0]:
                raise RetentionError("latest status kind does not match its filename")
            if not isinstance(payload.get("backup_id"), str) or not payload["backup_id"]:
                raise RetentionError("latest status backup_id is invalid")
            if not isinstance(payload.get("components"), dict):
                raise RetentionError("latest status components are invalid")
            snapshots.append(
                {
                    "name": name,
                    "path": str(path),
                    "present": True,
                    "sha256": _sha256(raw),
                    "size": metadata.st_size,
                    "mtime_ns": metadata.st_mtime_ns,
                    "device": metadata.st_dev,
                    "inode": metadata.st_ino,
                }
            )
            payloads.append(payload)
        except (OSError, json.JSONDecodeError, RetentionError) as exc:
            errors.append(f"cannot trust latest status {name}: {exc}")
    return snapshots, payloads, errors


def _is_status_protected(
    entry: Mapping[str, object],
    *,
    local_paths: set[str],
    cloud_objects: set[str],
    backup_ids: set[str],
) -> bool:
    if entry["kind"] == "local":
        path = str(entry["path"])
        name = Path(path).name
        return path in local_paths or any(backup_id in name for backup_id in backup_ids)
    return str(entry["object"]) in cloud_objects


def _local_entries(backup_root: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for tier in LOCAL_AGE_POLICY:
        tier_dir = backup_root / tier
        if tier_dir.is_symlink() or not tier_dir.is_dir():
            raise RetentionError(f"local tier must be an existing non-symlink directory: {tier}")
        with os.scandir(tier_dir) as iterator:
            for item in iterator:
                path = (tier_dir / item.name).absolute()
                # Path.lstat is intentionally used for both plan and apply.  On
                # Windows, DirEntry.stat can report zero device/inode values
                # even though Path.lstat returns stable file identity values.
                metadata = path.lstat()
                if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                    raise RetentionError(f"local tier contains a non-regular entry: {item.path}")
                entries.append(
                    {
                        "kind": "local",
                        "tier": tier,
                        "path": str(path),
                        "size": metadata.st_size,
                        "modtime": _format_time(datetime.fromtimestamp(metadata.st_mtime, UTC)),
                        "mtime_ns": metadata.st_mtime_ns,
                        "device": metadata.st_dev,
                        "inode": metadata.st_ino,
                    }
                )
    return sorted(entries, key=lambda item: str(item["path"]))


def _monthly_identity(entry: Mapping[str, object]) -> tuple[str, str]:
    first = PurePosixPath(str(entry["relative_path"])).parts[0]
    match = MONTHLY_ID_RE.match(first)
    if not match:
        raise RetentionError(f"monthly object lacks a monthly-YYYYMM identity: {entry['object']}")
    period = match.group(1)
    try:
        datetime.strptime(period, "%Y%m")
    except ValueError as exc:
        raise RetentionError(f"monthly object has an invalid period: {entry['object']}") from exc
    return first, period


def _complete_monthly_group(entries: list[Mapping[str, object]]) -> bool:
    """Return true only for one database/globals pair and both exact sidecars."""

    filenames: set[str] = set()
    for entry in entries:
        parts = PurePosixPath(str(entry["relative_path"])).parts
        if len(parts) != 2:
            return False
        filenames.add(parts[1])
    if len(filenames) != len(entries):
        return False
    databases = [name for name in filenames if name.endswith(MONTHLY_DATABASE_SUFFIX)]
    globals_files = [name for name in filenames if name.endswith(MONTHLY_GLOBALS_SUFFIX)]
    if len(databases) != 1 or len(globals_files) != 1:
        return False
    expected = {
        databases[0],
        f"{databases[0]}.sha256",
        globals_files[0],
        f"{globals_files[0]}.sha256",
    }
    return filenames == expected


def _classify_entries(
    entries: list[dict[str, object]],
    *,
    now: datetime,
    local_paths: set[str],
    cloud_objects: set[str],
    backup_ids: set[str],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    candidates: list[dict[str, object]] = []
    preserved: list[dict[str, object]] = []
    monthly_periods: dict[str, set[str]] = {}
    complete_monthly_groups: set[tuple[str, str]] = set()
    for destination in CLOUD_MONTHLY_DESTINATIONS:
        groups: dict[str, list[Mapping[str, object]]] = {}
        identities = [
            (entry, _monthly_identity(entry))
            for entry in entries
            if entry["kind"] == "cloud"
            and entry["destination"] == destination
            and entry["tier"] == "monthly"
        ]
        periods = {period for _entry, (_backup_id, period) in identities}
        future_periods = {period for period in periods if period > now.strftime("%Y%m")}
        if future_periods:
            raise RetentionError(
                f"{destination} monthly listing contains future periods: "
                f"{', '.join(sorted(future_periods))}"
            )
        for entry, (backup_id, _period) in identities:
            groups.setdefault(backup_id, []).append(entry)
        complete_periods: set[str] = set()
        for backup_id, group in groups.items():
            if _complete_monthly_group(group):
                complete_monthly_groups.add((destination, backup_id))
                _unused_id, period = _monthly_identity(group[0])
                complete_periods.add(period)
        monthly_periods[destination] = set(
            sorted(complete_periods, reverse=True)[:MONTHLY_PERIODS_TO_KEEP]
        )

    for original in entries:
        entry = dict(original)
        if _is_status_protected(
            entry,
            local_paths=local_paths,
            cloud_objects=cloud_objects,
            backup_ids=backup_ids,
        ):
            entry["policy_reason"] = "preserved_by_current_latest_status"
            preserved.append(entry)
            continue

        if entry["kind"] == "local":
            age = LOCAL_AGE_POLICY[str(entry["tier"])]
            cutoff = now - age
            if _parse_time(entry["modtime"], label="local modtime") < cutoff:
                entry["policy_reason"] = (
                    "older_than_server_hourly_48h"
                    if entry["tier"] == "hourly"
                    else "older_than_server_daily_14d"
                )
                candidates.append(entry)
            else:
                entry["policy_reason"] = "within_server_retention"
                preserved.append(entry)
            continue

        destination = str(entry["destination"])
        tier = str(entry["tier"])
        if tier == "monthly":
            backup_id, period = _monthly_identity(entry)
            entry["monthly_backup_id"] = backup_id
            entry["monthly_period"] = period
            if (destination, backup_id) not in complete_monthly_groups:
                entry["policy_reason"] = "preserved_incomplete_or_unknown_monthly_backup"
                preserved.append(entry)
                continue
            if period in monthly_periods[destination]:
                entry["policy_reason"] = "within_latest_12_monthly_periods"
                preserved.append(entry)
            else:
                entry["policy_reason"] = "older_than_latest_12_monthly_periods"
                candidates.append(entry)
            continue

        age = CLOUD_AGE_POLICY[(destination, tier)]
        cutoff = now - age
        if _parse_time(entry["modtime"], label="cloud modtime") < cutoff:
            entry["policy_reason"] = f"older_than_{destination}_{int(age.days)}d"
            candidates.append(entry)
        else:
            entry["policy_reason"] = f"within_{destination}_retention"
            preserved.append(entry)

    def key(item: Mapping[str, object]) -> tuple[str, str]:
        return str(item["kind"]), str(item.get("path", item.get("object", "")))

    return sorted(candidates, key=key), sorted(preserved, key=key)


def create_plan(
    *,
    backup_root: Path,
    rclone_config: Path,
    cos_remote: str,
    onedrive_remote: str,
    manifest_out: Path,
    now: datetime | None = None,
    rclone_bin: str = "rclone",
    run: RunCommand = subprocess.run,
) -> dict[str, object]:
    """Create a read-only retention plan and write it with exclusive creation."""

    captured_at = _as_utc(now or _utc_now())
    errors: list[str] = []
    entries: list[dict[str, object]] = []
    snapshots: list[dict[str, object]] = []
    status_payloads: list[dict[str, object]] = []
    authority: dict[str, object] = {}

    try:
        root = _resolved_directory(backup_root, label="backup root")
        config = _resolved_regular(rclone_config, label="rclone config")
        cos = _normalize_remote(cos_remote)
        onedrive = _normalize_remote(onedrive_remote)
        if cos == onedrive:
            raise RetentionError("COS and OneDrive remotes must be different")
        authority = {
            "backup_root": str(root),
            "rclone_config": _regular_file_identity(config, include_hash=True),
            "rclone_bin": rclone_bin,
            "remotes": {"cos": cos, "onedrive": onedrive},
        }
        snapshots, status_payloads, status_errors = _status_snapshots(root)
        errors.extend(status_errors)
        try:
            entries.extend(_local_entries(root))
        except (OSError, RetentionError) as exc:
            errors.append(f"local inventory failed: {exc}")

        for destination, remote, tiers in (
            ("cos", cos, ("hourly", "daily", "monthly")),
            ("onedrive", onedrive, ("daily", "monthly")),
        ):
            for tier in tiers:
                try:
                    entries.extend(
                        _cloud_listing(
                            run=run,
                            rclone_bin=rclone_bin,
                            rclone_config=config,
                            remote=remote,
                            destination=destination,
                            tier=tier,
                        )
                    )
                except RetentionError as exc:
                    errors.append(str(exc))
        # OAuth-backed remotes may refresh their token while lsjson runs. Bind
        # the manifest to the final config identity after every read-only call.
        authority["rclone_config"] = _regular_file_identity(config, include_hash=True)
    except (OSError, RetentionError) as exc:
        errors.append(str(exc))

    local_paths: set[str] = set()
    cloud_objects: set[str] = set()
    backup_ids: set[str] = set()
    if authority and status_payloads:
        local_paths, cloud_objects, backup_ids = _extract_status_references(
            status_payloads,
            backup_root=Path(str(authority["backup_root"])),
            remotes=authority["remotes"],  # type: ignore[arg-type]
        )

    candidates: list[dict[str, object]] = []
    preserved: list[dict[str, object]] = []
    if not errors:
        try:
            candidates, preserved = _classify_entries(
                entries,
                now=captured_at,
                local_paths=local_paths,
                cloud_objects=cloud_objects,
                backup_ids=backup_ids,
            )
            for candidate in candidates:
                if candidate["kind"] == "local":
                    identity = _regular_file_identity(
                        Path(str(candidate["path"])), include_hash=True
                    )
                    for key in ("size", "mtime_ns", "device", "inode"):
                        if identity.get(key) != candidate.get(key):
                            raise RetentionError(
                                f"local candidate drifted while hashing ({key}): "
                                f"{candidate['path']}"
                            )
                    candidate["sha256"] = identity["sha256"]
                else:
                    candidate["sha256"] = _rclone_sha256(
                        run,
                        rclone_bin=rclone_bin,
                        rclone_config=Path(str(authority["rclone_config"]["path"])),  # type: ignore[index]
                        exact_object=str(candidate["object"]),
                    )
        except RetentionError as exc:
            errors.append(str(exc))
    if errors:
        candidates = []
        preserved = []
        for entry in entries:
            safe_entry = dict(entry)
            safe_entry["policy_reason"] = "preserved_fail_closed_inventory_error"
            preserved.append(safe_entry)
        candidates = []

    payload: dict[str, object] = {
        "schema": MANIFEST_SCHEMA,
        "created_at": _format_time(captured_at),
        "approval_required": True,
        "status": "RED" if errors else "GREEN",
        "apply_allowed": not errors,
        "authority": authority,
        "policy": {
            "server": {"hourly_hours": 48, "daily_days": 14},
            "cos": {"hourly_days": 7, "daily_days": 180, "monthly_periods": 12},
            "onedrive": {"daily_days": 180, "monthly_periods": 12},
        },
        "latest_status_snapshots": snapshots,
        "protected_references": {
            "local_paths": sorted(local_paths),
            "cloud_objects": sorted(cloud_objects),
            "backup_ids": sorted(backup_ids),
        },
        "candidates": candidates,
        "preserved": preserved,
        "errors": errors,
        "summary": {
            "candidate_count": len(candidates),
            "candidate_bytes": sum(int(entry["size"]) for entry in candidates),
            "preserved_count": len(preserved),
        },
    }
    _write_immutable_json(manifest_out, payload)
    return payload


def _validate_config_identity(expected: Mapping[str, object], actual_path: Path) -> None:
    actual = _regular_file_identity(actual_path, include_hash=True)
    for key in ("path", "size", "mtime_ns", "device", "inode", "sha256"):
        if actual.get(key) != expected.get(key):
            raise RetentionError(f"rclone config identity drifted: {key}")


def _validate_status_snapshots(
    manifest: Mapping[str, object], backup_root: Path
) -> tuple[set[str], set[str], set[str]]:
    status_dir = backup_root / "status"
    if status_dir.is_symlink() or not status_dir.is_dir():
        raise RetentionError("latest status directory identity is invalid")
    snapshots = manifest.get("latest_status_snapshots")
    if not isinstance(snapshots, list) or len(snapshots) != len(STATUS_NAMES):
        raise RetentionError("manifest latest status snapshots are incomplete")
    by_name = {item.get("name"): item for item in snapshots if isinstance(item, dict)}
    if set(by_name) != set(STATUS_NAMES):
        raise RetentionError("manifest latest status names are invalid")
    payloads: list[dict[str, object]] = []
    for name in STATUS_NAMES:
        expected = by_name[name]
        path = backup_root / "status" / name
        if expected.get("path") != str(path):
            raise RetentionError(f"latest status path escaped authority: {name}")
        present = expected.get("present")
        if present is False:
            if path.exists() or path.is_symlink():
                raise RetentionError(f"latest status appeared after planning: {name}")
            continue
        if present is not True:
            raise RetentionError(f"latest status presence is invalid: {name}")
        raw, metadata = _read_regular_once(path, label=f"latest status {name}")
        if (
            _sha256(raw) != expected.get("sha256")
            or metadata.st_size != expected.get("size")
            or metadata.st_mtime_ns != expected.get("mtime_ns")
            or metadata.st_dev != expected.get("device")
            or metadata.st_ino != expected.get("inode")
        ):
            raise RetentionError(f"latest status identity drifted: {name}")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RetentionError(f"latest status is no longer valid JSON: {name}") from exc
        if not isinstance(payload, dict):
            raise RetentionError(f"latest status is no longer an object: {name}")
        payloads.append(payload)
    remotes = manifest["authority"]["remotes"]  # type: ignore[index]
    return _extract_status_references(payloads, backup_root=backup_root, remotes=remotes)


def _validate_local_candidate(
    candidate: Mapping[str, object],
    *,
    backup_root: Path,
    protected_local_paths: set[str],
    protected_backup_ids: set[str],
) -> Path:
    tier = candidate.get("tier")
    if tier not in LOCAL_AGE_POLICY:
        raise RetentionError("local candidate tier is outside retention authority")
    raw_path = candidate.get("path")
    if not isinstance(raw_path, str):
        raise RetentionError("local candidate path is invalid")
    path = Path(raw_path)
    expected_parent = backup_root / str(tier)
    if (
        expected_parent.is_symlink()
        or not expected_parent.is_dir()
        or expected_parent.resolve(strict=True) != expected_parent
    ):
        raise RetentionError(f"local candidate tier identity drifted: {tier}")
    if not path.is_absolute() or path.parent != expected_parent or path.name in {"", ".", ".."}:
        raise RetentionError(f"local candidate escaped its exact tier: {raw_path}")
    if raw_path in protected_local_paths or any(
        value in path.name for value in protected_backup_ids
    ):
        raise RetentionError(f"local candidate is referenced by current latest status: {raw_path}")
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise RetentionError(f"local candidate is not a regular non-symlink file: {raw_path}")
    for key, actual in (
        ("size", metadata.st_size),
        ("mtime_ns", metadata.st_mtime_ns),
        ("device", metadata.st_dev),
        ("inode", metadata.st_ino),
    ):
        if candidate.get(key) != actual:
            raise RetentionError(f"local candidate identity drifted ({key}): {raw_path}")
    actual_sha256 = _regular_file_identity(path, include_hash=True).get("sha256")
    if candidate.get("sha256") != actual_sha256:
        raise RetentionError(f"local candidate SHA-256 drifted: {raw_path}")
    return path


def _validate_cloud_candidate(
    candidate: Mapping[str, object],
    *,
    remotes: Mapping[str, str],
    rclone_bin: str,
    rclone_config: Path,
    run: RunCommand,
    protected_cloud_objects: set[str],
) -> str:
    destination = candidate.get("destination")
    tier = candidate.get("tier")
    allowed = {
        "cos": {"hourly", "daily", "monthly"},
        "onedrive": {"daily", "monthly"},
    }
    if destination not in allowed or tier not in allowed[str(destination)]:
        raise RetentionError("cloud candidate destination/tier is outside retention authority")
    expected_remote = remotes[str(destination)]
    if candidate.get("remote") != expected_remote:
        raise RetentionError("cloud candidate remote differs from approved authority")
    relative_path = _safe_relative_object(candidate.get("relative_path"), label="candidate object")
    exact_object = _join_remote(expected_remote, str(tier), relative_path)
    if candidate.get("object") != exact_object:
        raise RetentionError("cloud candidate object escaped its exact tier")
    if exact_object in protected_cloud_objects:
        raise RetentionError("cloud candidate is referenced by current latest status")
    payload = _rclone_json(
        run,
        [
            rclone_bin,
            "--config",
            str(rclone_config),
            "lsjson",
            exact_object,
            "--files-only",
        ],
        label=f"rclone exact identity {destination}/{tier}",
    )
    if len(payload) != 1:
        raise RetentionError(f"cloud candidate exact identity count is not one: {exact_object}")
    item = payload[0]
    returned_path = item.get("Path")
    if (
        not isinstance(returned_path, str)
        or PurePosixPath(returned_path).name != PurePosixPath(relative_path).name
    ):
        raise RetentionError(
            f"cloud candidate exact identity returned another object: {exact_object}"
        )
    if item.get("Size") != candidate.get("size") or item.get("ModTime") != candidate.get("modtime"):
        raise RetentionError(f"cloud candidate identity drifted: {exact_object}")
    actual_sha256 = _rclone_sha256(
        run,
        rclone_bin=rclone_bin,
        rclone_config=rclone_config,
        exact_object=exact_object,
    )
    if candidate.get("sha256") != actual_sha256:
        raise RetentionError(f"cloud candidate SHA-256 drifted: {exact_object}")
    return exact_object


def _manifest_candidates(manifest: Mapping[str, object]) -> list[dict[str, object]]:
    candidates = manifest.get("candidates")
    if not isinstance(candidates, list) or any(not isinstance(item, dict) for item in candidates):
        raise RetentionError("manifest candidates must be a list of objects")
    identities: set[tuple[str, str]] = set()
    for item in candidates:
        kind = item.get("kind")
        if kind == "local":
            identity = ("local", str(item.get("path")))
        elif kind == "cloud":
            identity = ("cloud", str(item.get("object")))
        else:
            raise RetentionError("manifest candidate kind is invalid")
        if identity in identities:
            raise RetentionError("manifest contains a duplicate candidate")
        identities.add(identity)
        if not isinstance(item.get("policy_reason"), str):
            raise RetentionError("manifest candidate lacks a policy reason")
        if not isinstance(item.get("sha256"), str) or not SHA256_RE.fullmatch(item["sha256"]):
            raise RetentionError("manifest candidate lacks a complete SHA-256")
    return candidates


def apply_plan(
    *,
    manifest_path: Path,
    approved_manifest_sha256: str,
    approval_id: str,
    backup_root: Path,
    rclone_config: Path,
    cos_remote: str,
    onedrive_remote: str,
    result_out: Path,
    rclone_bin: str = "rclone",
    run: RunCommand = subprocess.run,
    unlink_file: UnlinkFile | None = None,
) -> dict[str, object]:
    """Apply an approved manifest after a complete, zero-delete preflight."""

    # Reserve and keep the exact result inode open before any destructive
    # operation.  A mere exists() check would leave a TOCTOU window in which a
    # different file could claim the result path after deletion had begun.
    result_handle = result_out.open("xb")

    result: dict[str, object] = {
        "schema": RESULT_SCHEMA,
        "created_at": _format_time(_utc_now()),
        "status": "RED",
        "approval_id": approval_id,
        "approved_manifest_sha256": approved_manifest_sha256,
        "manifest_path": str(manifest_path),
        "preflight_complete": False,
        "operations": [],
        "errors": [],
        "partial_failure": False,
    }
    operations: list[dict[str, object]] = result["operations"]  # type: ignore[assignment]
    errors: list[str] = result["errors"]  # type: ignore[assignment]
    unlink = unlink_file or (lambda path: path.unlink())

    try:
        if not SHA256_RE.fullmatch(approved_manifest_sha256):
            raise RetentionError("caller-approved manifest SHA-256 is invalid")
        if not APPROVAL_RE.fullmatch(approval_id):
            raise RetentionError("operator approval ID is invalid")
        raw, _ = _read_regular_once(manifest_path, label="retention manifest")
        actual_sha256 = _sha256(raw)
        result["actual_manifest_sha256"] = actual_sha256
        if actual_sha256 != approved_manifest_sha256:
            raise RetentionError("caller-approved manifest SHA-256 does not match")
        try:
            manifest = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RetentionError("retention manifest is not valid JSON") from exc
        if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
            raise RetentionError("retention manifest schema is invalid")
        if (
            manifest.get("approval_required") is not True
            or manifest.get("apply_allowed") is not True
            or manifest.get("status") != "GREEN"
            or manifest.get("errors") != []
        ):
            raise RetentionError("retention manifest is not approved for apply")
        authority = manifest.get("authority")
        if not isinstance(authority, dict):
            raise RetentionError("retention manifest authority is invalid")

        root = _resolved_directory(backup_root, label="backup root")
        config = _resolved_regular(rclone_config, label="rclone config")
        cos = _normalize_remote(cos_remote)
        onedrive = _normalize_remote(onedrive_remote)
        expected_remotes = {"cos": cos, "onedrive": onedrive}
        if authority.get("backup_root") != str(root):
            raise RetentionError("backup root differs from manifest authority")
        if authority.get("rclone_bin") != rclone_bin:
            raise RetentionError("rclone binary differs from manifest authority")
        if authority.get("remotes") != expected_remotes:
            raise RetentionError("cloud remotes differ from manifest authority")
        config_identity = authority.get("rclone_config")
        if not isinstance(config_identity, dict) or config_identity.get("path") != str(config):
            raise RetentionError("rclone config path differs from manifest authority")
        _validate_config_identity(config_identity, config)

        protected_local, protected_cloud, protected_ids = _validate_status_snapshots(manifest, root)
        candidates = _manifest_candidates(manifest)
        prepared: list[tuple[dict[str, object], Path | str]] = []
        for candidate in candidates:
            if candidate["kind"] == "local":
                target = _validate_local_candidate(
                    candidate,
                    backup_root=root,
                    protected_local_paths=protected_local,
                    protected_backup_ids=protected_ids,
                )
            else:
                target = _validate_cloud_candidate(
                    candidate,
                    remotes=expected_remotes,
                    rclone_bin=rclone_bin,
                    rclone_config=config,
                    run=run,
                    protected_cloud_objects=protected_cloud,
                )
            prepared.append((candidate, target))
        result["preflight_complete"] = True

        for candidate, target in prepared:
            operation = {
                "kind": candidate["kind"],
                "target": str(target),
                "size": candidate["size"],
                "modtime": candidate["modtime"],
                "policy_reason": candidate["policy_reason"],
                "status": "RED",
            }
            try:
                if candidate["kind"] == "local":
                    path = target
                    if not isinstance(path, Path):
                        raise RetentionError("internal local target type is invalid")
                    current = _validate_local_candidate(
                        candidate,
                        backup_root=root,
                        protected_local_paths=protected_local,
                        protected_backup_ids=protected_ids,
                    )
                    unlink(current)
                else:
                    current = _validate_cloud_candidate(
                        candidate,
                        remotes=expected_remotes,
                        rclone_bin=rclone_bin,
                        rclone_config=config,
                        run=run,
                        protected_cloud_objects=protected_cloud,
                    )
                    completed = run(
                        [
                            rclone_bin,
                            "--config",
                            str(config),
                            "deletefile",
                            current,
                        ],
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=300,
                    )
                    if completed.returncode != 0:
                        raise RetentionError(
                            f"rclone deletefile failed with exit code {completed.returncode}"
                        )
                operation["status"] = "GREEN"
            except (OSError, subprocess.SubprocessError, RetentionError) as exc:
                operation["error"] = str(exc)
                errors.append(f"exact deletion failed for {target}: {exc}")
            operations.append(operation)

        green_count = sum(item["status"] == "GREEN" for item in operations)
        if errors:
            result["partial_failure"] = green_count > 0
        else:
            result["status"] = "GREEN"
    except (OSError, RetentionError) as exc:
        errors.append(str(exc))

    result["summary"] = {
        "attempted": len(operations),
        "deleted": sum(item["status"] == "GREEN" for item in operations),
        "failed": sum(item["status"] != "GREEN" for item in operations),
    }
    raw_result = (json.dumps(result, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        result_handle.write(raw_result)
        result_handle.flush()
        os.fsync(result_handle.fileno())
    finally:
        result_handle.close()
    return result


def _require_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise SystemExit("backup retention must run as root")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--backup-root", type=Path, required=True)
        command.add_argument("--rclone-config", type=Path, required=True)
        command.add_argument("--cos-remote", required=True)
        command.add_argument("--onedrive-remote", required=True)
        command.add_argument("--rclone-bin", default="rclone")

    plan = subparsers.add_parser("plan", help="write a read-only retention manifest")
    common(plan)
    plan.add_argument("--manifest-out", type=Path, required=True)

    apply = subparsers.add_parser("apply", help="apply an exact approved manifest")
    common(apply)
    apply.add_argument("--manifest", type=Path, required=True)
    apply.add_argument("--manifest-sha256", required=True)
    apply.add_argument("--approval-id", required=True)
    apply.add_argument("--result-out", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    _require_root()
    args = _parser().parse_args(argv)
    if args.command == "plan":
        payload = create_plan(
            backup_root=args.backup_root,
            rclone_config=args.rclone_config,
            cos_remote=args.cos_remote,
            onedrive_remote=args.onedrive_remote,
            manifest_out=args.manifest_out,
            rclone_bin=args.rclone_bin,
        )
        print(f"manifest={args.manifest_out}")
        print(f"manifest_sha256={_sha256(args.manifest_out.read_bytes())}")
        return 0 if payload["status"] == "GREEN" else 2

    result = apply_plan(
        manifest_path=args.manifest,
        approved_manifest_sha256=args.manifest_sha256,
        approval_id=args.approval_id,
        backup_root=args.backup_root,
        rclone_config=args.rclone_config,
        cos_remote=args.cos_remote,
        onedrive_remote=args.onedrive_remote,
        result_out=args.result_out,
        rclone_bin=args.rclone_bin,
    )
    print(f"result={args.result_out}")
    return 0 if result["status"] == "GREEN" else 2


if __name__ == "__main__":
    sys.exit(main())
