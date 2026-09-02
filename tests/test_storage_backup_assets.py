from __future__ import annotations

import copy
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COS_REMOTE = "costflow-private-cos:private-bucket/costflow-backups"
ONEDRIVE_REMOTE = "costflow-onedrive:CostFlowBackups"


def _cloud_authority_payload() -> dict[str, object]:
    captured = datetime.now(UTC) - timedelta(minutes=1)
    checked_at = captured.isoformat()

    def proof(value: str, digit: str) -> dict[str, object]:
        return {
            "verified": True,
            "value": value,
            "checked_at": checked_at,
            "response_sha256": digit * 64,
        }

    return {
        "schema": "costflow.cloud_backup_authority.v1",
        "captured_at": captured.isoformat(),
        "valid_until": (captured + timedelta(days=30)).isoformat(),
        "cos": {
            "remote": COS_REMOTE,
            "backend": "s3",
            "provider": "TencentCOS",
            "authority_id": "tencent-cos:account-a:private-bucket",
            "readback": {
                "private_acl": proof("private", "1"),
                "versioning": proof("Enabled", "2"),
                "server_side_encryption": proof("AES256", "3"),
            },
            "credential_that_must_not_reach_status": "secret",
        },
        "onedrive": {
            "remote": ONEDRIVE_REMOTE,
            "backend": "onedrive",
            "provider": "MicrosoftOneDrive",
            "authority_id": "onedrive:tenant-b:drive-c:CostFlowBackups",
            "readback": {"destination_identity": proof("tenant-b/drive-c/CostFlowBackups", "4")},
        },
    }


def _run_cloud_authority_validator(tmp_path: Path, payload: dict[str, object]):
    script = (ROOT / "admin_service" / "backup.sh").read_text(encoding="utf-8")
    validator = script.split("<<'PY'\n", maxsplit=1)[1].split("\nPY\n", maxsplit=1)[0]
    evidence = tmp_path / "authority.json"
    evidence.write_text(json.dumps(payload), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-c", validator, str(evidence), COS_REMOTE, ONEDRIVE_REMOTE],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_backup_runtime_is_root_systemd_gpg_dual_cloud_and_fail_closed() -> None:
    script = (ROOT / "admin_service" / "backup.sh").read_text(encoding="utf-8")
    service = (ROOT / "ops" / "systemd" / "costflow-backup.service").read_text(encoding="utf-8")
    timer = (ROOT / "ops" / "systemd" / "costflow-backup.timer").read_text(encoding="utf-8")
    alert_script = (ROOT / "admin_service" / "backup_alert.sh").read_text(encoding="utf-8")
    alert_service = (ROOT / "ops" / "systemd" / "costflow-backup-alert@.service").read_text(
        encoding="utf-8"
    )
    env_example = (ROOT / "ops" / "systemd" / "costflow-backup.env.example").read_text(
        encoding="utf-8"
    )
    authority_example = (
        ROOT / "ops" / "systemd" / "cloud-backup-authority.json.example"
    ).read_text(encoding="utf-8")
    journald_config = (ROOT / "ops" / "systemd" / "journald-costflow.conf").read_text(
        encoding="utf-8"
    )

    assert "User=root" in service
    assert "EnvironmentFile=/etc/costflow/backup.env" in service
    assert "OnFailure=costflow-backup-alert@%n" in service
    assert "OnFailure=costflow-backup-alert@%n.service" not in service

    legacy = (ROOT / "admin_service" / "onedrive-upload.sh").read_text(encoding="utf-8")
    assert 'rclone --config "$CFG" copy' in legacy
    assert 'rclone --config "$CFG" delete' not in legacy
    assert "--min-age" not in legacy
    assert "ExecStartPre=" not in service
    assert "ExecStart=/opt/costflow/backup.sh scheduled" in service
    assert "TimeoutStartSec=50min" in service
    assert "ExecStart=/opt/costflow/backup_alert.sh notify %i" in alert_service
    assert "OnCalendar=hourly" in timer
    assert "Persistent=true" in timer
    assert "status_covers_period" in script
    assert "flock -n 9" in script
    assert "mode must be 0700" in script
    assert 'mktemp "${output}.tmp.XXXXXX"' in script
    assert 'status_covers_period daily "$DAY"' in script
    assert 'status_covers_period monthly "${DAY:0:6}"' in script
    assert 'if [[ "$HOUR" = "00" ]]' not in script
    assert "pg_dump" in script
    assert "pg_dumpall" in script and "--globals-only" in script
    assert "gpg" in script and "--recipient" in script
    assert "--list-secret-keys" in script
    assert "server GPG home must not contain any private key" in script
    assert "GPG public-key home mode must be 0700" in script
    assert "${COSTFLOW_GPG_RECIPIENT^^}" in script
    assert "${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" in script
    assert "cloud authority signer must differ from the recovery encryption recipient" in script
    assert "rclone" in script and "copyto" in script and " cat " in script
    assert "COSTFLOW_COS_REMOTE" in script
    assert "COSTFLOW_ONEDRIVE_REMOTE" in script
    assert "costflow/velopack" in script
    assert "sync " not in script
    assert "apply_local_retention" not in script
    assert "COSTFLOW_LOCAL_RETENTION" not in script
    assert "find " not in script
    assert script.count('rm -f -- "$ACTIVE_TMP"') == 1
    assert script.count('rm -f -- "$path"') == 1
    assert "rm -rf" not in script
    assert "AUTHORITY_EVIDENCE_SNAPSHOT" in script
    assert "AUTHORITY_SIGNATURE_SNAPSHOT" in script
    assert 'CLOUD_AUTHORITY_EVIDENCE="$AUTHORITY_EVIDENCE_SNAPSHOT"' in script
    assert "costflow.backup_status.v2" in script
    assert '"components"' in script
    assert '\\"database\\"' in script and '\\"globals\\"' in script
    assert '\\"config_and_rollback\\"' in script
    assert '"objects"' in script
    assert '"server_private_key_present":false' in script
    assert "costflow.cloud_backup_authority.v1" in script
    assert "COSTFLOW_CLOUD_AUTHORITY_EVIDENCE_SHA256" in script
    assert "cloud_authority_evidence_sha256" in script
    assert 'text(cos, "backend") != "s3"' in script
    assert 'text(cos, "provider") != "TencentCOS"' in script
    assert 'text(onedrive, "backend") != "onedrive"' in script
    assert 'text(onedrive, "provider") != "MicrosoftOneDrive"' in script
    assert '"cos.private_acl", "private"' in script
    assert '"cos.versioning", "Enabled"' in script
    assert "server_side_encryption" in script
    assert "COS and OneDrive authority IDs must differ" in script
    assert "COSTFLOW_CLOUD_AUTHORITY_EVIDENCE_SHA256" in env_example
    assert '"verified": false' in authority_example
    assert "REPLACE_WITH_PROVIDER_READBACK" in authority_example
    assert "COSTFLOW_ALERT_DESTINATION_ID" in env_example
    assert "COSTFLOW_ALERT_PROVIDER" in env_example
    assert "COSTFLOW_ALERT_STATUS_PATH" in env_example
    assert "COSTFLOW_ALERT_RECEIPT_DIR" in env_example
    assert "COSTFLOW_ALERT_CURL_CONFIG" in env_example
    assert "COSTFLOW_ALERT_GPG_HOMEDIR" in env_example
    assert "COSTFLOW_ALERT_RECEIPT_SIGNER" in env_example
    assert 'curl -q --config "$ALERT_CONFIG"' in alert_script
    assert "--proto '=https' --proto-redir '=https'" in alert_script
    assert "--data-binary @-" in alert_script
    assert '"costflow.external_alert_readback.v1"' in alert_script
    assert "backup_alert_canary" in alert_script
    assert 'RECEIPT_PATH="$ALERT_RECEIPT_DIR/${MODE}-${EVENT_ID}.asc"' in alert_script
    assert "costflow.external_alert_ack.v1" in alert_script
    assert "VALIDSIG" in alert_script
    assert "cryptographic" not in alert_script  # derived only after live preflight
    assert "receipt_signer_fingerprint" in alert_script
    assert "curl_config_sha256" in alert_script
    assert "--list-secret-keys" in alert_script
    assert "external alert provider did not return a signed acknowledgement" in alert_script
    assert "controlled external alert canary is missing" in alert_script
    assert "external alert URL must use HTTPS" in alert_script
    assert "may contain only URL and header entries" in alert_script
    assert "COSTFLOW_BACKUP_ALERT_WEBHOOK_URL" not in alert_script
    assert '--output "$RESPONSE_TMP"' in alert_script
    assert '--max-filesize "$MAX_SIGNED_ACK_BYTES"' in alert_script
    assert "signed external alert acknowledgement exceeds the size limit" in alert_script
    assert 'ACK_FIELDS="$(verify_signed_ack' not in alert_script
    assert "REPLACE_WITH_EXTERNAL_ALERT_WEBHOOK" not in alert_script
    assert "SystemMaxUse=512M" in journald_config
    assert "|| true" not in script


def test_cloud_authority_validator_emits_only_sanitized_verified_readback(
    tmp_path: Path,
) -> None:
    result = _run_cloud_authority_validator(tmp_path, _cloud_authority_payload())

    assert result.returncode == 0, result.stderr
    status = json.loads(result.stdout)
    assert status["cos"]["backend"] == "s3"
    assert status["cos"]["provider"] == "TencentCOS"
    assert status["cos"]["readback"]["private_acl"]["value"] == "private"
    assert status["cos"]["readback"]["versioning"]["value"] == "Enabled"
    assert status["cos"]["readback"]["server_side_encryption"]["value"] == "AES256"
    assert status["onedrive"]["backend"] == "onedrive"
    assert "credential_that_must_not_reach_status" not in result.stdout
    assert "secret" not in result.stdout


def test_expired_cloud_authority_does_not_stop_backup_generation(tmp_path: Path) -> None:
    payload = _cloud_authority_payload()
    captured = datetime.now(UTC) - timedelta(days=20)
    payload["captured_at"] = captured.isoformat()
    payload["valid_until"] = (captured + timedelta(days=10)).isoformat()
    for cloud in ("cos", "onedrive"):
        readbacks = payload[cloud]["readback"]  # type: ignore[index]
        for proof in readbacks.values():  # type: ignore[union-attr]
            proof["checked_at"] = captured.isoformat()

    result = _run_cloud_authority_validator(tmp_path, payload)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["fresh"] is False


def test_cloud_authority_validator_rejects_label_only_or_unverified_clouds(
    tmp_path: Path,
) -> None:
    same_authority = _cloud_authority_payload()
    same_authority["onedrive"]["authority_id"] = same_authority["cos"]["authority_id"]  # type: ignore[index]
    same_result = _run_cloud_authority_validator(tmp_path, same_authority)
    assert same_result.returncode != 0
    assert "sanitized onedrive identity" in same_result.stderr

    public_cos = copy.deepcopy(_cloud_authority_payload())
    public_cos["cos"]["readback"]["private_acl"]["value"] = "public-read"  # type: ignore[index]
    public_result = _run_cloud_authority_validator(tmp_path, public_cos)
    assert public_result.returncode != 0
    assert "must read back as private" in public_result.stderr

    unverified_sse = copy.deepcopy(_cloud_authority_payload())
    unverified_sse["cos"]["readback"]["server_side_encryption"]["verified"] = False  # type: ignore[index]
    sse_result = _run_cloud_authority_validator(tmp_path, unverified_sse)
    assert sse_result.returncode != 0
    assert "must be verified by provider readback" in sse_result.stderr


def test_production_compose_uses_prebuilt_images_no_build_and_rotated_logs() -> None:
    path = ROOT / "business_api" / "docker-compose.snippet.yml"
    raw = path.read_text(encoding="utf-8")
    payload = yaml.safe_load(raw)

    for name in ("business_api", "projection_job_executor", "diagnostics_retention"):
        service = payload["services"][name]
        assert "build" not in service
        assert service["image"] == "${COSTFLOW_BUSINESS_IMAGE:?COSTFLOW_BUSINESS_IMAGE is required}"
        assert service["logging"] == {
            "driver": "json-file",
            "options": {"max-size": "10m", "max-file": "3"},
        }


def test_production_sql_assets_do_not_advertise_manual_bypass_paths() -> None:
    assets = [*sorted((ROOT / "admin_service").glob("*.sql"))]
    assets.extend(
        (
            ROOT / "admin_service" / "RUN_OCC_ON_SERVER.txt",
            ROOT / "admin_service" / "app.py",
            ROOT / "scripts" / "release_wipe_cloud.sql",
            ROOT / "scripts" / "scaffold_table.py",
            ROOT / "docs" / "ADDING_A_TABLE.md",
            ROOT / "docs" / "BUILD_EXE.md",
            ROOT / "ai_gateway" / "README.md",
        )
    )
    forbidden = (
        "sudo docker exec",
        "OrcaTerm",
        "base64 -d",
        "Supabase Studio → SQL Editor",
        "cron.schedule(",
        "build: ./ai_gateway",
    )

    assert assets
    for path in assets:
        raw = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in raw, f"{path.name} still advertises {token!r}"
