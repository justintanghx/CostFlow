from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from production_deploy_gate import (  # noqa: E402
    SCHEMA,
    load_production_deploy_gate,
    validate_production_deploy_gate,
)

NOW = datetime(2026, 9, 2, 8, 0, tzinfo=UTC)
CURRENT = "sha256:" + "a" * 64
ROLLBACK = "sha256:" + "b" * 64
CANDIDATE = "sha256:" + "c" * 64
BACKUP_TARGET = "9" * 64


def _payload() -> dict[str, object]:
    return {
        "schema": SCHEMA,
        "captured_at": "2026-09-02T07:55:00+00:00",
        "root_total_bytes": 40 * 1024**3,
        "root_free_bytes": 23 * 1024**3,
        "root_usage_percent": 43,
        "projected_deploy_bytes": 2 * 1024**3,
        "projected_post_deploy_free_bytes": 21 * 1024**3,
        "backup_dir_bytes": 200 * 1024**2,
        "backups": {
            "hourly": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-09-02T07:00:00+00:00",
                "reference": "/opt/costflow/backups/hourly/current.dump",
                "bytes": 123,
                "sha256": "1" * 64,
                "readback_verified": True,
                "complete": True,
            },
            "daily_secondary": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-09-02T01:30:00+00:00",
                "reference": "onedrive:CostFlow/daily/current.dump",
                "bytes": 456,
                "sha256": "2" * 64,
                "readback_verified": True,
                "complete": True,
            },
        },
        "images": {
            "current": [CURRENT],
            "rollback": [ROLLBACK],
            "installed": [CURRENT, ROLLBACK],
        },
        "service_images": {"business_api": CURRENT},
        "rollback_service_images": {"business_api": ROLLBACK},
        "ready": True,
    }


@pytest.mark.parametrize("case", ["valid", "wrong-caller", "missing-operation",
    "insufficient-free", "insufficient-reserve", "insufficient-after", "usage",
    "candidate", "stale-backup", "wrong-target"])
def test_floor_capacity_is_bounded_and_cannot_authorize_deployment(case):
    payload = _payload()
    payload.update(operation="version_floor", root_free_bytes=13 * 1024**3,
                   root_usage_percent=67, projected_deploy_bytes=1024**3,
                   projected_post_deploy_free_bytes=12 * 1024**3)
    operation = "version_floor"
    candidates = []
    if case == "wrong-caller":
        operation = "deployment"
    elif case == "missing-operation":
        payload.pop("operation")
    elif case == "insufficient-free":
        payload["root_free_bytes"] -= 1
        payload["projected_post_deploy_free_bytes"] -= 1
    elif case == "insufficient-reserve":
        payload["projected_deploy_bytes"] -= 1
        payload["projected_post_deploy_free_bytes"] += 1
    elif case == "insufficient-after":
        payload["projected_deploy_bytes"] += 1
        payload["projected_post_deploy_free_bytes"] -= 1
    elif case == "usage":
        payload["root_usage_percent"] = 68
    elif case == "candidate":
        candidates = [CANDIDATE]
        payload["images"]["candidate"] = candidates
        payload["images"]["installed"].append(CANDIDATE)
    elif case == "stale-backup":
        payload["backups"]["hourly"]["completed_at"] = "2026-09-02T05:00:00+00:00"
    elif case == "wrong-target":
        payload["backups"]["hourly"]["target_sha256"] = "8" * 64

    def validate():
        return validate_production_deploy_gate(payload,
            expected_current_image_ids=[CURRENT], expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            expected_candidate_image_ids=candidates, expected_operation=operation, now=NOW)

    if case == "valid":
        assert validate()["operation"] == "version_floor"
        # Relabeling as deployment still cannot lower the deployment thresholds.
        payload["operation"] = operation = "deployment"
        with pytest.raises(ValueError, match="root filesystem"):
            validate()
    else:
        with pytest.raises(ValueError):
            validate()


def test_gate_accepts_fresh_exact_disk_backup_and_image_evidence() -> None:
    result = validate_production_deploy_gate(
        _payload(),
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )

    assert result["ready"] is True
    assert result["images"]["installed"] == [CURRENT, ROLLBACK]


def test_ten_service_gate_requires_every_current_and_rollback_binding() -> None:
    reference = json.loads((ROOT / "deployment/server-reference/runtime.reference.json").read_text())
    inputs = sorted({service["image"]["input"] for service in reference["services"].values()})
    current = {name: "sha256:" + f"{index:064x}" for index, name in enumerate(inputs, 1)}
    rollback = {name: "sha256:" + f"{index:064x}" for index, name in enumerate(inputs, 101)}
    services = {name: current[service["image"]["input"]] for name, service in reference["services"].items()}
    old_services = {name: rollback[service["image"]["input"]] for name, service in reference["services"].items()}
    payload = _payload()
    payload.update(images={"current": list(current.values()), "rollback": list(rollback.values()),
                           "installed": list(current.values()) + list(rollback.values())},
                   service_images=services, rollback_service_images=dict(old_services))
    arguments = {"expected_current_image_ids": current.values(), "expected_rollback_image_ids": rollback.values(),
                 "required_service_images": services, "required_rollback_service_images": old_services,
                 "expected_backup_target_sha256": BACKUP_TARGET, "now": NOW}
    result = validate_production_deploy_gate(payload, **arguments)
    assert len(result["service_images"]) == len(result["rollback_service_images"]) == 10
    assert len(result["images"]["current"]) == len(result["images"]["rollback"]) == 8
    assert services["business_api"] == services["projection_job_executor"] == services["diagnostics_retention"]
    payload["rollback_service_images"].pop("supavisor")
    with pytest.raises(ValueError, match="rollback service image binding mismatch: supavisor"):
        validate_production_deploy_gate(payload, **arguments)


def test_gate_accepts_separate_current_rollback_and_approved_candidate() -> None:
    payload = _payload()
    payload["images"]["candidate"] = [CANDIDATE]
    payload["images"]["installed"].append(CANDIDATE)

    result = validate_production_deploy_gate(
        payload,
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        expected_candidate_image_ids=[CANDIDATE],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )

    assert result["images"] == {
        "current": [CURRENT],
        "rollback": [ROLLBACK],
        "candidate": [CANDIDATE],
        "installed": [CURRENT, ROLLBACK, CANDIDATE],
    }


@pytest.mark.parametrize(
    "case", ["unapproved", "overlap-current", "overlap-rollback", "missing", "extra", "absent"]
)
def test_gate_rejects_nonexact_or_overlapping_candidate_sets(case: str) -> None:
    payload = _payload()
    payload["images"]["candidate"] = [CANDIDATE]
    payload["images"]["installed"].append(CANDIDATE)
    expected_candidates = [CANDIDATE]
    if case == "unapproved":
        expected_candidates = []
    elif case in {"overlap-current", "overlap-rollback"}:
        candidate = CURRENT if case == "overlap-current" else ROLLBACK
        payload["images"]["candidate"] = [candidate]
        payload["images"]["installed"] = [CURRENT, ROLLBACK]
        expected_candidates = [candidate]
    elif case == "missing":
        payload["images"]["installed"].remove(CANDIDATE)
    elif case == "extra":
        payload["images"]["installed"].append("sha256:" + "d" * 64)
    elif case == "absent":
        payload["images"].pop("candidate")

    with pytest.raises(ValueError):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            expected_candidate_image_ids=expected_candidates,
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def test_gate_accepts_verified_provider_backup_record_without_dump_hash() -> None:
    payload = _payload()
    payload["backups"]["hourly"] = {
        "kind": "provider_record",
        "target_sha256": BACKUP_TARGET,
        "completed_at": "2026-09-02T07:00:00+00:00",
        "reference": "tencent:backup/snapshot-123",
        "provider": "tencent-cloud",
        "backup_id": "snapshot-123",
        "provider_verified": True,
        "complete": True,
    }

    result = validate_production_deploy_gate(
        payload,
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )
    assert result["backups"]["hourly"]["kind"] == "provider_record"


def test_gate_rejects_backup_for_a_different_production_target() -> None:
    payload = _payload()
    payload["backups"]["hourly"]["target_sha256"] = "8" * 64

    with pytest.raises(ValueError, match="approved production target"):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("root_free_bytes", 14 * 1024**3, "root filesystem"),
        ("root_usage_percent", 66, "root filesystem"),
        ("projected_post_deploy_free_bytes", 11 * 1024**3, "inconsistent"),
        ("backup_dir_bytes", 4 * 1024**3, "exceeds 3 GiB"),
    ],
)
def test_gate_rejects_storage_failures(field: str, value: int, message: str) -> None:
    payload = _payload()
    payload[field] = value
    with pytest.raises(ValueError, match=message):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def test_gate_rejects_stale_backup_and_wrong_rollback() -> None:
    payload = _payload()
    payload["backups"]["hourly"]["completed_at"] = "2026-09-02T05:00:00+00:00"
    with pytest.raises(ValueError, match="hourly evidence is stale"):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )

    payload = _payload()
    with pytest.raises(ValueError, match="does not match approval"):
        validate_production_deploy_gate(
            payload,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=["sha256:" + "c" * 64],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )


def test_loader_binds_exact_evidence_bytes(tmp_path: Path) -> None:
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    result = load_production_deploy_gate(
        path,
        expected_sha256=digest,
        expected_current_image_ids=[CURRENT],
        expected_rollback_image_ids=[ROLLBACK],
        required_service_images={"business_api": CURRENT},
        required_rollback_service_images={"business_api": ROLLBACK},
        expected_backup_target_sha256=BACKUP_TARGET,
        now=NOW,
    )
    assert result["sha256"] == digest

    with pytest.raises(ValueError, match="do not match approved"):
        load_production_deploy_gate(
            path,
            expected_sha256="d" * 64,
            expected_current_image_ids=[CURRENT],
            expected_rollback_image_ids=[ROLLBACK],
            required_service_images={"business_api": CURRENT},
            required_rollback_service_images={"business_api": ROLLBACK},
            expected_backup_target_sha256=BACKUP_TARGET,
            now=NOW,
        )
