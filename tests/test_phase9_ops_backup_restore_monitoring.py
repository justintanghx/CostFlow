from __future__ import annotations

import base64
import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_ops_backup_restore_monitoring as mod  # noqa: E402
import restore_evidence_verify as restore_verify  # noqa: E402

NOW = datetime(2026, 9, 2, 8, 0, tzinfo=UTC)
CURRENT = ["sha256:" + "a" * 64]
ROLLBACK = ["sha256:" + "b" * 64]
CLOUD_AUTHORITY_SHA256 = "0" * 64
GPG_RECIPIENT = "F" * 40
CLOUD_AUTHORITY_SIGNER = "E" * 40
ALERT_RECEIPT_SIGNER = "D" * 40
SERVICE_IMAGE_BINDINGS = {
    service: CURRENT[0]
    for service in (
        "business_api",
        "projection_job_executor",
        "diagnostics_retention",
        "admin_service",
        "ai-gateway",
    )
}


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _trust_material(tmp_path: Path) -> tuple[Path, Ed25519PrivateKey]:
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    path = tmp_path / "restore-trust-policy.json"
    path.write_text(
        json.dumps(
            {
                "schema": mod.RESTORE_TRUST_POLICY_SCHEMA,
                "publishers": [
                    {
                        "publisher_id": "external-restore-auditor",
                        "algorithm": "ed25519",
                        "public_key_pem": pem,
                        "public_key_sha256": hashlib.sha256(der).hexdigest(),
                        "allowed_sources": ["cos", "onedrive"],
                    }
                ],
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return path, private_key


def _component(digest: str, *destinations: str) -> dict[str, object]:
    remotes = {"cos": "cos-private", "onedrive": "onedrive-backup"}
    return {
        "sha256": digest,
        "encrypted": True,
        "objects": {
            destination: {
                "object": f"{remotes[destination]}:backups/id/artifact-{digest[0]}.gpg",
                "hash_readback_verified": True,
            }
            for destination in destinations
        },
    }


def _command_results(source: str, captured_at: datetime) -> dict[str, dict[str, object]]:
    names = (
        "download",
        "ciphertext_hash_readback",
        "decrypt",
        "restore",
        "schema",
        "key_table_counts",
        "authentication",
        "representative_api",
        "background_jobs",
        "destroy_environment",
    )
    return {
        name: {
            "command_sha256": _digest(f"{source}:command:{name}"),
            "stdout_sha256": _digest(f"{source}:stdout:{name}"),
            "stderr_sha256": _digest(f"{source}:stderr:{name}"),
            "exit_code": 0,
            "result": "success",
            "completed_at": (captured_at - timedelta(minutes=1)).isoformat(),
        }
        for name in names
    }


def _restore_file(
    tmp_path: Path,
    source: str,
    *,
    age: timedelta,
    private_key: Ed25519PrivateKey,
    server_decryption_performed: bool = False,
) -> Path:
    captured_at = NOW - age
    remote = "cos-private:backups" if source == "cos" else "onedrive-backup:backups"
    backup_sha256 = ("c" if source == "cos" else "d") * 64
    attestation = {
        "captured_at": captured_at.isoformat(),
        "source": source,
        "attestation_id": f"restore-{source}-20260902",
        "backup": {
            "object": f"{remote}/monthly/id/database.dump.gpg",
            "sha256": backup_sha256,
            "hash_readback_verified": True,
        },
        "isolated": True,
        "ephemeral_environment": True,
        "server_decryption_performed": server_decryption_performed,
        "server_private_key_present": False,
        "execution": {
            "provider": "independent-cloud-runner",
            "environment_id_sha256": _digest(f"environment:{source}"),
            "run_id_sha256": _digest(f"run:{source}"),
            "external": True,
            "ephemeral": True,
            "production_server_contacted": False,
            "ciphertext_sha256_readback": backup_sha256,
            "database_restore_id_sha256": _digest(f"database:{source}"),
            "environment_destroyed": True,
            "environment_destroy_receipt_sha256": _digest(f"destroy:{source}"),
            "command_results": _command_results(source, captured_at),
        },
        "checks": {
            "schema": True,
            "key_table_counts": {"auth.users": 4, "public.flow_transactions": 22},
            "authentication": True,
            "representative_api": True,
            "background_jobs": True,
        },
        "ready": True,
    }
    publisher_id = "external-restore-auditor"
    evidence_ref = f"isolated://restore/{source}-20260902.json"
    evidence_sha256 = _digest(f"evidence:{source}")
    signature = private_key.sign(
        mod.canonical_signed_restore_bytes(
            publisher_id=publisher_id,
            evidence_ref=evidence_ref,
            evidence_sha256=evidence_sha256,
            attestation=attestation,
        )
    )
    path = tmp_path / f"{source}-restore.json"
    path.write_text(
        json.dumps(
            {
                "schema": mod.ISOLATED_RESTORE_EVIDENCE_SCHEMA,
                "evidence_ref": evidence_ref,
                "evidence_sha256": evidence_sha256,
                "publisher_id": publisher_id,
                "attestation": attestation,
                "signature": base64.b64encode(signature).decode(),
            }
        ),
        encoding="utf-8",
    )
    return path


def _readback(name: str, value: str) -> dict[str, object]:
    return {
        "checked_at": (NOW - timedelta(minutes=5)).isoformat(),
        "response_sha256": _digest(f"response:{name}"),
        "verified": True,
        "value": value,
    }


def _cloud_authority() -> dict[str, object]:
    return {
        "schema": mod.CLOUD_AUTHORITY_READBACK_SCHEMA,
        "captured_at": (NOW - timedelta(minutes=5)).isoformat(),
        "valid_until": (NOW + timedelta(days=20)).isoformat(),
        "cos": {
            "remote": "cos-private:backups",
            "authority_id": "tencent-cos:account-a:bucket-a",
            "backend": "s3",
            "provider": "TencentCOS",
            "readback": {
                "private_acl": _readback("cos-acl", "private"),
                "versioning": _readback("cos-versioning", "Enabled"),
                "server_side_encryption": _readback("cos-sse", "AES256"),
            },
        },
        "onedrive": {
            "remote": "onedrive-backup:backups",
            "authority_id": "onedrive:tenant-b:drive-b",
            "backend": "onedrive",
            "provider": "MicrosoftOneDrive",
            "readback": {
                "destination_identity": _readback("onedrive-destination", "tenant-b/drive-b")
            },
        },
    }


def _alerting() -> dict[str, object]:
    event_id = "00000000-0000-4000-8000-000000000001"
    return {
        "schema": mod.EXTERNAL_ALERT_READBACK_SCHEMA,
        "captured_at": (NOW - timedelta(minutes=2)).isoformat(),
        "on_failure_unit": "costflow-backup-alert@costflow-backup.service",
        "handler": {
            "name": mod.BACKUP_ALERT_HANDLER,
            "load_state": "loaded",
            "user": "root",
        },
        "provider": "pagerduty",
        "target_id_sha256": "5" * 64,
        "curl_config_sha256": "6" * 64,
        "receipt_signer_fingerprint": "D" * 40,
        "cryptographic_preflight_verified": True,
        "last_test": {
            "delivered_at": (NOW - timedelta(days=5)).isoformat(),
            "event_id": event_id,
            "event_id_sha256": _digest(event_id),
            "delivery_id_sha256": _digest("alert-delivery"),
            "receipt_sha256": _digest("alert-receipt"),
            "signed_receipt_path": f"/opt/costflow/alert-receipts/canary-{event_id}.asc",
            "status": "accepted",
        },
        "configured": True,
    }


def _storage_watchdog(trust_policy_sha256: str) -> dict[str, object]:
    containers = {
        "business_api": "costflow-business-api",
        "projection_job_executor": "costflow-projection-job-executor",
        "diagnostics_retention": "costflow-diagnostics-retention",
        "admin_service": "costflow-admin",
        "ai-gateway": "ai-gateway",
    }
    running = {
        container: {
            "image_id": CURRENT[0],
            "driver": "json-file",
            "max_size": "10m",
            "max_file": "3",
        }
        for container in containers.values()
    }
    authority = {
        "schema": mod.CLOUD_AUTHORITY_READBACK_SCHEMA,
        "captured_at": (NOW - timedelta(minutes=5)).isoformat(),
        "valid_until": (NOW + timedelta(days=20)).isoformat(),
        "fresh": True,
        "evidence_sha256": CLOUD_AUTHORITY_SHA256,
        "signature_sha256": "9" * 64,
        "signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
        "gpg_recipient_fingerprint": GPG_RECIPIENT,
    }
    return {
        "runtime": {
            "service": {
                "name": mod.STORAGE_WATCHDOG_SERVICE,
                "load_state": "loaded",
                "user": "root",
                "result": "success",
                "on_failure_unit": "costflow-backup-alert@costflow-storage-watchdog.service",
            },
            "timer": {
                "name": mod.STORAGE_WATCHDOG_TIMER,
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
            },
        },
        "status": {
            "schema": "costflow.storage_watchdog_status.v1",
            "captured_at": (NOW - timedelta(minutes=1)).isoformat(),
            "backup_timer": {
                "name": mod.BACKUP_TIMER,
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
            },
            "root_filesystem": {
                "total_bytes": 64 * 1024**3,
                "used_bytes": 32 * 1024**3,
                "free_bytes": 30 * 1024**3,
                "usage_percent": 50,
            },
            "backup_dir_bytes": 2 * 1024**3,
            "journald": {"system_max_use": "512M"},
            "docker_daemon": {
                "driver": "json-file",
                "max_size": "10m",
                "max_file": "3",
            },
            "backup_freshness": {
                "hourly": {
                    "captured_at": (NOW - timedelta(minutes=30)).isoformat(),
                    "cloud_authority": authority,
                },
                "daily": {
                    "captured_at": (NOW - timedelta(hours=12)).isoformat(),
                    "cloud_authority": authority,
                },
            },
            "restore_receipts": {
                "cos_monthly": {
                    "source": "cos",
                    "cryptographically_verified": True,
                    "environment_destroyed": True,
                    "trust_policy_sha256": trust_policy_sha256,
                    "signature_sha256": "1" * 64,
                    "envelope_sha256": "2" * 64,
                },
                "onedrive_quarterly": {
                    "source": "onedrive",
                    "cryptographically_verified": True,
                    "environment_destroyed": True,
                    "trust_policy_sha256": trust_policy_sha256,
                    "signature_sha256": "3" * 64,
                    "envelope_sha256": "4" * 64,
                },
            },
            "images": {
                "current": CURRENT,
                "rollback": ROLLBACK,
                "installed": [*CURRENT, *ROLLBACK],
            },
            "all_running_container_logging": {
                "count": len(running),
                "containers": running,
            },
            "service_logging": {
                service: {
                    "container": container,
                    "image_id": CURRENT[0],
                    "driver": "json-file",
                    "max_size": "10m",
                    "max_file": "3",
                }
                for service, container in containers.items()
            },
            "ready": True,
        },
    }


def _snapshot(trust_policy_sha256: str = "7" * 64) -> dict[str, object]:
    return {
        "root_total_bytes": 64 * 1024**3,
        "root_used_bytes": 32 * 1024**3,
        "root_free_bytes": 30 * 1024**3,
        "backup_dir_bytes": 2 * 1024**3,
        "projected_deploy_bytes": 2 * 1024**3,
        "projected_post_deploy_free_bytes": 28 * 1024**3,
        "backup_runtime": {
            "service": {
                "name": mod.BACKUP_SERVICE,
                "load_state": "loaded",
                "user": "root",
                "result": "success",
            },
            "timer": {
                "name": mod.BACKUP_TIMER,
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
            },
            "public_key_fingerprints": [CLOUD_AUTHORITY_SIGNER, GPG_RECIPIENT],
            "secret_key_count": 0,
            "runtime_plaintext_backup_count": 0,
            "legacy_onedrive_cron": {
                "path": mod.LEGACY_ONEDRIVE_CRON,
                "present": False,
            },
        },
        "alerting": _alerting(),
        "backups": {
            "cos_hourly": {
                "captured_at": (NOW - timedelta(minutes=30)).isoformat(),
                "object": "cos-private:backups/id/artifact-e.gpg",
                "sha256": "e" * 64,
                "encrypted": True,
                "hash_readback_verified": True,
            },
            "onedrive_daily": {
                "captured_at": (NOW - timedelta(hours=12)).isoformat(),
                "object": "onedrive-backup:backups/id/artifact-f.gpg",
                "sha256": "f" * 64,
                "encrypted": True,
                "hash_readback_verified": True,
            },
        },
        "backup_status": {
            "hourly": {
                "captured_at": (NOW - timedelta(minutes=30)).isoformat(),
                "kind": "hourly",
                "gpg_recipient_fingerprint": GPG_RECIPIENT,
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority_signature_sha256": "9" * 64,
                "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                "cloud_authority": _cloud_authority(),
                "components": {"database": _component("e" * 64, "cos")},
            },
            "daily": {
                "captured_at": (NOW - timedelta(hours=12)).isoformat(),
                "kind": "daily",
                "gpg_recipient_fingerprint": GPG_RECIPIENT,
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority_signature_sha256": "9" * 64,
                "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                "cloud_authority": _cloud_authority(),
                "components": {
                    "database": _component("f" * 64, "cos", "onedrive"),
                    "globals": _component("9" * 64, "cos", "onedrive"),
                },
            },
        },
        "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
        "cloud_authority": _cloud_authority(),
        "storage_watchdog": _storage_watchdog(trust_policy_sha256),
        "images": {
            "current": CURRENT,
            "rollback": ROLLBACK,
            "installed": [*CURRENT, *ROLLBACK],
        },
    }


def test_load_restore_evidence_requires_valid_trusted_signature(tmp_path: Path) -> None:
    trust_path, private_key = _trust_material(tmp_path)
    trust_policy = mod.load_restore_trust_policy(trust_path)
    path = _restore_file(tmp_path, "cos", age=timedelta(days=5), private_key=private_key)

    result = mod.load_isolated_restore_evidence(
        path,
        expected_source="cos",
        trust_policy=trust_policy,
    )

    assert result["publisher_id"] == "external-restore-auditor"
    assert result["attestation"]["execution"]["production_server_contacted"] is False
    assert len(result["evidence_sha256"]) == 64
    assert result["evidence_ref"].startswith("isolated://restore/")
    assert result["envelope_path"] == str(path.resolve())
    assert result["envelope_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()

    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["attestation"]["checks"]["authentication"] = False
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="signature"):
        mod.load_isolated_restore_evidence(
            path,
            expected_source="cos",
            trust_policy=trust_policy,
        )


def test_watchdog_restore_validator_verifies_signature_publisher_and_policy_hash(
    tmp_path: Path,
) -> None:
    trust_path, private_key = _trust_material(tmp_path)
    evidence = _restore_file(
        tmp_path,
        "cos",
        age=timedelta(days=5),
        private_key=private_key,
    )
    trust_sha256 = hashlib.sha256(trust_path.read_bytes()).hexdigest()

    result = restore_verify.verify_files(
        evidence_path=evidence,
        trust_policy_path=trust_path,
        expected_source="cos",
        expected_publisher="external-restore-auditor",
        expected_trust_policy_sha256=trust_sha256,
        now=NOW,
    )

    assert result["ready"] is True
    assert result["source"] == "cos"
    assert result["publisher_id"] == "external-restore-auditor"
    assert result["environment_destroyed"] is True
    assert result["trust_policy_sha256"] == trust_sha256

    with pytest.raises(ValueError, match="publisher"):
        restore_verify.verify_files(
            evidence_path=evidence,
            trust_policy_path=trust_path,
            expected_source="cos",
            expected_publisher="substituted-publisher",
            expected_trust_policy_sha256=trust_sha256,
            now=NOW,
        )
    with pytest.raises(ValueError, match="trust policy SHA-256"):
        restore_verify.verify_files(
            evidence_path=evidence,
            trust_policy_path=trust_path,
            expected_source="cos",
            expected_publisher="external-restore-auditor",
            expected_trust_policy_sha256="8" * 64,
            now=NOW,
        )

    envelope = json.loads(evidence.read_text(encoding="utf-8"))
    envelope["attestation"]["checks"]["authentication"] = False
    evidence.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(ValueError, match="signature"):
        restore_verify.verify_files(
            evidence_path=evidence,
            trust_policy_path=trust_path,
            expected_source="cos",
            expected_publisher="external-restore-auditor",
            expected_trust_policy_sha256=trust_sha256,
            now=NOW,
        )


def test_restore_evidence_fails_without_key_signature_or_server_boundary(tmp_path: Path) -> None:
    trust_path, private_key = _trust_material(tmp_path)
    trust_policy = mod.load_restore_trust_policy(trust_path)
    path = _restore_file(
        tmp_path,
        "cos",
        age=timedelta(days=5),
        private_key=private_key,
        server_decryption_performed=True,
    )
    with pytest.raises(ValueError, match="server decryption"):
        mod.load_isolated_restore_evidence(
            path,
            expected_source="cos",
            trust_policy=trust_policy,
        )

    payload = json.loads(trust_path.read_text(encoding="utf-8"))
    payload["publishers"] = []
    trust_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="no trusted publishers"):
        mod.load_restore_trust_policy(trust_path)


def test_build_storage_gate_payload_is_standalone_cryptographically_verified(
    tmp_path: Path,
) -> None:
    trust_path, private_key = _trust_material(tmp_path)
    cos = _restore_file(tmp_path, "cos", age=timedelta(days=15), private_key=private_key)
    onedrive = _restore_file(
        tmp_path,
        "onedrive",
        age=timedelta(days=60),
        private_key=private_key,
    )
    trust_sha256 = hashlib.sha256(trust_path.read_bytes()).hexdigest()

    result = mod.build_production_storage_gate_payload(
        snapshot=_snapshot(trust_sha256),
        cos_restore_evidence=cos,
        onedrive_restore_evidence=onedrive,
        restore_trust_policy=trust_path,
        expected_current_image_ids=CURRENT,
        expected_rollback_image_ids=ROLLBACK,
        expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
        expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
        expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
        expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
        expected_service_image_ids=SERVICE_IMAGE_BINDINGS,
        now=NOW,
    )

    assert result["ready"] is True
    assert result["recovery"]["cos_monthly"]["signature_readback"]["verified"] is True
    result["recovery"]["cos_monthly"]["attestation"]["checks"]["schema"] = False
    with pytest.raises(ValueError, match="signature"):
        mod.validate_production_storage_gate(
            result,
            expected_current_image_ids=CURRENT,
            expected_rollback_image_ids=ROLLBACK,
            restore_trust_policy=trust_path,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            now=NOW,
        )


def test_inspect_backup_schedule_requires_root_systemd_and_public_key_only(monkeypatch) -> None:
    commands: list[str] = []
    responses = {
        mod.BACKUP_SERVICE: "LoadState=loaded\nUser=root\nGroup=root\nResult=success",
        mod.BACKUP_TIMER: "LoadState=loaded\nActiveState=active\nUnitFileState=enabled",
        "--list-keys": (
            "pub:-:3072:1:ID:0:::::::\n"
            f"fpr:::::::::{GPG_RECIPIENT}:\n"
            "pub:-:3072:1:ID2:0:::::::\n"
            f"fpr:::::::::{CLOUD_AUTHORITY_SIGNER}:"
        ),
        "--list-secret-keys": "",
        "hourly.latest.json": json.dumps(
            {
                "schema": mod.SERVER_BACKUP_STATUS_SCHEMA,
                "kind": "hourly",
                "captured_at": "20260902T073000Z",
                "backup_runtime": {
                    "run_as": "root",
                    "gpg_recipient_fingerprint": GPG_RECIPIENT,
                    "server_private_key_present": False,
                },
                "gpg_recipient_fingerprint": GPG_RECIPIENT,
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority_signature_sha256": "9" * 64,
                "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                "cloud_authority": _cloud_authority(),
                "components": {"database": _component("e" * 64, "cos")},
            }
        ),
        "daily.latest.json": json.dumps(
            {
                "schema": mod.SERVER_BACKUP_STATUS_SCHEMA,
                "kind": "daily",
                "captured_at": "20260902T000000Z",
                "backup_runtime": {
                    "run_as": "root",
                    "gpg_recipient_fingerprint": GPG_RECIPIENT,
                    "server_private_key_present": False,
                },
                "gpg_recipient_fingerprint": GPG_RECIPIENT,
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority_signature_sha256": "9" * 64,
                "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                "cloud_authority": _cloud_authority(),
                "components": {
                    "database": _component("f" * 64, "cos", "onedrive"),
                    "globals": _component("9" * 64, "cos", "onedrive"),
                },
            }
        ),
        "plaintext": "0",
        "legacy-cron": "absent",
    }

    def fake_remote_text(_values, command: str, *, timeout: int = 60) -> str:
        commands.append(command)
        if "systemctl show" in command:
            key = mod.BACKUP_TIMER if mod.BACKUP_TIMER in command else mod.BACKUP_SERVICE
        elif "--list-secret-keys" in command:
            key = "--list-secret-keys"
        elif "--list-keys" in command:
            key = "--list-keys"
        elif "hourly.latest.json" in command:
            key = "hourly.latest.json"
        elif "daily.latest.json" in command:
            key = "daily.latest.json"
        elif mod.LEGACY_ONEDRIVE_CRON in command:
            key = "legacy-cron"
        else:
            key = "plaintext"
        return responses[key]

    monkeypatch.setattr(mod, "_remote_text", fake_remote_text)
    result = mod.inspect_backup_schedule({})

    assert result["configured"] is True
    assert result["backup_runtime"]["secret_key_count"] == 0
    assert result["backup_runtime"]["legacy_onedrive_cron"]["present"] is False
    assert any("costflow-hourly-*" in command for command in commands)
    assert set(result["backup_status"]["daily"]["components"]) == {"database", "globals"}


def test_inspect_alerting_uses_structured_systemd_and_delivery_readback(monkeypatch) -> None:
    status = _alerting()
    commands: list[str] = []

    def fake_remote_text(_values, command: str, *, timeout: int = 60) -> str:
        commands.append(command)
        if "backup_alert.sh preflight" in command:
            return ""
        if "--property=OnFailure" in command:
            return "OnFailure=costflow-backup-alert@costflow-backup.service"
        if mod.BACKUP_ALERT_HANDLER in command:
            return "LoadState=loaded\nUser=root"
        return json.dumps(status)

    monkeypatch.setattr(mod, "_remote_text", fake_remote_text)
    result = mod.inspect_alerting({}, now=NOW)

    assert result["configured"] is True
    assert result["captured_at"] == NOW.isoformat()
    assert result["provider"] == "pagerduty"
    assert "raw_evidence" not in result
    assert result["cryptographic_preflight_verified"] is True
    assert commands[0] == "sudo -n /opt/costflow/backup_alert.sh preflight"


def test_inspect_storage_watchdog_binds_its_exact_onfailure(monkeypatch) -> None:
    watchdog = _storage_watchdog("7" * 64)

    def fake_remote_text(_values, command: str, *, timeout: int = 60) -> str:
        del timeout
        if command == "sudo -n /opt/costflow/backup_watchdog.sh":
            return ""
        if mod.STORAGE_WATCHDOG_SERVICE in command:
            return (
                "LoadState=loaded\nUser=root\nResult=success\n"
                "OnFailure=costflow-backup-alert@costflow-storage-watchdog.service"
            )
        if mod.STORAGE_WATCHDOG_TIMER in command:
            return "LoadState=loaded\nActiveState=active\nUnitFileState=enabled"
        if command == f"sudo -n cat {mod.STORAGE_WATCHDOG_STATUS_PATH}":
            return json.dumps(watchdog["status"])
        raise AssertionError(command)

    monkeypatch.setattr(mod, "_remote_text", fake_remote_text)

    result = mod.inspect_storage_watchdog({})

    assert result["runtime"]["service"]["on_failure_unit"] == (
        "costflow-backup-alert@costflow-storage-watchdog.service"
    )


def test_snapshot_requires_positive_projection_and_exact_installed_images(monkeypatch) -> None:
    backup = {
        "backup_runtime": _snapshot()["backup_runtime"],
        "backups": _snapshot()["backups"],
        "backup_status": _snapshot()["backup_status"],
        "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
        "cloud_authority": _cloud_authority(),
    }
    monkeypatch.setattr(mod, "inspect_backup_schedule", lambda _values: backup)
    monkeypatch.setattr(mod, "inspect_alerting", lambda _values: _alerting())
    monkeypatch.setattr(
        mod,
        "inspect_storage_watchdog",
        lambda _values: _snapshot()["storage_watchdog"],
    )

    def fake_remote_text(_values, command: str, *, timeout: int = 60) -> str:
        if "image inspect" in command:
            return CURRENT[0] if CURRENT[0] in command else ROLLBACK[0]
        if "image ls" in command:
            return "\n".join([*CURRENT, *ROLLBACK])
        raise AssertionError(command)

    monkeypatch.setattr(mod, "_remote_text", fake_remote_text)
    result = mod.inspect_production_storage_snapshot(
        {},
        expected_current_image_ids=CURRENT,
        expected_rollback_image_ids=ROLLBACK,
        expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
        expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
        expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
        expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
        projected_deploy_bytes=2 * 1024**3,
    )

    assert result["root_used_bytes"] == 32 * 1024**3
    assert result["backup_dir_bytes"] == 2 * 1024**3
    assert set(result["images"]["installed"]) == set(CURRENT + ROLLBACK)
    with pytest.raises(ValueError, match="positive"):
        mod.inspect_production_storage_snapshot(
            {},
            expected_current_image_ids=CURRENT,
            expected_rollback_image_ids=ROLLBACK,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            projected_deploy_bytes=0,
        )


def test_snapshot_rejects_same_recovery_and_signing_key_before_remote_probe(
    monkeypatch,
) -> None:
    def forbidden_remote_probe(_values):
        raise AssertionError("remote backup inspection must not start")

    monkeypatch.setattr(mod, "inspect_backup_schedule", forbidden_remote_probe)

    with pytest.raises(ValueError, match="must differ from the recovery encryption recipient"):
        mod.inspect_production_storage_snapshot(
            {},
            expected_current_image_ids=CURRENT,
            expected_rollback_image_ids=ROLLBACK,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=GPG_RECIPIENT.lower(),
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            projected_deploy_bytes=2 * 1024**3,
        )


@pytest.mark.parametrize("alert_signer", [GPG_RECIPIENT.lower(), CLOUD_AUTHORITY_SIGNER])
def test_snapshot_rejects_reused_alert_signer_before_remote_probe(
    monkeypatch,
    alert_signer: str,
) -> None:
    def forbidden_remote_probe(_values):
        raise AssertionError("remote backup inspection must not start")

    monkeypatch.setattr(mod, "inspect_backup_schedule", forbidden_remote_probe)

    with pytest.raises(ValueError, match="alert receipt signer must differ"):
        mod.inspect_production_storage_snapshot(
            {},
            expected_current_image_ids=CURRENT,
            expected_rollback_image_ids=ROLLBACK,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=alert_signer,
            projected_deploy_bytes=2 * 1024**3,
        )


def test_backup_status_rejects_v1_and_missing_daily_globals(monkeypatch) -> None:
    payload = {
        "schema": "costflow.backup_status.v1",
        "kind": "daily",
        "captured_at": NOW.isoformat(),
        "components": {"database": _component("a" * 64, "cos", "onedrive")},
    }
    monkeypatch.setattr(mod, "_remote_text", lambda *_args, **_kwargs: json.dumps(payload))
    with pytest.raises(ValueError, match="contract"):
        mod._read_backup_status({}, kind="daily")

    payload["schema"] = mod.SERVER_BACKUP_STATUS_SCHEMA
    with pytest.raises(ValueError, match="components"):
        mod._read_backup_status({}, kind="daily")


def test_build_report_never_runs_server_restore(monkeypatch, tmp_path: Path) -> None:
    env_file = tmp_path / "phase9.env"
    env_file.write_text(
        "PHASE9_SSH_HOST=x\nPHASE9_SSH_USER=u\nPHASE9_SSH_KEY_PATH=k\n",
        encoding="utf-8",
    )
    trust_path, private_key = _trust_material(tmp_path)
    cos = _restore_file(tmp_path, "cos", age=timedelta(days=15), private_key=private_key)
    onedrive = _restore_file(
        tmp_path,
        "onedrive",
        age=timedelta(days=60),
        private_key=private_key,
    )
    trust_sha256 = hashlib.sha256(trust_path.read_bytes()).hexdigest()
    monkeypatch.setattr(
        mod,
        "inspect_production_storage_snapshot",
        lambda *a, **k: _snapshot(trust_sha256),
    )
    monkeypatch.setattr(
        mod,
        "inspect_monitoring",
        lambda _values: {"business_api_health_monitor": True, "postgres_health_monitor": True},
    )
    monkeypatch.setattr(
        mod,
        "inspect_audit_retention",
        lambda _values: {"configured_180_days": True},
    )

    report = mod.build_report(
        env_file=env_file,
        timestamp="20260902T080000Z",
        cos_restore_evidence=cos,
        onedrive_restore_evidence=onedrive,
        restore_trust_policy=trust_path,
        expected_current_image_ids=CURRENT,
        expected_rollback_image_ids=ROLLBACK,
        expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
        expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
        expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
        expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
        expected_service_image_ids=SERVICE_IMAGE_BINDINGS,
        projected_deploy_bytes=2 * 1024**3,
        now=NOW,
    )

    assert report["mode"] == "inspect-external-recovery"
    assert report["ready"] is True
    source = Path(mod.__file__).read_text(encoding="utf-8")
    assert "gpg --decrypt" not in source
    assert "pg_restore" not in source


def test_storage_gate_output_is_standalone_and_immutable(tmp_path: Path) -> None:
    output = tmp_path / "production-storage-gate.json"
    payload = {"schema": mod.PRODUCTION_STORAGE_GATE_SCHEMA, "ready": True}

    mod._write_immutable_json(output, payload)

    assert json.loads(output.read_text(encoding="utf-8")) == payload
    with pytest.raises(ValueError, match="refusing to overwrite"):
        mod._write_immutable_json(output, payload)


def test_evidence_collector_has_no_monitoring_install_or_remote_write_mode() -> None:
    source = Path(mod.__file__).read_text(encoding="utf-8")

    assert "--install-basic-monitoring" not in source
    assert "install_basic_monitoring" not in source
    assert "sudo -n install" not in source
    assert "costflow-monitor.cron" not in source
