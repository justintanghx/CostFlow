"""Capacity admission for SFH with both exact recovery images kept resident."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from production_deploy_gate import (
    _IMAGE_ID,
    _SHA256,
    CAPACITY_SCHEMA,
    MAX_EVIDENCE_AGE,
    MAX_ROOT_USAGE_PERCENT,
    MIN_PROJECTED_FREE_BYTES,
    _capacity_bytes,
    _fingerprint,
    _image_ids,
    _nonnegative_int,
    _timestamp,
)


def validate_sfh_capacity(
    payload: Mapping[str, Any], *, now: datetime, resident_recoveries: Mapping[str, str]
) -> dict[str, Any]:
    """Validate one real same-mount sample and its remaining serial-operation peak.

    This never collects evidence or accepts its own output. The enclosing gate
    hash must still bind independently reviewed artifacts, measurements and
    assumptions. Required new backups must finish separately before this flow.
    """
    sample, budget = payload.get("filesystem"), payload.get("capacity")
    if not isinstance(sample, Mapping) or not isinstance(budget, Mapping):
        raise ValueError("complete filesystem sample and remaining capacity budget are required")
    if budget.get("schema") != CAPACITY_SCHEMA or budget.get("stage") not in {"before_stage", "before_candidate_load", "before_switch"}:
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
    resident = resident_recoveries
    load_order = ["candidate"]
    if budget.get("load_order") != load_order:
        raise ValueError("capacity requires the reviewed serial import order")
    artifacts = budget.get("artifacts")
    if not isinstance(artifacts, Mapping) or set(artifacts) != set(load_order) | set(resident):
        raise ValueError("capacity requires exact candidate and recovery artifact bindings")
    images = payload.get("images")
    if not isinstance(images, Mapping):
        raise ValueError("capacity installed image snapshot is missing")
    installed = _image_ids(images.get("installed"), field="capacity installed")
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
        if role in resident:
            if (item["image_id"] != resident[role] or item["image_id"] not in installed
                or item.get("image_present") is not True or item.get("archive_present") is not False
                or item.get("resident_archive_verified") is not True or layer != 0):
                raise ValueError("resident recovery image or verified archive binding changed")
            continue
        archive_present = stage != "before_stage"
        image_present = stage == "before_switch"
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

