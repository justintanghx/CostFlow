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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc  # noqa: UP017 -- production Python 3.10 has no datetime.UTC.

SCHEMA = "costflow.production_deploy_gate.v1"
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
_MAX_BYTES = 2**63 - 1
CAPACITY_SCHEMA = "costflow.remaining_peak_budget.v1"
CAPACITY_STAGES = ("before_stage", "before_recovery_load", "before_candidate_load", "before_switch")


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


def _capacity_bytes(value: object, field: str) -> int:
    result = _nonnegative_int(value, field=field)
    if result > _MAX_BYTES:
        raise ValueError(f"{field} exceeds supported byte range")
    return result


def _fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def validate_remaining_capacity(payload: Mapping[str, Any], *, now: datetime,
                                expected_incumbent_recovery: str | None = None,
                                restored_candidate: str | None = None) -> dict[str, Any]:
    """Validate one real same-mount sample and its remaining serial-operation peak.

    This never collects evidence or accepts its own output. The enclosing gate
    hash must still bind independently reviewed artifacts, measurements and
    assumptions. Required new backups must finish separately before this flow.
    """
    sample, budget = payload.get("filesystem"), payload.get("capacity")
    if not isinstance(sample, Mapping) or not isinstance(budget, Mapping):
        raise ValueError("complete filesystem sample and remaining capacity budget are required")
    if budget.get("schema") != CAPACITY_SCHEMA or budget.get("stage") not in CAPACITY_STAGES:
        raise ValueError("capacity schema or stage is invalid")
    stage = budget["stage"]
    filesystem_id = str(sample.get("filesystem_id") or "")
    paths = sample.get("path_filesystems")
    if (not _SHA256.fullmatch(filesystem_id) or sample.get("mount") != "/"
        or not isinstance(paths, Mapping)
        or set(paths) != {"root", "docker", "staging", "temporary", "backup"}
        or set(paths.values()) != {filesystem_id}
        or budget.get("filesystem_id") != filesystem_id
        or sample.get("stage") != stage
        or payload.get("sample_stage") != stage
        or sample.get("captured_at") != payload.get("captured_at")
        or budget.get("captured_at") != sample.get("captured_at")
        or budget.get("sample_sha256") != _fingerprint(sample)):
        raise ValueError("capacity mount, stage or sample binding is inconsistent")
    captured = _timestamp(sample.get("captured_at"), field="capacity", now=now,
                          maximum=MAX_EVIDENCE_AGE)
    total, used, free, available = (
        _capacity_bytes(sample.get(key), key)
        for key in ("total_bytes", "used_bytes", "free_bytes", "available_bytes")
    )
    if (total <= 0 or total != used + free or not 0 <= available <= free <= total
        or payload.get("root_total_bytes") != total
        or payload.get("root_free_bytes") != available):
        raise ValueError("root filesystem free/available evidence is inconsistent")
    usage = _nonnegative_int(payload.get("root_usage_percent"), field="root usage percent")
    df_usage = (used * 100 + used + available - 1) // (used + available) if used + available else 100
    if usage > 100 or abs(usage - df_usage) > 1:
        raise ValueError("root filesystem df usage evidence is inconsistent")
    for key in ("inventory_sha256", "measurement_evidence_sha256", "assumptions_review_sha256"):
        if not _SHA256.fullmatch(str(budget.get(key) or "")):
            raise ValueError(f"capacity {key} is missing")
    if budget.get("load_order") != ["recovery", "candidate"]:
        raise ValueError("capacity requires the reviewed serial import order")
    artifacts = budget.get("artifacts")
    if not isinstance(artifacts, Mapping) or set(artifacts) != {"candidate", "recovery"}:
        raise ValueError("capacity requires exact candidate and recovery artifact bindings")
    images = payload.get("images")
    if not isinstance(images, Mapping):
        raise ValueError("capacity installed image snapshot is missing")
    installed = _image_ids(images.get("installed"), field="capacity installed")
    observed_incumbent = payload.get("verified_incumbent_recovery_config_id")
    if observed_incumbent != expected_incumbent_recovery:
        raise ValueError("capacity incumbent recovery binding is not approved")
    if expected_incumbent_recovery is not None and (
        expected_incumbent_recovery not in installed
        or expected_incumbent_recovery not in _image_ids(images.get("current"), field="capacity current")
        or not isinstance(artifacts["recovery"], Mapping)
        or artifacts["recovery"].get("image_id") != expected_incumbent_recovery
    ):
        raise ValueError("capacity proof does not retain the exact current incumbent")
    if restored_candidate is not None and (
        expected_incumbent_recovery is None or restored_candidate == expected_incumbent_recovery
        or not isinstance(artifacts["candidate"], Mapping)
        or restored_candidate != artifacts["candidate"].get("image_id")
        or restored_candidate not in installed
    ):
        raise ValueError("Restored attempt does not bind the installed candidate")
    archives = layers = temporary = 0
    for role, item in artifacts.items():
        if (not isinstance(item, Mapping)
            or not _SHA256.fullmatch(str(item.get("archive_sha256") or ""))
            or not _IMAGE_ID.fullmatch(str(item.get("image_id") or ""))):
            raise ValueError("capacity artifact identity is incomplete")
        archive = _capacity_bytes(item.get("archive_allocated_bytes"), "archive allocated")
        layer = _capacity_bytes(item.get("new_layer_bytes"), "new unique layers")
        temp = _capacity_bytes(item.get("load_temporary_bytes"), "serial import temporary")
        if not archive or not temp:
            raise ValueError("capacity artifact sizes are incomplete")
        archive_present = restored_candidate is not None or stage != "before_stage"
        image_present = restored_candidate is not None or stage == "before_switch" or (
            role == "recovery" and (stage == "before_candidate_load" or expected_incumbent_recovery is not None)
        )
        if item.get("archive_present") is not archive_present or item.get("image_present") is not image_present:
            raise ValueError("capacity artifact presence conflicts with sampled stage")
        if (item["image_id"] in installed) is not image_present:
            raise ValueError("capacity loaded image identity conflicts with installed snapshot")
        if not archive_present:
            archives += archive
        if not image_present:
            layers += layer
            temporary = max(temporary, temp)
    allowances = budget.get("allowances")
    keys = {"docker_metadata_bytes", "runtime_growth_bytes", "recovery_extra_bytes", "new_backup_bytes"}
    if not isinstance(allowances, Mapping) or set(allowances) != keys:
        raise ValueError("capacity growth, backup and recovery allowances are incomplete")
    amounts = {key: _capacity_bytes(allowances[key], key) for key in keys}
    if (not amounts["runtime_growth_bytes"] or
        (stage != "before_switch" and not amounts["docker_metadata_bytes"]) or
        (stage == "before_switch" and amounts["docker_metadata_bytes"] != 0)):
        raise ValueError("capacity metadata and runtime growth must be accounted")
    # Existing completed backups cost zero new output only with fresh accepted
    # latest-state coverage and the same lock through staging/load/switch.
    lock, coverage = budget.get("lock"), budget.get("backup_coverage")
    selected_backup = budget.get("recovery_backup")
    state = str(payload.get("required_state_sha256") or "")
    if (amounts["new_backup_bytes"] != 0 or not _SHA256.fullmatch(state)
        or not isinstance(lock, Mapping) or not isinstance(coverage, Mapping)
        or selected_backup not in {"hourly", "daily_secondary"}
        or set(coverage) != {selected_backup}
        or lock.get("path") != "/home/ubuntu/.costflow-production-write.lock"
        or not _SHA256.fullmatch(str(lock.get("owner_sha256") or ""))
        or lock.get("held") is not True):
        raise ValueError("capacity needs same-lock completed backup coverage; finish required backups first")
    # The observation must be fresh, but an uninterrupted lock may legitimately
    # span several fresh phase observations. Its acquisition is not a sample TTL.
    acquired = _timestamp(lock.get("acquired_at"), field="production lock", now=now,
                          maximum=timedelta.max)
    acquired_at = datetime.fromisoformat(acquired)
    if acquired_at > now or acquired_at > datetime.fromisoformat(captured):
        raise ValueError("production lock acquisition is future or after the capacity sample")
    # The separate 03:00 Asia/Shanghai cf-backup.sh does not share this flock.
    # Zero output is unsafe unless a fresh process check plus a reviewed bounded
    # transaction/recovery window ends before its next scheduled start.
    window = budget.get("independent_backup_window")
    if (not isinstance(window, Mapping)
        or not _SHA256.fullmatch(str(window.get("schedule_evidence_sha256") or ""))
        or window.get("process_checked_at") != sample.get("captured_at")
        or window.get("process_active") is not False):
        raise ValueError("independent backup process/schedule evidence is missing")
    try:
        deadline = datetime.fromisoformat(str(window["transaction_deadline"]).replace("Z", "+00:00"))
        next_start = datetime.fromisoformat(str(window["next_start_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise ValueError("independent backup deadline is invalid") from exc
    worst_case = _capacity_bytes(window.get("remaining_worst_case_seconds"), "bounded transaction seconds")
    if (deadline.tzinfo is None or next_start.tzinfo is None or not worst_case
        or not now < deadline < next_start
        or worst_case >= (deadline - now).total_seconds()):
        raise ValueError("transaction/recovery can overlap independent backup; recompute or refuse")
    backups = payload.get("backups")
    if not isinstance(backups, Mapping):
        raise ValueError("capacity backup evidence is missing")
    record = coverage[selected_backup]
    if (not isinstance(record, Mapping) or selected_backup not in backups
        or record.get("backup_sha256") != _fingerprint(backups[selected_backup])
        or record.get("covers_state_sha256") != state
        or record.get("readback_verified") is not True):
        raise ValueError("capacity selected completed backup does not cover required latest state")
    remaining = archives + layers + temporary + sum(amounts.values())
    _capacity_bytes(remaining, "calculated remaining peak")
    if (budget.get("remaining_peak_bytes") != remaining
        or type(budget.get("remaining_peak_bytes")) is not int
        or payload.get("projected_deploy_bytes") != remaining
        or payload.get("projected_post_deploy_free_bytes") != available - remaining):
        raise ValueError("remaining peak or projected free space is inconsistent")
    if available - remaining < MIN_PROJECTED_FREE_BYTES:
        raise ValueError("remaining peak would leave less than 12 GiB available")
    return {"stage": stage, "remaining_peak_bytes": remaining,
            "filesystem_id": filesystem_id, "sample_sha256": budget["sample_sha256"],
            "warnings": ["root filesystem utilization exceeds 65%; byte reserve passes"] if usage > MAX_ROOT_USAGE_PERCENT else []}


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


def validate_retained_approval(expected_ids: Iterable[str], approval: object,
                              expected_sha256: str) -> set[str]:
    """Independent reviewed retention evidence, never rollback eligibility.

    The direct validator binds canonical JSON bytes; the file loader separately
    binds the actual approval file bytes to the caller's approved hash.
    """
    expected = tuple(expected_ids)
    if not expected:
        if approval is not None or expected_sha256:
            raise ValueError("retained approval supplied without approved retained identities")
        return set()
    retained = clean_image_ids(expected, field="approved retained")
    if (len(retained) != len(expected) or not isinstance(approval, Mapping)
        or not _SHA256.fullmatch(str(expected_sha256))
        or _fingerprint(approval) != expected_sha256
        or approval.get("schema") != "costflow.retained_image_approval.v1"
        or approval.get("scope") != "retain-only-not-rollback"
        or not _SHA256.fullmatch(str(approval.get("source_inventory_sha256") or ""))
        or not str(approval.get("review_reference") or "").strip()):
        raise ValueError("independent retained image approval is missing or mismatched")
    rows = approval.get("images")
    if (not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows)
        or len(rows) != len(retained) or {row.get("image_id") for row in rows} != retained
        or any(row.get("category") not in {"historical", "stopped-service"}
               or not str(row.get("reason") or "").strip()
               or row.get("rollback_eligible") is not False for row in rows)):
        raise ValueError("retained identities/categories are incomplete or claim rollback eligibility")
    return retained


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
    expected_retained_image_ids: Iterable[str] = (),
    retained_approval: object = None,
    expected_retained_approval_sha256: str = "",
    expected_incumbent_recovery: str | None = None,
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
    observed_incumbent = payload.get("verified_incumbent_recovery_config_id")
    if (observed_incumbent != expected_incumbent_recovery
        or "verified_incumbent_recovery_config_id" in payload and expected_incumbent_recovery is None
        or expected_incumbent_recovery is not None and (
            floor_only or type(expected_incumbent_recovery) is not str
            or not _IMAGE_ID.fullmatch(expected_incumbent_recovery))):
        raise ValueError("verified incumbent recovery binding is not approved")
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
    capacity = None
    if floor_only:
        # The separate version-floor operation retains its existing rules.
        if root_total <= 0 or root_free > root_total or root_usage > 100:
            raise ValueError("root filesystem evidence is inconsistent")
        calculated_usage = round((root_total - root_free) * 100 / root_total)
        if abs(calculated_usage - root_usage) > 1:
            raise ValueError("root filesystem evidence is inconsistent")
        if root_free < MIN_FLOOR_FREE_BYTES or root_usage > MAX_FLOOR_USAGE_PERCENT:
            raise ValueError("root filesystem does not satisfy the deployment gate")
        if projected_bytes < MIN_FLOOR_OPERATION_BYTES:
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

    if not floor_only:
        capacity = validate_remaining_capacity(payload, now=checked_at,
                                              expected_incumbent_recovery=expected_incumbent_recovery)

    images = payload.get("images")
    if (not isinstance(images, Mapping)
        or not {"current", "rollback", "installed"} <= set(images)
        or set(images) - {"current", "rollback", "candidate", "installed", "retained"}):
        raise ValueError("current, rollback and installed image evidence is required")
    current = _image_ids(images["current"], field="current")
    rollback = _image_ids(images["rollback"], field="rollback")
    installed = _image_ids(images["installed"], field="installed")
    retained = _image_ids(images["retained"], field="retained") if "retained" in images else set()
    approved_retained = validate_retained_approval(
        expected_retained_image_ids, retained_approval, expected_retained_approval_sha256)
    if retained != approved_retained:
        raise ValueError("retained image identities do not match independent approval")
    if floor_only and retained:
        raise ValueError("version floor cannot introduce the deployment retained category")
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
    if expected_incumbent_recovery is not None and expected_incumbent_recovery not in current:
        raise ValueError("verified incumbent recovery is not observed as current")
    if capacity is not None:
        artifacts = payload["capacity"]["artifacts"]
        # A successor has its separately approved candidate role. The retained
        # legacy deployment shape instead names its approved current target.
        # Neither form can borrow an unrelated retained image's space budget.
        allowed_recovery = rollback if expected_incumbent_recovery is None else {expected_incumbent_recovery}
        if (artifacts["candidate"]["image_id"] not in (candidate or current)
            or artifacts["recovery"]["image_id"] not in allowed_recovery):
            raise ValueError("capacity artifacts do not match approved deployment and rollback roles")
    if (
        current & rollback
        or candidate & (current | rollback)
        or retained & (current | rollback | candidate)
        or installed != current | rollback | candidate | retained
    ):
        raise ValueError(
            "installed images must equal disjoint current plus rollback, candidate and approved retained sets"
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
        if actual != expected or (
            actual not in rollback and (
                actual != expected_incumbent_recovery or required.get(service) != actual
                or raw_bindings.get(service) != actual
            )
        ):
            raise ValueError(f"rollback service image binding mismatch: {service}")
    if expected_incumbent_recovery is not None and {
        key for key, value in raw_rollback_bindings.items() if value == expected_incumbent_recovery
    } != {key for key, value in required_rollback.items() if value == expected_incumbent_recovery}:
        raise ValueError("unreviewed service aliases the verified incumbent")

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
        **({"capacity": capacity} if capacity is not None else {}),
        "backups": normalized_backups,
        "images": {
            "current": sorted(current),
            "rollback": sorted(rollback),
            **({"candidate": sorted(candidate)} if candidate else {}),
            **({"retained": sorted(retained)} if retained else {}),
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
    expected_retained_image_ids: Iterable[str] = (),
    retained_approval_path: Path | None = None,
    expected_retained_approval_sha256: str = "",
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
    approval = None
    if retained_approval_path is not None:
        approval_raw = retained_approval_path.read_bytes()
        if (not _SHA256.fullmatch(expected_retained_approval_sha256)
            or hashlib.sha256(approval_raw).hexdigest() != expected_retained_approval_sha256):
            raise ValueError("independent retained approval file hash mismatch")
        approval = json.loads(approval_raw.decode("utf-8"))
    elif expected_retained_approval_sha256:
        raise ValueError("independent retained approval file is missing")
    normalized = validate_production_deploy_gate(
        payload,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        expected_candidate_image_ids=expected_candidate_image_ids,
        expected_operation=expected_operation,
        expected_retained_image_ids=expected_retained_image_ids,
        retained_approval=approval,
        expected_retained_approval_sha256=_fingerprint(approval) if approval is not None else "",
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
    parser.add_argument("--expected-retained-image-id", action="append", default=[])
    parser.add_argument("--retained-approval", type=Path)
    parser.add_argument("--expected-retained-approval-sha256", default="")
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
        expected_retained_image_ids=args.expected_retained_image_id,
        retained_approval_path=args.retained_approval,
        expected_retained_approval_sha256=args.expected_retained_approval_sha256,
        required_service_images=bindings,
        required_rollback_service_images=rollback_bindings,
        expected_backup_target_sha256=args.expected_backup_target_sha256,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
