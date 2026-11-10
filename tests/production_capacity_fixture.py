"""Synthetic-only capacity fixture. Never production evidence or acceptance."""
import hashlib
import json
from datetime import datetime, timedelta


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def with_capacity(payload):
    """Attach complete same-sample synthetic remaining-peak inputs."""
    gib = 1024**3
    captured = datetime.fromisoformat(payload["captured_at"])
    sample = {
        "filesystem_id": "1" * 64, "mount": "/", "stage": "before_switch",
        "captured_at": payload["captured_at"],
        "total_bytes": payload["root_total_bytes"],
        "used_bytes": payload["root_total_bytes"] - payload["root_free_bytes"],
        "free_bytes": payload["root_free_bytes"],
        "available_bytes": payload["root_free_bytes"],
        "path_filesystems": dict.fromkeys(("root", "docker", "staging", "temporary", "backup"), "1" * 64),
    }
    artifacts = {
        role: {"image_id": image, "archive_sha256": digest * 64,
               "archive_allocated_bytes": 100, "new_layer_bytes": 200,
               "load_temporary_bytes": 300, "archive_present": True, "image_present": True}
        for role, image, digest in (
            ("candidate", payload["images"].get("candidate", payload["images"]["current"])[0], "2"),
            ("recovery", payload["images"]["rollback"][0], "3"))
    }
    payload.update(filesystem=sample, sample_stage="before_switch", required_state_sha256="4" * 64,
        capacity={"schema": "costflow.remaining_peak_budget.v1", "stage": "before_switch",
            "filesystem_id": sample["filesystem_id"], "captured_at": payload["captured_at"],
            "sample_sha256": fingerprint(sample), "inventory_sha256": "5" * 64,
            "measurement_evidence_sha256": "6" * 64, "assumptions_review_sha256": "7" * 64,
            "load_order": ["recovery", "candidate"], "artifacts": artifacts,
            "allowances": {"docker_metadata_bytes": 0, "runtime_growth_bytes": 2 * gib,
                           "recovery_extra_bytes": 0, "new_backup_bytes": 0},
            "lock": {"path": "/home/ubuntu/.costflow-production-write.lock", "owner_sha256": "8" * 64,
                     "held": True, "acquired_at": payload["captured_at"]},
            "independent_backup_window": {"schedule_evidence_sha256": "a" * 64,
                "process_checked_at": payload["captured_at"], "process_active": False,
                "transaction_deadline": (captured + timedelta(hours=1)).isoformat(),
                "next_start_at": (captured + timedelta(hours=2)).isoformat(),
                "remaining_worst_case_seconds": 600},
            "recovery_backup": "hourly",
            "backup_coverage": {name: {"backup_sha256": fingerprint(backup),
                "covers_state_sha256": "4" * 64, "readback_verified": True}
                for name, backup in payload["backups"].items() if name == "hourly"},
            "remaining_peak_bytes": payload["projected_deploy_bytes"]})
    return payload
