from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.production_storage_gate import (
    CLOUD_AUTHORITY_READBACK_SCHEMA,
    EXTERNAL_ALERT_READBACK_SCHEMA,
    PRODUCTION_STORAGE_GATE_SCHEMA,
    RESTORE_TRUST_POLICY_SCHEMA,
    canonical_signed_restore_bytes,
    validate_production_storage_gate,
)

NOW = datetime(2026, 9, 2, 8, 0, tzinfo=UTC)
CURRENT = {"sha256:" + "a" * 64}
ROLLBACK = {"sha256:" + "b" * 64}
CLOUD_AUTHORITY_SHA256 = "0" * 64
GPG_RECIPIENT = "F" * 40
CLOUD_AUTHORITY_SIGNER = "E" * 40
ALERT_RECEIPT_SIGNER = "D" * 40
SERVICE_IMAGE_BINDINGS = {
    "business_api": next(iter(CURRENT)),
    "projection_job_executor": next(iter(CURRENT)),
    "diagnostics_retention": next(iter(CURRENT)),
    "admin_service": next(iter(CURRENT)),
    "ai-gateway": next(iter(CURRENT)),
}


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _trust_material(tmp_path: Path) -> tuple[Path, Ed25519PrivateKey, str]:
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
                "schema": RESTORE_TRUST_POLICY_SCHEMA,
                "publishers": [
                    {
                        "publisher_id": "independent-restore-auditor",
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
    return path, private_key, hashlib.sha256(path.read_bytes()).hexdigest()


def _status_component(digest: str, objects: dict[str, dict[str, object]]) -> dict[str, object]:
    return {"sha256": digest, "encrypted": True, "objects": objects}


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


def _recovery(
    *,
    private_key: Ed25519PrivateKey,
    source: str,
    age: timedelta,
    object_ref: str,
    digest: str,
) -> dict[str, object]:
    captured_at = NOW - age
    attestation = {
        "source": source,
        "captured_at": captured_at.isoformat(),
        "attestation_id": f"restore-{source}-20260902",
        "backup": {
            "object": object_ref,
            "sha256": digest,
            "hash_readback_verified": True,
        },
        "isolated": True,
        "ephemeral_environment": True,
        "server_decryption_performed": False,
        "server_private_key_present": False,
        "execution": {
            "provider": "independent-cloud-runner",
            "environment_id_sha256": _digest(f"environment:{source}"),
            "run_id_sha256": _digest(f"run:{source}"),
            "external": True,
            "ephemeral": True,
            "production_server_contacted": False,
            "ciphertext_sha256_readback": digest,
            "database_restore_id_sha256": _digest(f"database:{source}"),
            "environment_destroyed": True,
            "environment_destroy_receipt_sha256": _digest(f"destroy:{source}"),
            "command_results": _command_results(source, captured_at),
        },
        "checks": {
            "schema": True,
            "key_table_counts": {"auth.users": 8, "public.flow_transactions": 130},
            "authentication": True,
            "representative_api": True,
            "background_jobs": True,
        },
        "ready": True,
    }
    publisher_id = "independent-restore-auditor"
    evidence_ref = f"isolated://restore/{source}-20260902.json"
    evidence_sha256 = _digest(f"evidence:{source}")
    signature = private_key.sign(
        canonical_signed_restore_bytes(
            publisher_id=publisher_id,
            evidence_ref=evidence_ref,
            evidence_sha256=evidence_sha256,
            attestation=attestation,
        )
    )
    return {
        "evidence_ref": evidence_ref,
        "evidence_sha256": evidence_sha256,
        "publisher_id": publisher_id,
        "attestation": attestation,
        "signature": base64.b64encode(signature).decode(),
    }


def _readback(name: str, value: str) -> dict[str, object]:
    return {
        "checked_at": (NOW - timedelta(minutes=5)).isoformat(),
        "response_sha256": _digest(f"response:{name}"),
        "verified": True,
        "value": value,
    }


def _cloud_authority() -> dict[str, object]:
    return {
        "schema": CLOUD_AUTHORITY_READBACK_SCHEMA,
        "captured_at": (NOW - timedelta(minutes=5)).isoformat(),
        "valid_until": (NOW + timedelta(days=20)).isoformat(),
        "cos": {
            "remote": "cos-private:costflow-backups",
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
            "remote": "onedrive-backup:CostFlowBackups",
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
        "schema": EXTERNAL_ALERT_READBACK_SCHEMA,
        "captured_at": (NOW - timedelta(minutes=2)).isoformat(),
        "on_failure_unit": "costflow-backup-alert@costflow-backup.service",
        "handler": {
            "name": "costflow-backup-alert@.service",
            "load_state": "loaded",
            "user": "root",
        },
        "provider": "pagerduty",
        "target_id_sha256": "5" * 64,
        "curl_config_sha256": "6" * 64,
        "receipt_signer_fingerprint": ALERT_RECEIPT_SIGNER,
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


def _watchdog(trust_policy_sha256: str) -> dict[str, object]:
    current = next(iter(CURRENT))
    rollback = next(iter(ROLLBACK))
    container_by_service = {
        "business_api": "costflow-business-api",
        "projection_job_executor": "costflow-projection-job-executor",
        "diagnostics_retention": "costflow-diagnostics-retention",
        "admin_service": "costflow-admin",
        "ai-gateway": "ai-gateway",
    }
    all_running = {
        container: {
            "image_id": current,
            "driver": "json-file",
            "max_size": "10m",
            "max_file": "3",
        }
        for container in container_by_service.values()
    }
    authority = {
        "schema": CLOUD_AUTHORITY_READBACK_SCHEMA,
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
                "name": "costflow-storage-watchdog.service",
                "load_state": "loaded",
                "user": "root",
                "result": "success",
                "on_failure_unit": "costflow-backup-alert@costflow-storage-watchdog.service",
            },
            "timer": {
                "name": "costflow-storage-watchdog.timer",
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
            },
        },
        "status": {
            "schema": "costflow.storage_watchdog_status.v1",
            "captured_at": (NOW - timedelta(minutes=1)).isoformat(),
            "backup_timer": {
                "name": "costflow-backup.timer",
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
                    "captured_at": (NOW - timedelta(minutes=45)).isoformat(),
                    "age_limit_seconds": 2 * 60 * 60,
                    "cloud_authority": authority,
                },
                "daily": {
                    "captured_at": (NOW - timedelta(hours=20)).isoformat(),
                    "age_limit_seconds": 26 * 60 * 60,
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
                "current": [current],
                "rollback": [rollback],
                "installed": [current, rollback],
            },
            "all_running_container_logging": {
                "count": len(all_running),
                "containers": all_running,
            },
            "service_logging": {
                service: {
                    "container": container,
                    "image_id": current,
                    "driver": "json-file",
                    "max_size": "10m",
                    "max_file": "3",
                }
                for service, container in container_by_service.items()
            },
            "ready": True,
        },
    }


def _payload(private_key: Ed25519PrivateKey, trust_policy_sha256: str) -> dict[str, object]:
    return {
        "schema": PRODUCTION_STORAGE_GATE_SCHEMA,
        "captured_at": (NOW - timedelta(minutes=2)).isoformat(),
        "root_total_bytes": 64 * 1024**3,
        "root_used_bytes": 32 * 1024**3,
        "root_free_bytes": 30 * 1024**3,
        "backup_dir_bytes": 2 * 1024**3,
        "projected_deploy_bytes": 2 * 1024**3,
        "projected_post_deploy_free_bytes": 28 * 1024**3,
        "backup_runtime": {
            "service": {
                "name": "costflow-backup.service",
                "load_state": "loaded",
                "user": "root",
                "result": "success",
            },
            "timer": {
                "name": "costflow-backup.timer",
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
            },
            "public_key_fingerprints": [CLOUD_AUTHORITY_SIGNER, GPG_RECIPIENT],
            "secret_key_count": 0,
            "runtime_plaintext_backup_count": 0,
            "legacy_onedrive_cron": {
                "path": "/etc/cron.d/costflow-onedrive",
                "present": False,
            },
        },
        "alerting": _alerting(),
        "backups": {
            "cos_hourly": {
                "captured_at": (NOW - timedelta(minutes=45)).isoformat(),
                "object": "cos-private:costflow-backups/hourly/id/database.dump.gpg",
                "sha256": "c" * 64,
                "encrypted": True,
                "hash_readback_verified": True,
            },
            "onedrive_daily": {
                "captured_at": (NOW - timedelta(hours=20)).isoformat(),
                "object": "onedrive-backup:CostFlowBackups/daily/id/database.dump.gpg",
                "sha256": "d" * 64,
                "encrypted": True,
                "hash_readback_verified": True,
            },
        },
        "backup_status": {
            "hourly": {
                "captured_at": (NOW - timedelta(minutes=45)).isoformat(),
                "kind": "hourly",
                "gpg_recipient_fingerprint": GPG_RECIPIENT,
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority_signature_sha256": "9" * 64,
                "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                "cloud_authority": _cloud_authority(),
                "components": {
                    "database": _status_component(
                        "c" * 64,
                        {
                            "cos": {
                                "object": "cos-private:costflow-backups/hourly/id/database.dump.gpg",
                                "hash_readback_verified": True,
                            }
                        },
                    )
                },
            },
            "daily": {
                "captured_at": (NOW - timedelta(hours=20)).isoformat(),
                "kind": "daily",
                "gpg_recipient_fingerprint": GPG_RECIPIENT,
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority_signature_sha256": "9" * 64,
                "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                "cloud_authority": _cloud_authority(),
                "components": {
                    "database": _status_component(
                        "d" * 64,
                        {
                            "cos": {
                                "object": "cos-private:costflow-backups/daily/id/database.dump.gpg",
                                "hash_readback_verified": True,
                            },
                            "onedrive": {
                                "object": "onedrive-backup:CostFlowBackups/daily/id/database.dump.gpg",
                                "hash_readback_verified": True,
                            },
                        },
                    ),
                    "globals": _status_component(
                        "8" * 64,
                        {
                            "cos": {
                                "object": "cos-private:costflow-backups/daily/id/globals.sql.gpg",
                                "hash_readback_verified": True,
                            },
                            "onedrive": {
                                "object": "onedrive-backup:CostFlowBackups/daily/id/globals.sql.gpg",
                                "hash_readback_verified": True,
                            },
                        },
                    ),
                },
            },
        },
        "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
        "cloud_authority": _cloud_authority(),
        "restore_trust_policy_sha256": trust_policy_sha256,
        "recovery": {
            "cos_monthly": _recovery(
                private_key=private_key,
                source="cos",
                age=timedelta(days=20),
                object_ref="cos-private:costflow-backups/monthly/id/database.dump.gpg",
                digest="e" * 64,
            ),
            "onedrive_quarterly": _recovery(
                private_key=private_key,
                source="onedrive",
                age=timedelta(days=80),
                object_ref="onedrive-backup:CostFlowBackups/monthly/id/database.dump.gpg",
                digest="f" * 64,
            ),
        },
        "service_image_bindings": dict(SERVICE_IMAGE_BINDINGS),
        "storage_watchdog": _watchdog(trust_policy_sha256),
        "images": {
            "current": sorted(CURRENT),
            "rollback": sorted(ROLLBACK),
            "installed": sorted(CURRENT | ROLLBACK),
        },
    }


def _validate(
    payload: dict[str, object],
    trust_policy: Path,
    *,
    cloud_authority_signer: str = CLOUD_AUTHORITY_SIGNER,
    alert_receipt_signer: str = ALERT_RECEIPT_SIGNER,
) -> dict[str, object]:
    return validate_production_storage_gate(
        payload,
        expected_current_image_ids=CURRENT,
        expected_rollback_image_ids=ROLLBACK,
        restore_trust_policy=trust_policy,
        expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
        expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
        expected_cloud_authority_signer_fingerprint=cloud_authority_signer,
        expected_alert_receipt_signer_fingerprint=alert_receipt_signer,
        now=NOW,
    )


def _mutate_all_cloud_authority(payload: dict[str, object], mutation) -> None:
    mutation(payload["cloud_authority"])
    mutation(payload["backup_status"]["hourly"]["cloud_authority"])
    mutation(payload["backup_status"]["daily"]["cloud_authority"])


def test_storage_gate_accepts_only_bound_dual_cloud_and_signed_recovery(tmp_path: Path) -> None:
    trust_policy, private_key, trust_sha256 = _trust_material(tmp_path)
    result = _validate(_payload(private_key, trust_sha256), trust_policy)

    assert result["ready"] is True
    assert result["root_used_bytes"] == 32 * 1024**3
    assert result["cloud_authority"]["cos"]["provider"] == "TencentCOS"  # type: ignore[index]
    assert result["alerting"]["configured"] is True  # type: ignore[index]
    assert result["recovery"]["cos_monthly"]["signature_readback"]["verified"] is True  # type: ignore[index]


def test_storage_gate_rejects_same_recovery_recipient_and_authority_signer(
    tmp_path: Path,
) -> None:
    trust_policy, private_key, trust_sha256 = _trust_material(tmp_path)

    with pytest.raises(ValueError, match="must differ from the recovery encryption recipient"):
        _validate(
            _payload(private_key, trust_sha256),
            trust_policy,
            cloud_authority_signer=GPG_RECIPIENT.lower(),
        )


@pytest.mark.parametrize("alert_signer", [GPG_RECIPIENT.lower(), CLOUD_AUTHORITY_SIGNER])
def test_storage_gate_rejects_alert_signer_reused_for_backup_authority(
    tmp_path: Path,
    alert_signer: str,
) -> None:
    trust_policy, private_key, trust_sha256 = _trust_material(tmp_path)

    with pytest.raises(ValueError, match="alert receipt signer must differ"):
        _validate(
            _payload(private_key, trust_sha256),
            trust_policy,
            alert_receipt_signer=alert_signer,
        )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda p: p.update(root_free_bytes=15 * 1024**3 - 1), "root free space"),
        (
            lambda p: p.update(root_used_bytes=43 * 1024**3, root_free_bytes=20 * 1024**3),
            "usage",
        ),
        (lambda p: p.update(backup_dir_bytes=3 * 1024**3 + 1), "backup directory"),
        (lambda p: p.update(projected_deploy_bytes=0), "projected deploy bytes"),
        (
            lambda p: p.update(projected_post_deploy_free_bytes=12 * 1024**3 - 1),
            "projected post-deploy",
        ),
        (
            lambda p: p["backup_runtime"]["service"].update(user="ubuntu"),  # type: ignore[index]
            "root",
        ),
        (
            lambda p: p["backup_runtime"].update(secret_key_count=1),  # type: ignore[union-attr]
            "private key",
        ),
        (
            lambda p: p["backup_runtime"].update(runtime_plaintext_backup_count=1),  # type: ignore[union-attr]
            "plaintext",
        ),
        (
            lambda p: p["backup_runtime"]["legacy_onedrive_cron"].update(present=True),  # type: ignore[index]
            "legacy OneDrive cron",
        ),
        (
            lambda p: p["alerting"].update(provider="local"),  # type: ignore[union-attr]
            "external provider",
        ),
        (
            lambda p: p["alerting"].update(cryptographic_preflight_verified=False),  # type: ignore[union-attr]
            "not configured",
        ),
        (
            lambda p: p["alerting"].update(receipt_signer_fingerprint="C" * 40),  # type: ignore[union-attr]
            "approved receipt signer",
        ),
        (
            lambda p: p["backups"]["cos_hourly"].update(encrypted=False),  # type: ignore[index]
            "encrypted",
        ),
        (
            lambda p: p["backup_status"]["daily"]["components"].pop("globals"),  # type: ignore[index]
            "daily backup components",
        ),
        (
            lambda p: _mutate_all_cloud_authority(
                p, lambda authority: authority["cos"].update(provider="aws")
            ),
            "Tencent COS",
        ),
        (
            lambda p: _mutate_all_cloud_authority(
                p,
                lambda authority: authority["cos"]["readback"]["private_acl"].update(
                    value="public-read"
                ),
            ),
            "private ACL",
        ),
        (
            lambda p: _mutate_all_cloud_authority(
                p,
                lambda authority: authority["cos"]["readback"]["versioning"].update(verified=False),
            ),
            "provider readback",
        ),
        (
            lambda p: _mutate_all_cloud_authority(
                p,
                lambda authority: authority["onedrive"].update(
                    authority_id="tencent-cos:account-a:bucket-a"
                ),
            ),
            "authority",
        ),
        (
            lambda p: p["recovery"]["cos_monthly"].update(signature="invalid"),  # type: ignore[index]
            "signature",
        ),
        (
            lambda p: p["recovery"]["cos_monthly"].update(  # type: ignore[index]
                evidence_ref="isolated://restore/substituted.json"
            ),
            "signature",
        ),
        (
            lambda p: p["recovery"]["cos_monthly"].update(evidence_sha256="8" * 64),  # type: ignore[index]
            "signature",
        ),
        (
            lambda p: p["recovery"]["cos_monthly"]["attestation"]["execution"][  # type: ignore[index]
                "command_results"
            ].pop("restore"),
            "signature",
        ),
        (
            lambda p: p["recovery"]["onedrive_quarterly"]["attestation"].update(  # type: ignore[index]
                server_private_key_present=True
            ),
            "signature",
        ),
        (
            lambda p: p["images"].update(installed=sorted(CURRENT)),  # type: ignore[union-attr]
            "installed Docker images",
        ),
        (
            lambda p: p["storage_watchdog"]["runtime"]["timer"].update(  # type: ignore[index]
                unit_file_state="disabled"
            ),
            "watchdog timer",
        ),
        (
            lambda p: p["storage_watchdog"]["runtime"]["service"].update(  # type: ignore[index]
                on_failure_unit=""
            ),
            "watchdog service",
        ),
        (
            lambda p: p["storage_watchdog"]["status"]["service_logging"][  # type: ignore[index]
                "admin_service"
            ].update(image_id=next(iter(ROLLBACK))),
            "admin_service image",
        ),
        (
            lambda p: p["storage_watchdog"]["status"]["service_logging"]["ai-gateway"].update(  # type: ignore[index]
                image_id=next(iter(ROLLBACK))
            ),
            "ai-gateway image",
        ),
        (
            lambda p: p["storage_watchdog"]["status"]["backup_freshness"]["hourly"][  # type: ignore[index]
                "cloud_authority"
            ].update(fresh=False),
            "cloud authority",
        ),
    ],
)
def test_storage_gate_fails_closed(mutation, message: str, tmp_path: Path) -> None:
    trust_policy, private_key, trust_sha256 = _trust_material(tmp_path)
    payload = _payload(private_key, trust_sha256)
    mutation(payload)

    with pytest.raises(ValueError, match=message):
        _validate(payload, trust_policy)


def test_storage_gate_rejects_wrong_restore_trust_policy(tmp_path: Path) -> None:
    trust_policy, private_key, trust_sha256 = _trust_material(tmp_path)
    payload = _payload(private_key, trust_sha256)
    payload["restore_trust_policy_sha256"] = "8" * 64

    with pytest.raises(ValueError, match="trust policy"):
        _validate(payload, trust_policy)
