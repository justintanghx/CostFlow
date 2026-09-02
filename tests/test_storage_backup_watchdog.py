from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "admin_service" / "backup_watchdog.sh"
TRUST_POLICY_SHA256 = "7" * 64
GPG_RECIPIENT = "F" * 40
CLOUD_AUTHORITY_SIGNER = "E" * 40


def _extract_evidence_validator() -> str:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    return script.split("# COSTFLOW_WATCHDOG_EVIDENCE_VALIDATOR_BEGIN\n", maxsplit=1)[1].split(
        "# COSTFLOW_WATCHDOG_EVIDENCE_VALIDATOR_END", maxsplit=1
    )[0]


def _extract_logging_validator() -> str:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    return script.split("# COSTFLOW_WATCHDOG_LOGGING_VALIDATOR_BEGIN\n", maxsplit=1)[1].split(
        "# COSTFLOW_WATCHDOG_LOGGING_VALIDATOR_END", maxsplit=1
    )[0]


def _extract_journald_validator() -> str:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    return script.split("# COSTFLOW_WATCHDOG_JOURNALD_VALIDATOR_BEGIN\n", maxsplit=1)[1].split(
        "# COSTFLOW_WATCHDOG_JOURNALD_VALIDATOR_END", maxsplit=1
    )[0]


def _extract_all_running_logging_validator() -> str:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    return script.split("# COSTFLOW_WATCHDOG_ALL_RUNNING_LOGGING_VALIDATOR_BEGIN\n", maxsplit=1)[
        1
    ].split("# COSTFLOW_WATCHDOG_ALL_RUNNING_LOGGING_VALIDATOR_END", maxsplit=1)[0]


def _backup_status(kind: str, captured_at: datetime) -> dict[str, object]:
    destinations = ("cos",) if kind == "hourly" else ("cos", "onedrive")

    def component() -> dict[str, object]:
        return {
            "sha256": "1" * 64,
            "encrypted": True,
            "objects": {
                destination: {
                    "object": (f"remote:{kind}/backup-id/costflow-{kind}-{destination}.dump.gpg"),
                    "hash_readback_verified": True,
                }
                for destination in destinations
            },
        }

    components = {"database": component()}
    if kind == "daily":
        components["globals"] = component()
    return {
        "schema": "costflow.backup_status.v2",
        "kind": kind,
        "captured_at": captured_at.isoformat(),
        "encrypted": True,
        "gpg_recipient_fingerprint": GPG_RECIPIENT,
        "cloud_authority_evidence_sha256": "0" * 64,
        "cloud_authority_signature_sha256": "9" * 64,
        "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
        "cloud_authority": {
            "schema": "costflow.cloud_backup_authority.v1",
            "captured_at": (
                datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
            ).isoformat(),
            "valid_until": (
                datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(days=20)
            ).isoformat(),
            "fresh": True,
        },
        "components": components,
    }


def _restore_receipt(source: str, captured_at: datetime) -> dict[str, object]:
    return {
        "schema": "costflow.verified_restore_watchdog.v1",
        "source": source,
        "captured_at": captured_at.isoformat(),
        "ready": True,
        "environment_destroyed": True,
        "publisher_id": "restore-verifier-primary",
        "signature_sha256": "a" * 64,
        "envelope_sha256": "b" * 64,
        "trust_policy_sha256": TRUST_POLICY_SHA256,
    }


def _run_validator(
    tmp_path: Path,
    *,
    hourly: dict[str, object] | None = None,
    daily: dict[str, object] | None = None,
    cos: dict[str, object] | None = None,
    onedrive: dict[str, object] | None = None,
    expected_recipient: str = GPG_RECIPIENT,
    expected_signer: str = CLOUD_AUTHORITY_SIGNER,
) -> subprocess.CompletedProcess[str]:
    now = datetime.now(UTC)
    payloads = {
        "hourly.json": hourly or _backup_status("hourly", now - timedelta(minutes=5)),
        "daily.json": daily or _backup_status("daily", now - timedelta(hours=1)),
    }
    paths: list[str] = []
    for name, payload in payloads.items():
        path = tmp_path / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths.append(str(path))
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_evidence_validator(),
            *paths,
            json.dumps(cos or _restore_receipt("cos", now - timedelta(days=2))),
            json.dumps(onedrive or _restore_receipt("onedrive", now - timedelta(days=10))),
            TRUST_POLICY_SHA256,
            expected_recipient,
            expected_signer,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_watchdog_is_persistent_root_oneshot_with_external_failure_alert() -> None:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    service = (ROOT / "ops" / "systemd" / "costflow-storage-watchdog.service").read_text(
        encoding="utf-8"
    )
    timer = (ROOT / "ops" / "systemd" / "costflow-storage-watchdog.timer").read_text(
        encoding="utf-8"
    )
    env_example = (ROOT / "ops" / "systemd" / "costflow-backup.env.example").read_text(
        encoding="utf-8"
    )

    assert "Type=oneshot" in service
    assert "User=root" in service and "Group=root" in service
    assert "EnvironmentFile=/etc/costflow/backup.env" in service
    assert "ExecStart=/opt/costflow/backup_watchdog.sh" in service
    assert "TimeoutStartSec=" in service
    assert "OnFailure=costflow-backup-alert@%n" in service
    assert "OnFailure=costflow-backup-alert@%n.service" not in service
    assert "Wants=costflow-backup.timer" not in service
    assert "OnCalendar=*:0/15" in timer
    assert "Persistent=true" in timer
    assert "Unit=costflow-storage-watchdog.service" in timer

    assert '[[ "${EUID}" -eq 0 ]]' in script
    assert "${COSTFLOW_GPG_RECIPIENT^^}" in script
    assert "${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" in script
    assert "cloud authority signer must differ from the recovery encryption recipient" in script
    assert "legacy OneDrive cron must be absent" in script
    assert "systemctl show" in script
    assert "systemd-analyze --no-pager cat-config systemd/journald.conf" in script
    assert "effective journald SystemMaxUse must equal 512M" in script
    assert '"costflow-backup.timer"' in script
    assert "15 * 1024 * 1024 * 1024" in script
    assert "3 * 1024 * 1024 * 1024" in script
    assert "ROOT_USED * 100 > ROOT_TOTAL * 65" in script
    assert "docker image ls -a --no-trunc --quiet" in script
    assert "installed Docker image set differs from exact current plus rollback" in script
    assert "exactly five service log configurations are required" in script
    assert "docker ps --no-trunc --quiet" in script
    assert "one or more running containers have unbounded logging" in script
    assert "Docker daemon log rotation must equal 10m times 3" in script
    assert 'log_config.get("Type") != "json-file"' in script
    assert 'options.get("max-size") != "10m"' in script
    assert 'options.get("max-file") != "3"' in script
    assert "costflow.storage_watchdog_status.v1" in script
    assert '--status-path "$STATUS_PATH"' in script
    assert "sys.argv[12]" not in script
    assert '"$VALIDATOR_PYTHON" "$RESTORE_VALIDATOR"' in script
    assert "--expected-trust-policy-sha256" in script
    assert "cryptographically_verified" in script
    assert "receipt directory must not be writable by other users" in script
    assert "rm " not in script
    assert "docker system prune" not in script
    assert "docker image rm" not in script
    assert "find " not in script
    assert "sync " not in script

    for key in (
        "COSTFLOW_WATCHDOG_CURRENT_IMAGE_IDS",
        "COSTFLOW_WATCHDOG_ROLLBACK_IMAGE_IDS",
        "COSTFLOW_WATCHDOG_BUSINESS_API_CONTAINER",
        "COSTFLOW_WATCHDOG_PROJECTION_JOB_EXECUTOR_CONTAINER",
        "COSTFLOW_WATCHDOG_DIAGNOSTICS_RETENTION_CONTAINER",
        "COSTFLOW_WATCHDOG_ADMIN_CONTAINER",
        "COSTFLOW_WATCHDOG_AI_GATEWAY_CONTAINER",
        "COSTFLOW_WATCHDOG_COS_MONTHLY_VERIFIED_RECEIPT",
        "COSTFLOW_WATCHDOG_ONEDRIVE_QUARTERLY_VERIFIED_RECEIPT",
        "COSTFLOW_WATCHDOG_COS_RESTORE_PUBLISHER",
        "COSTFLOW_WATCHDOG_ONEDRIVE_RESTORE_PUBLISHER",
        "COSTFLOW_WATCHDOG_VALIDATOR_PYTHON",
        "COSTFLOW_WATCHDOG_RESTORE_VALIDATOR",
        "COSTFLOW_WATCHDOG_RESTORE_TRUST_POLICY",
        "COSTFLOW_WATCHDOG_RESTORE_TRUST_POLICY_SHA256",
        "COSTFLOW_WATCHDOG_DOCKER_DAEMON_CONFIG",
        "COSTFLOW_WATCHDOG_STATUS_PATH",
    ):
        assert key in env_example


def test_watchdog_rejects_same_recovery_recipient_and_authority_signer(
    tmp_path: Path,
) -> None:
    result = _run_validator(
        tmp_path,
        expected_recipient=GPG_RECIPIENT,
        expected_signer=GPG_RECIPIENT.lower(),
    )

    assert result.returncode != 0
    assert "must differ from the recovery encryption recipient" in result.stderr


def test_journald_validator_requires_effective_512m_readback() -> None:
    valid_readback = """
# /usr/lib/systemd/journald.conf
[Journal]
SystemMaxUse=1G
# /etc/systemd/journald.conf.d/90-costflow.conf
[Journal]
SystemMaxUse=512M
"""
    accepted = subprocess.run(
        [sys.executable, "-c", _extract_journald_validator(), valid_readback],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert accepted.returncode == 0, accepted.stderr
    assert json.loads(accepted.stdout) == {
        "readback_source": "systemd-analyze cat-config systemd/journald.conf",
        "system_max_use": "512M",
    }

    for invalid_readback in (
        "[Journal]\nSystemMaxUse=1G\n",
        "[Journal]\n# SystemMaxUse=512M\n",
        "[Other]\nSystemMaxUse=512M\n",
        "[Journal]\nSystemMaxUse=\n",
    ):
        rejected = subprocess.run(
            [sys.executable, "-c", _extract_journald_validator(), invalid_readback],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert rejected.returncode != 0
        assert "SystemMaxUse must equal 512M" in rejected.stderr


def test_evidence_validator_accepts_fresh_backup_and_external_receipts(
    tmp_path: Path,
) -> None:
    result = _run_validator(tmp_path)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["backup_freshness"]["hourly"]["age_limit_seconds"] == 2 * 60 * 60
    assert payload["backup_freshness"]["daily"]["age_limit_seconds"] == 26 * 60 * 60
    assert payload["restore_receipts"]["cos_monthly"]["source"] == "cos"
    assert payload["restore_receipts"]["cos_monthly"]["cryptographically_verified"] is True
    assert payload["restore_receipts"]["onedrive_quarterly"]["source"] == "onedrive"


def test_evidence_validator_rejects_stale_or_unverified_receipts(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    stale_hourly = _backup_status("hourly", now - timedelta(hours=3))
    stale_result = _run_validator(tmp_path, hourly=stale_hourly)
    assert stale_result.returncode != 0
    assert "hourly backup status is stale or from the future" in stale_result.stderr

    unverified = _restore_receipt("cos", now - timedelta(days=1))
    unverified["ready"] = False
    unverified_result = _run_validator(tmp_path, cos=unverified)
    assert unverified_result.returncode != 0
    assert "cryptographic verification is incomplete" in unverified_result.stderr

    numeric_backup_hash = _backup_status("hourly", now - timedelta(minutes=5))
    numeric_backup_hash["components"]["database"]["sha256"] = int("1" * 64)  # type: ignore[index]
    numeric_backup_result = _run_validator(tmp_path, hourly=numeric_backup_hash)
    assert numeric_backup_result.returncode != 0
    assert "hash or cloud objects are incomplete" in numeric_backup_result.stderr

    expired_authority = _backup_status("hourly", now - timedelta(minutes=5))
    expired_authority["cloud_authority"]["fresh"] = False  # type: ignore[index]
    authority_result = _run_validator(tmp_path, hourly=expired_authority)
    assert authority_result.returncode != 0
    assert "cloud authority is expired" in authority_result.stderr


def test_evidence_validator_rejects_wrong_source_trust_policy_or_signature_hash(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    wrong_source = _restore_receipt("onedrive", now - timedelta(days=1))
    source_result = _run_validator(tmp_path, cos=wrong_source)
    assert source_result.returncode != 0
    assert "cryptographic verification is incomplete" in source_result.stderr

    wrong_policy = _restore_receipt("cos", now - timedelta(days=1))
    wrong_policy["trust_policy_sha256"] = "8" * 64
    policy_result = _run_validator(tmp_path, cos=wrong_policy)
    assert policy_result.returncode != 0
    assert "trust policy does not match approval" in policy_result.stderr

    bad_hash = _restore_receipt("cos", now - timedelta(days=1))
    bad_hash["signature_sha256"] = "short"
    hash_result = _run_validator(tmp_path, cos=bad_hash)
    assert hash_result.returncode != 0
    assert "signature or envelope hash is invalid" in hash_result.stderr

    numeric_hash = _restore_receipt("cos", now - timedelta(days=1))
    numeric_hash["signature_sha256"] = int("1" * 64)
    numeric_hash_result = _run_validator(tmp_path, cos=numeric_hash)
    assert numeric_hash_result.returncode != 0
    assert "signature or envelope hash is invalid" in numeric_hash_result.stderr


def test_logging_validator_binds_five_running_compose_services_to_current_image() -> None:
    current = "sha256:" + "1" * 64
    image_contract = json.dumps({"current": [current], "rollback": ["sha256:" + "2" * 64]})

    def inspected(service: str, container: str) -> str:
        return json.dumps(
            {
                "Name": f"/{container}",
                "Image": current,
                "State": {"Running": True},
                "Config": {"Labels": {"com.docker.compose.service": service}},
                "HostConfig": {
                    "LogConfig": {
                        "Type": "json-file",
                        "Config": {"max-size": "10m", "max-file": "3"},
                    }
                },
            }
        )

    triples = [
        ("business_api", "costflow-business-api"),
        ("projection_job_executor", "costflow-projection-job-executor"),
        ("diagnostics_retention", "costflow-diagnostics-retention"),
        ("admin_service", "costflow-admin"),
        ("ai-gateway", "ai-gateway"),
    ]
    args = [
        item
        for service, container in triples
        for item in (service, container, inspected(service, container))
    ]
    all_running = json.dumps(
        {
            "count": len(triples),
            "containers": {
                container: {
                    "image_id": current,
                    "driver": "json-file",
                    "max_size": "10m",
                    "max_file": "3",
                }
                for _, container in triples
            },
        }
    )
    accepted = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_logging_validator(),
            image_contract,
            all_running,
            *args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert accepted.returncode == 0, accepted.stderr
    assert set(json.loads(accepted.stdout)) == {service for service, _ in triples}

    wrong = json.loads(args[2])
    wrong["Config"]["Labels"]["com.docker.compose.service"] = "unrelated_service"
    rejected_args = [*args]
    rejected_args[2] = json.dumps(wrong)
    rejected = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_logging_validator(),
            image_contract,
            all_running,
            *rejected_args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert rejected.returncode != 0
    assert "Compose service identity is invalid" in rejected.stderr

    stopped = json.loads(args[2])
    stopped["State"]["Running"] = False
    stopped_args = [*args]
    stopped_args[2] = json.dumps(stopped)
    stopped_result = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_logging_validator(),
            image_contract,
            all_running,
            *stopped_args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert stopped_result.returncode != 0
    assert "container is not running" in stopped_result.stderr

    rollback = json.loads(args[2])
    rollback["Image"] = "sha256:" + "2" * 64
    rollback_args = [*args]
    rollback_args[2] = json.dumps(rollback)
    rollback_result = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_logging_validator(),
            image_contract,
            all_running,
            *rollback_args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert rollback_result.returncode != 0
    assert "not using an approved current image" in rollback_result.stderr

    admin_stopped = json.loads(args[11])
    admin_stopped["State"]["Running"] = False
    admin_stopped_args = [*args]
    admin_stopped_args[11] = json.dumps(admin_stopped)
    admin_stopped_result = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_logging_validator(),
            image_contract,
            all_running,
            *admin_stopped_args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert admin_stopped_result.returncode != 0
    assert "admin_service container is not running" in admin_stopped_result.stderr

    ai_rollback = json.loads(args[14])
    ai_rollback["Image"] = "sha256:" + "2" * 64
    ai_rollback_args = [*args]
    ai_rollback_args[14] = json.dumps(ai_rollback)
    ai_rollback_result = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_logging_validator(),
            image_contract,
            all_running,
            *ai_rollback_args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert ai_rollback_result.returncode != 0
    assert "ai-gateway container is not using an approved current image" in (
        ai_rollback_result.stderr
    )


def test_all_running_logging_validator_rejects_unbounded_extra_container() -> None:
    image_id = "sha256:" + "1" * 64

    def inspected(name: str, *, max_size: str = "10m") -> str:
        return json.dumps(
            {
                "Name": f"/{name}",
                "Image": image_id,
                "State": {"Running": True},
                "HostConfig": {
                    "LogConfig": {
                        "Type": "json-file",
                        "Config": {"max-size": max_size, "max-file": "3"},
                    }
                },
            }
        )

    valid = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_all_running_logging_validator(),
            "\n".join((inspected("costflow-admin"), inspected("postgres"))),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert valid.returncode == 0, valid.stderr
    assert json.loads(valid.stdout)["count"] == 2

    invalid = subprocess.run(
        [
            sys.executable,
            "-c",
            _extract_all_running_logging_validator(),
            "\n".join((inspected("costflow-admin"), inspected("forgotten", max_size="1g"))),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert invalid.returncode != 0
    assert "forgotten logging rotation" in invalid.stderr
