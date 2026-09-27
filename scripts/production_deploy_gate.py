"""Validate immutable, read-only production deployment preflight evidence.

The evidence is produced outside the deploy entry from live server/provider
readback.  This module only validates it; it never creates backups or mutates a
local or remote system.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SCHEMA = "costflow.production_deploy_gate.v1"
MIN_ROOT_FREE_BYTES = 15 * 1024**3
MIN_PROJECTED_FREE_BYTES = 12 * 1024**3
MAX_ROOT_USAGE_PERCENT = 65
MIN_FLOOR_FREE_BYTES = 13 * 1024**3
MIN_FLOOR_OPERATION_BYTES = 1024**3
MAX_FLOOR_USAGE_PERCENT = 67
MAX_BACKUP_DIR_BYTES = 3 * 1024**3
MAX_EVIDENCE_AGE = timedelta(minutes=10)
MAX_HOURLY_AGE = timedelta(hours=2)
MAX_DAILY_SECONDARY_AGE = timedelta(hours=26)
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _timestamp(value: object, *, field: str, now: datetime, maximum: timedelta) -> str:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} timestamp must include a timezone")
    parsed = parsed.astimezone(UTC)
    age = now - parsed
    if age < -timedelta(minutes=1) or age > maximum:
        raise ValueError(f"{field} evidence is stale or from the future")
    return parsed.isoformat()


def _nonnegative_int(value: object, *, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _image_ids(value: object, *, field: str) -> set[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field} image IDs must be a list")
    normalized = {str(item or "").strip().lower() for item in value}
    if (
        not normalized
        or len(normalized) != len(value)
        or any(not _IMAGE_ID.fullmatch(item) for item in normalized)
    ):
        raise ValueError(f"{field} image identity is incomplete")
    return normalized


def clean_image_ids(values: Iterable[str], *, field: str) -> set[str]:
    normalized = {str(value or "").strip().lower() for value in values}
    if not normalized or any(not _IMAGE_ID.fullmatch(value) for value in normalized):
        raise ValueError(f"{field} image identity is incomplete")
    return normalized


def _backup(
    value: object,
    *,
    field: str,
    now: datetime,
    maximum: timedelta,
    expected_target_sha256: str,
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("complete") is not True:
        raise ValueError(f"{field} backup evidence is incomplete")
    reference = str(value.get("reference") or "").strip()
    kind = str(value.get("kind") or "").strip()
    target_sha256 = str(value.get("target_sha256") or "").strip().lower()
    if not reference or reference.casefold().endswith((".partial", ".tmp")):
        raise ValueError(f"{field} backup reference is incomplete")
    if target_sha256 != expected_target_sha256:
        raise ValueError(f"{field} backup does not bind the approved production target")
    normalized = {
        "completed_at": _timestamp(
            value.get("completed_at"), field=field, now=now, maximum=maximum
        ),
        "reference": reference,
        "kind": kind,
        "target_sha256": target_sha256,
        "complete": True,
    }
    if kind == "provider_record":
        provider = str(value.get("provider") or "").strip()
        backup_id = str(value.get("backup_id") or "").strip()
        if not provider or not backup_id or value.get("provider_verified") is not True:
            raise ValueError(f"{field} provider backup is not verified")
        return {
            **normalized,
            "provider": provider,
            "backup_id": backup_id,
            "provider_verified": True,
        }
    if kind != "export":
        raise ValueError(f"{field} backup kind must be provider_record or export")
    size = _nonnegative_int(value.get("bytes"), field=f"{field} backup bytes")
    digest = str(value.get("sha256") or "").strip().lower()
    if (
        size <= 0
        or not _SHA256.fullmatch(digest)
        or value.get("readback_verified") is not True
    ):
        raise ValueError(f"{field} export backup readback is incomplete")
    return {
        **normalized,
        "bytes": size,
        "sha256": digest,
        "readback_verified": True,
    }


def validate_production_deploy_gate(
    payload: object,
    *,
    expected_current_image_ids: Iterable[str],
    expected_rollback_image_ids: Iterable[str],
    required_service_images: Mapping[str, str],
    required_rollback_service_images: Mapping[str, str],
    expected_backup_target_sha256: str,
    expected_candidate_image_ids: Iterable[str] = (),
    expected_operation: str = "deployment",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fail closed unless live evidence satisfies every deployment gate."""

    if not isinstance(payload, Mapping) or payload.get("schema") != SCHEMA:
        raise ValueError(f"production deploy gate schema must equal {SCHEMA}")
    if payload.get("ready") is not True:
        raise ValueError("production deploy gate is not ready")
    if expected_operation not in {"deployment", "version_floor"}:
        raise ValueError("unsupported production gate operation")
    if payload.get("operation", "deployment") != expected_operation:
        raise ValueError("production gate operation does not match the caller")
    floor_only = expected_operation == "version_floor"
    checked_at = (now or datetime.now(UTC)).astimezone(UTC)
    approved_backup_target = str(expected_backup_target_sha256 or "").strip().lower()
    if not _SHA256.fullmatch(approved_backup_target):
        raise ValueError("expected backup target SHA-256 is invalid")
    captured_at = _timestamp(
        payload.get("captured_at"),
        field="production deploy gate",
        now=checked_at,
        maximum=MAX_EVIDENCE_AGE,
    )
    root_total = _nonnegative_int(payload.get("root_total_bytes"), field="root total")
    root_free = _nonnegative_int(payload.get("root_free_bytes"), field="root free")
    root_usage = _nonnegative_int(payload.get("root_usage_percent"), field="root usage percent")
    projected_bytes = _nonnegative_int(
        payload.get("projected_deploy_bytes"), field="projected deployment bytes"
    )
    projected_free = _nonnegative_int(
        payload.get("projected_post_deploy_free_bytes"),
        field="projected post-deploy free",
    )
    backup_dir_bytes = _nonnegative_int(
        payload.get("backup_dir_bytes"), field="backup directory bytes"
    )
    if root_total <= 0 or root_free > root_total or root_usage > 100:
        raise ValueError("root filesystem evidence is inconsistent")
    calculated_usage = round((root_total - root_free) * 100 / root_total)
    if abs(calculated_usage - root_usage) > 1:
        raise ValueError("root filesystem evidence is inconsistent")
    minimum_free = MIN_FLOOR_FREE_BYTES if floor_only else MIN_ROOT_FREE_BYTES
    maximum_usage = MAX_FLOOR_USAGE_PERCENT if floor_only else MAX_ROOT_USAGE_PERCENT
    if root_free < minimum_free or root_usage > maximum_usage:
        raise ValueError("root filesystem does not satisfy the deployment gate")
    if floor_only and projected_bytes < MIN_FLOOR_OPERATION_BYTES:
        raise ValueError("version floor requires at least 1 GiB operation reserve")
    if projected_free != root_free - projected_bytes:
        raise ValueError("projected post-deploy free space is inconsistent")
    if projected_free < MIN_PROJECTED_FREE_BYTES:
        raise ValueError("projected post-deploy free space is below 12 GiB")
    if backup_dir_bytes > MAX_BACKUP_DIR_BYTES:
        raise ValueError("server backup directory exceeds 3 GiB")

    backups = payload.get("backups")
    if not isinstance(backups, Mapping) or set(backups) != {"hourly", "daily_secondary"}:
        raise ValueError("hourly and daily secondary backup evidence is required")
    normalized_backups = {
        "hourly": _backup(
            backups["hourly"],
            field="hourly",
            now=checked_at,
            maximum=MAX_HOURLY_AGE,
            expected_target_sha256=approved_backup_target,
        ),
        "daily_secondary": _backup(
            backups["daily_secondary"],
            field="daily secondary",
            now=checked_at,
            maximum=MAX_DAILY_SECONDARY_AGE,
            expected_target_sha256=approved_backup_target,
        ),
    }

    images = payload.get("images")
    if not isinstance(images, Mapping) or set(images) not in (
        {"current", "rollback", "installed"},
        {"current", "rollback", "candidate", "installed"},
    ):
        raise ValueError("current, rollback and installed image evidence is required")
    current = _image_ids(images["current"], field="current")
    rollback = _image_ids(images["rollback"], field="rollback")
    installed = _image_ids(images["installed"], field="installed")
    expected_current = clean_image_ids(expected_current_image_ids, field="expected current")
    expected_rollback = clean_image_ids(expected_rollback_image_ids, field="expected rollback")
    approved_candidates = tuple(expected_candidate_image_ids)
    if floor_only and (approved_candidates or "candidate" in images):
        raise ValueError("version floor cannot introduce a candidate image")
    expected_candidate = (
        clean_image_ids(approved_candidates, field="expected candidate")
        if approved_candidates
        else set()
    )
    candidate = (
        _image_ids(images["candidate"], field="candidate") if "candidate" in images else set()
    )
    if candidate != expected_candidate:
        raise ValueError("candidate image identity does not match approval")
    if current != expected_current or rollback != expected_rollback:
        raise ValueError("current or rollback image identity does not match approval")
    if (
        current & rollback
        or candidate & (current | rollback)
        or installed != current | rollback | candidate
    ):
        raise ValueError(
            "installed images must equal disjoint current plus rollback and candidate sets"
            if candidate
            else "installed images must equal disjoint current plus rollback sets"
        )

    raw_bindings = payload.get("service_images")
    if not isinstance(raw_bindings, Mapping):
        raise ValueError("service image bindings are missing")
    required = {
        str(service): next(iter(clean_image_ids([image], field=f"{service} expected")))
        for service, image in required_service_images.items()
    }
    for service, expected in required.items():
        actual = str(raw_bindings.get(service) or "").strip().lower()
        if actual != expected or actual not in current:
            raise ValueError(f"service image binding mismatch: {service}")
    raw_rollback_bindings = payload.get("rollback_service_images")
    if not isinstance(raw_rollback_bindings, Mapping):
        raise ValueError("rollback service image bindings are missing")
    required_rollback = {
        str(service): next(
            iter(clean_image_ids([image], field=f"{service} rollback expected"))
        )
        for service, image in required_rollback_service_images.items()
    }
    for service, expected in required_rollback.items():
        actual = str(raw_rollback_bindings.get(service) or "").strip().lower()
        if actual != expected or actual not in rollback:
            raise ValueError(f"rollback service image binding mismatch: {service}")

    return {
        "schema": SCHEMA,
        "operation": expected_operation,
        "captured_at": captured_at,
        "root_total_bytes": root_total,
        "root_free_bytes": root_free,
        "root_usage_percent": root_usage,
        "projected_deploy_bytes": projected_bytes,
        "projected_post_deploy_free_bytes": projected_free,
        "backup_dir_bytes": backup_dir_bytes,
        "backups": normalized_backups,
        "images": {
            "current": sorted(current),
            "rollback": sorted(rollback),
            **({"candidate": sorted(candidate)} if candidate else {}),
            "installed": sorted(installed),
        },
        "service_images": {service: required[service] for service in sorted(required)},
        "rollback_service_images": {
            service: required_rollback[service] for service in sorted(required_rollback)
        },
        "ready": True,
    }


def load_production_deploy_gate(
    path: Path | None,
    *,
    expected_sha256: str,
    expected_current_image_ids: Iterable[str],
    expected_rollback_image_ids: Iterable[str],
    required_service_images: Mapping[str, str],
    required_rollback_service_images: Mapping[str, str],
    expected_backup_target_sha256: str,
    expected_candidate_image_ids: Iterable[str] = (),
    expected_operation: str = "deployment",
    now: datetime | None = None,
) -> dict[str, Any]:
    if path is None:
        raise SystemExit("--production-deploy-gate is required with --apply")
    approved_hash = str(expected_sha256 or "").strip().lower()
    if not _SHA256.fullmatch(approved_hash):
        raise ValueError("expected production deploy gate SHA-256 is invalid")
    resolved = path.expanduser().resolve()
    try:
        raw = resolved.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("production deploy gate evidence is unreadable") from exc
    actual_hash = hashlib.sha256(raw).hexdigest()
    if actual_hash != approved_hash:
        raise ValueError("production deploy gate bytes do not match approved SHA-256")
    normalized = validate_production_deploy_gate(
        payload,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        expected_candidate_image_ids=expected_candidate_image_ids,
        expected_operation=expected_operation,
        required_service_images=required_service_images,
        required_rollback_service_images=required_rollback_service_images,
        expected_backup_target_sha256=expected_backup_target_sha256,
        now=now,
    )
    return {**normalized, "path": str(resolved), "sha256": actual_hash, "bytes": len(raw)}


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--operation", choices=("deployment", "version_floor"),
                        default="deployment")
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--expected-current-image-id", action="append", required=True)
    parser.add_argument("--expected-rollback-image-id", action="append", required=True)
    parser.add_argument("--expected-candidate-image-id", action="append", default=[])
    parser.add_argument("--service-image", action="append", required=True)
    parser.add_argument("--rollback-service-image", action="append", required=True)
    parser.add_argument("--expected-backup-target-sha256", required=True)
    args = parser.parse_args(argv)
    bindings: dict[str, str] = {}
    for value in args.service_image:
        service, separator, image = value.partition("=")
        if not separator or not service.strip():
            raise SystemExit("--service-image must use SERVICE=sha256:IMAGE_ID")
        bindings[service.strip()] = image.strip()
    rollback_bindings: dict[str, str] = {}
    for value in args.rollback_service_image:
        service, separator, image = value.partition("=")
        if not separator or not service.strip():
            raise SystemExit("--rollback-service-image must use SERVICE=sha256:IMAGE_ID")
        rollback_bindings[service.strip()] = image.strip()
    result = load_production_deploy_gate(
        args.evidence,
        expected_operation=args.operation,
        expected_sha256=args.expected_sha256,
        expected_current_image_ids=args.expected_current_image_id,
        expected_rollback_image_ids=args.expected_rollback_image_id,
        expected_candidate_image_ids=args.expected_candidate_image_id,
        required_service_images=bindings,
        required_rollback_service_images=rollback_bindings,
        expected_backup_target_sha256=args.expected_backup_target_sha256,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
