from __future__ import annotations

import base64
import hashlib
import json
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_deploy as deploy  # noqa: E402
import production_storage_gate as storage_gate  # noqa: E402
from phase9_business_api_deploy import (  # noqa: E402
    _compose_patched,
    _deploy_env_updates,
    _kong_patched,
    _mask_sensitive_diff,
    _upsert_env_lines,
)

CLOUD_AUTHORITY_SHA256 = "0" * 64
GPG_RECIPIENT = "F" * 40
CLOUD_AUTHORITY_SIGNER = "E" * 40
ALERT_RECEIPT_SIGNER = "D" * 40
MIN_FLOOR_IMAGE_ID = "sha256:" + "6" * 64
MIN_FLOOR_ROLLBACK_IMAGE_ID = "sha256:" + "7" * 64


def _min_floor_storage_gate() -> dict[str, object]:
    return {
        "images": {
            "current": [MIN_FLOOR_IMAGE_ID],
            "rollback": [MIN_FLOOR_ROLLBACK_IMAGE_ID],
        },
        "service_image_bindings": {
            service: MIN_FLOOR_IMAGE_ID
            for service in (
                "business_api",
                "projection_job_executor",
                "diagnostics_retention",
            )
        },
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _migration_ledger_stdout(
    contracts: tuple[dict[str, str], ...] | None = None,
) -> str:
    selected = contracts or deploy._migration_contracts()
    return "".join(
        f"{contract['version']}|{contract['filename']}|{contract['ledger_sha256']}\n"
        for contract in selected
    )


def _migration_schema_stdout() -> str:
    tokens = sorted(set().union(*deploy._MIGRATION_SCHEMA_TOKENS.values()))
    return (
        "\n".join(tokens)
        + "\n"
        + "generated_definitions|"
        + json.dumps(deploy._MIGRATION_043_GENERATED_EXPRESSIONS, sort_keys=True)
        + "\nindex_definitions|"
        + json.dumps(deploy._MIGRATION_043_INDEX_DEFINITIONS, sort_keys=True)
        + "\n"
    )


def _vendor_upgrade_stdout(*, legacy_null_count: int = 0) -> str:
    return json.dumps(
        {
            "schema": "costflow.vendor_match_key_upgrade.v1",
            "algorithm": "python.str.casefold.v1",
            "batch_size": 1000,
            "legacy_null_count": legacy_null_count,
            "updated_count": legacy_null_count,
            "verified_row_count": 3,
            "remaining_null_count": 0,
            "mismatch_count": 0,
            "verification_sha256": "a" * 64,
            "resolution_coverage": {
                "active_identity_count": 3,
                "current_resolution_count": 3,
                "missing_resolution_count": 0,
                "duplicate_resolution_count": 0,
                "stale_batch_count": 0,
                "stale_revision_count": 0,
                "missing_match_key_count": 0,
                "authority": "active_leaf_source_identity",
                "verified": True,
            },
            "verified": True,
        }
    )


def _write_business_scenario(
    tmp_path: Path,
    *,
    archive: Path,
    commit: str,
    tree: str,
) -> tuple[Path, dict[str, str]]:
    binding = {
        "release_version": "2.2.2",
        "commit": commit,
        "tree": tree,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": _sha256(archive),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    path = tmp_path / "business-scenario.json"
    path.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    return path, binding


def _write_production_backup_evidence(
    tmp_path: Path,
    *,
    binding: dict[str, str],
) -> Path:
    path = tmp_path / "production-prewrite-backup.json"
    backups = {
        name: {
            "reference": f"immutable://costflow/{name}",
            "bytes": index + 1,
            "sha256": f"{index + 3:x}" * 64,
            "readback_verified": True,
        }
        for index, name in enumerate(sorted(deploy._PRODUCTION_BACKUP_COMPONENTS))
    }
    path.write_text(
        json.dumps(
            {
                "schema": deploy.PRODUCTION_PREWRITE_BACKUP_SCHEMA,
                "release_version": binding["release_version"],
                "binding": binding,
                "backups": backups,
                "production_identity_sha256": "a" * 64,
                "captured_at": "2026-07-14T01:30:00+00:00",
                "ready": True,
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_production_storage_evidence(
    tmp_path: Path,
    *,
    captured_at: datetime,
    root_free_bytes: int = 18 * 1024**3,
) -> tuple[Path, Path]:
    path = tmp_path / "production-storage-gate.json"
    trust_path = tmp_path / "restore-trust-policy.json"
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    public_der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    public_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    trust_path.write_text(
        json.dumps(
            {
                "schema": storage_gate.RESTORE_TRUST_POLICY_SCHEMA,
                "publishers": [
                    {
                        "publisher_id": "independent-restore-auditor",
                        "algorithm": "ed25519",
                        "public_key_pem": public_pem,
                        "public_key_sha256": hashlib.sha256(public_der).hexdigest(),
                        "allowed_sources": ["cos", "onedrive"],
                    }
                ],
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    trust_sha256 = _sha256(trust_path)
    cos_hourly_object = "cos-private:costflow-backups/hourly/id/database.dump.gpg"
    daily_cos_object = "cos-private:costflow-backups/daily/id/database.dump.gpg"
    daily_onedrive_object = "onedrive-backup:CostFlowBackups/daily/id/database.dump.gpg"

    def digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    def readback(name: str, value: str) -> dict[str, object]:
        return {
            "checked_at": captured_at.isoformat(),
            "response_sha256": digest(f"response:{name}"),
            "verified": True,
            "value": value,
        }

    def cloud_authority() -> dict[str, object]:
        return {
            "schema": storage_gate.CLOUD_AUTHORITY_READBACK_SCHEMA,
            "captured_at": captured_at.isoformat(),
            "valid_until": (captured_at + timedelta(days=20)).isoformat(),
            "cos": {
                "remote": "cos-private:costflow-backups",
                "authority_id": "tencent-cos:account-a:bucket-a",
                "backend": "s3",
                "provider": "TencentCOS",
                "readback": {
                    "private_acl": readback("cos-acl", "private"),
                    "versioning": readback("cos-versioning", "Enabled"),
                    "server_side_encryption": readback("cos-sse", "AES256"),
                },
            },
            "onedrive": {
                "remote": "onedrive-backup:CostFlowBackups",
                "authority_id": "onedrive:tenant-b:drive-b",
                "backend": "onedrive",
                "provider": "MicrosoftOneDrive",
                "readback": {
                    "destination_identity": readback("onedrive-destination", "tenant-b/drive-b")
                },
            },
        }

    def recovery(source: str, object_ref: str, backup_sha256: str) -> dict[str, object]:
        commands = {
            name: {
                "command_sha256": digest(f"{source}:command:{name}"),
                "stdout_sha256": digest(f"{source}:stdout:{name}"),
                "stderr_sha256": digest(f"{source}:stderr:{name}"),
                "exit_code": 0,
                "result": "success",
                "completed_at": captured_at.isoformat(),
            }
            for name in (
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
        }
        attestation = {
            "source": source,
            "captured_at": captured_at.isoformat(),
            "attestation_id": f"restore-{source}-fixture",
            "backup": {
                "object": object_ref,
                "sha256": backup_sha256,
                "hash_readback_verified": True,
            },
            "isolated": True,
            "ephemeral_environment": True,
            "server_decryption_performed": False,
            "server_private_key_present": False,
            "execution": {
                "provider": "independent-cloud-runner",
                "environment_id_sha256": digest(f"environment:{source}"),
                "run_id_sha256": digest(f"run:{source}"),
                "external": True,
                "ephemeral": True,
                "production_server_contacted": False,
                "ciphertext_sha256_readback": backup_sha256,
                "database_restore_id_sha256": digest(f"database:{source}"),
                "environment_destroyed": True,
                "environment_destroy_receipt_sha256": digest(f"destroy:{source}"),
                "command_results": commands,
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
        publisher_id = "independent-restore-auditor"
        evidence_ref = f"immutable://restore/{source}.json"
        evidence_sha256 = digest(f"evidence:{source}")
        signature = private_key.sign(
            storage_gate.canonical_signed_restore_bytes(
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

    current_image = "sha256:" + "6" * 64
    rollback_image = "sha256:" + "7" * 64
    containers = {
        "business_api": "costflow-business-api",
        "projection_job_executor": "costflow-projection-job-executor",
        "diagnostics_retention": "costflow-diagnostics-retention",
        "admin_service": "costflow-admin",
        "ai-gateway": "ai-gateway",
    }
    watchdog_authority = {
        "schema": storage_gate.CLOUD_AUTHORITY_READBACK_SCHEMA,
        "captured_at": captured_at.isoformat(),
        "valid_until": (captured_at + timedelta(days=20)).isoformat(),
        "fresh": True,
        "evidence_sha256": CLOUD_AUTHORITY_SHA256,
        "signature_sha256": "9" * 64,
        "signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
        "gpg_recipient_fingerprint": GPG_RECIPIENT,
    }
    running = {
        container: {
            "image_id": current_image,
            "driver": "json-file",
            "max_size": "10m",
            "max_file": "3",
        }
        for container in containers.values()
    }
    watchdog = {
        "runtime": {
            "service": {
                "name": "costflow-storage-watchdog.service",
                "load_state": "loaded",
                "user": "root",
                "result": "success",
                "on_failure_unit": ("costflow-backup-alert@costflow-storage-watchdog.service"),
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
            "captured_at": captured_at.isoformat(),
            "backup_timer": {
                "name": "costflow-backup.timer",
                "load_state": "loaded",
                "active_state": "active",
                "unit_file_state": "enabled",
            },
            "root_filesystem": {
                "total_bytes": 64 * 1024**3,
                "used_bytes": 32 * 1024**3,
                "free_bytes": root_free_bytes,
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
                    "captured_at": captured_at.isoformat(),
                    "age_limit_seconds": 7200,
                    "cloud_authority": watchdog_authority,
                },
                "daily": {
                    "captured_at": captured_at.isoformat(),
                    "age_limit_seconds": 93600,
                    "cloud_authority": watchdog_authority,
                },
            },
            "restore_receipts": {
                "cos_monthly": {
                    "source": "cos",
                    "cryptographically_verified": True,
                    "environment_destroyed": True,
                    "trust_policy_sha256": trust_sha256,
                    "signature_sha256": "1" * 64,
                    "envelope_sha256": "2" * 64,
                },
                "onedrive_quarterly": {
                    "source": "onedrive",
                    "cryptographically_verified": True,
                    "environment_destroyed": True,
                    "trust_policy_sha256": trust_sha256,
                    "signature_sha256": "3" * 64,
                    "envelope_sha256": "4" * 64,
                },
            },
            "images": {
                "current": [current_image],
                "rollback": [rollback_image],
                "installed": [current_image, rollback_image],
            },
            "all_running_container_logging": {
                "count": len(running),
                "containers": running,
            },
            "service_logging": {
                service: {
                    "container": container,
                    "image_id": current_image,
                    "driver": "json-file",
                    "max_size": "10m",
                    "max_file": "3",
                }
                for service, container in containers.items()
            },
            "ready": True,
        },
    }

    path.write_text(
        json.dumps(
            {
                "schema": storage_gate.PRODUCTION_STORAGE_GATE_SCHEMA,
                "captured_at": captured_at.isoformat(),
                "root_total_bytes": 64 * 1024**3,
                "root_used_bytes": 32 * 1024**3,
                "root_free_bytes": root_free_bytes,
                "backup_dir_bytes": 2 * 1024**3,
                "projected_deploy_bytes": 2 * 1024**3,
                "projected_post_deploy_free_bytes": root_free_bytes - 2 * 1024**3,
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
                    "legacy_onedrive_cron": {
                        "path": "/etc/cron.d/costflow-onedrive",
                        "present": False,
                    },
                    "public_key_fingerprints": [CLOUD_AUTHORITY_SIGNER, GPG_RECIPIENT],
                    "secret_key_count": 0,
                    "runtime_plaintext_backup_count": 0,
                },
                "alerting": {
                    "schema": storage_gate.EXTERNAL_ALERT_READBACK_SCHEMA,
                    "captured_at": captured_at.isoformat(),
                    "on_failure_unit": "costflow-backup-alert@costflow-backup.service",
                    "handler": {
                        "name": "costflow-backup-alert@.service",
                        "load_state": "loaded",
                        "user": "root",
                    },
                    "provider": "external-alert-provider",
                    "target_id_sha256": digest("alert-target"),
                    "curl_config_sha256": digest("alert-curl-config"),
                    "receipt_signer_fingerprint": ALERT_RECEIPT_SIGNER,
                    "cryptographic_preflight_verified": True,
                    "last_test": {
                        "delivered_at": captured_at.isoformat(),
                        "event_id": "00000000-0000-4000-8000-000000000001",
                        "event_id_sha256": digest("00000000-0000-4000-8000-000000000001"),
                        "delivery_id_sha256": digest("alert-delivery"),
                        "receipt_sha256": digest("alert-receipt"),
                        "signed_receipt_path": (
                            "/opt/costflow/alert-receipts/"
                            "canary-00000000-0000-4000-8000-000000000001.asc"
                        ),
                        "status": "accepted",
                    },
                    "configured": True,
                },
                "backups": {
                    "cos_hourly": {
                        "captured_at": captured_at.isoformat(),
                        "object": cos_hourly_object,
                        "sha256": "4" * 64,
                        "encrypted": True,
                        "hash_readback_verified": True,
                    },
                    "onedrive_daily": {
                        "captured_at": captured_at.isoformat(),
                        "object": daily_onedrive_object,
                        "sha256": "5" * 64,
                        "encrypted": True,
                        "hash_readback_verified": True,
                    },
                },
                "backup_status": {
                    "hourly": {
                        "captured_at": captured_at.isoformat(),
                        "kind": "hourly",
                        "gpg_recipient_fingerprint": GPG_RECIPIENT,
                        "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                        "cloud_authority_signature_sha256": "9" * 64,
                        "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                        "cloud_authority": cloud_authority(),
                        "components": {
                            "database": {
                                "sha256": "4" * 64,
                                "encrypted": True,
                                "objects": {
                                    "cos": {
                                        "object": cos_hourly_object,
                                        "hash_readback_verified": True,
                                    }
                                },
                            }
                        },
                    },
                    "daily": {
                        "captured_at": captured_at.isoformat(),
                        "kind": "daily",
                        "gpg_recipient_fingerprint": GPG_RECIPIENT,
                        "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                        "cloud_authority_signature_sha256": "9" * 64,
                        "cloud_authority_signer_fingerprint": CLOUD_AUTHORITY_SIGNER,
                        "cloud_authority": cloud_authority(),
                        "components": {
                            "database": {
                                "sha256": "5" * 64,
                                "encrypted": True,
                                "objects": {
                                    "cos": {
                                        "object": daily_cos_object,
                                        "hash_readback_verified": True,
                                    },
                                    "onedrive": {
                                        "object": daily_onedrive_object,
                                        "hash_readback_verified": True,
                                    },
                                },
                            },
                            "globals": {
                                "sha256": "8" * 64,
                                "encrypted": True,
                                "objects": {
                                    "cos": {
                                        "object": "cos-private:costflow-backups/daily/id/globals.sql.gpg",
                                        "hash_readback_verified": True,
                                    },
                                    "onedrive": {
                                        "object": "onedrive-backup:CostFlowBackups/daily/id/globals.sql.gpg",
                                        "hash_readback_verified": True,
                                    },
                                },
                            },
                        },
                    },
                },
                "cloud_authority_evidence_sha256": CLOUD_AUTHORITY_SHA256,
                "cloud_authority": cloud_authority(),
                "restore_trust_policy_sha256": trust_sha256,
                "recovery": {
                    "cos_monthly": recovery(
                        "cos",
                        "cos-private:costflow-backups/monthly/id/database.dump.gpg",
                        "a" * 64,
                    ),
                    "onedrive_quarterly": recovery(
                        "onedrive",
                        "onedrive-backup:CostFlowBackups/monthly/id/database.dump.gpg",
                        "c" * 64,
                    ),
                },
                "service_image_bindings": {service: current_image for service in containers},
                "storage_watchdog": watchdog,
                "images": {
                    "current": [current_image],
                    "rollback": [rollback_image],
                    "installed": [current_image, rollback_image],
                },
            }
        ),
        encoding="utf-8",
    )
    return path, trust_path


def test_storage_gate_and_trust_policy_are_each_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate_path, trust_path = _write_production_storage_evidence(
        tmp_path,
        captured_at=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
    )
    expected_gate_sha256 = _sha256(gate_path)
    watched = {gate_path.resolve(), trust_path.resolve()}
    reads = {path: 0 for path in watched}
    original_read_bytes = Path.read_bytes

    def read_bytes_once(path: Path) -> bytes:
        resolved = path.resolve()
        if resolved in reads:
            reads[resolved] += 1
            if reads[resolved] > 1:
                raise AssertionError(f"evidence reopened: {resolved}")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes_once)

    result = deploy._load_production_storage_gate(
        gate_path,
        expected_current_image_ids={"sha256:" + "6" * 64},
        expected_rollback_image_ids={"sha256:" + "7" * 64},
        restore_trust_policy=trust_path,
        expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
        expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
        expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
        expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
        expected_production_storage_evidence_sha256=expected_gate_sha256,
        now=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
    )

    assert result["ready"] is True
    assert set(reads.values()) == {1}


def test_storage_gate_rejects_tampered_bytes_against_caller_approved_hash(
    tmp_path: Path,
) -> None:
    gate_path, trust_path = _write_production_storage_evidence(
        tmp_path,
        captured_at=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
    )
    approved_sha256 = _sha256(gate_path)
    gate_path.write_text(gate_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="approved SHA-256"):
        deploy._load_production_storage_gate(
            gate_path,
            expected_current_image_ids={"sha256:" + "6" * 64},
            expected_rollback_image_ids={"sha256:" + "7" * 64},
            restore_trust_policy=trust_path,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            expected_production_storage_evidence_sha256=approved_sha256,
            now=datetime(2026, 9, 2, 8, 0, tzinfo=UTC),
        )


def test_managed_business_services_require_exact_gate_image_bindings() -> None:
    image_id = "sha256:" + "6" * 64
    services = {
        "business_api": image_id,
        "projection_job_executor": image_id,
        "diagnostics_retention": image_id,
    }

    deploy._require_service_image_bindings(
        {"service_image_bindings": services},
        services,
    )

    wrong = dict(services)
    wrong["projection_job_executor"] = "sha256:" + "9" * 64
    with pytest.raises(ValueError, match="projection_job_executor"):
        deploy._require_service_image_bindings(
            {"service_image_bindings": wrong},
            services,
        )


def _write_public_reopen_evidence(tmp_path: Path) -> Path:
    validation = tmp_path / "public-8443-reopen-validation.json"
    operations = {
        "close": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DeleteFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "reopen": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "CreateFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "verify_reopened": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DescribeFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
    }
    validation.write_text(
        json.dumps(
            {
                "schema": "costflow.public_8443_reopen_validation.v1",
                "mode": "provider_read_only",
                "exit_code": 0,
                "public_rule_identities": ["lighthouse-rule-8443"],
                "protocol": "tcp",
                "port": 8443,
                "command_set_sha256": deploy._canonical_sha256(operations),
                "original_public_rules_sha256": "e" * 64,
                "validated_at": "2026-07-14T01:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    evidence = tmp_path / "public-8443-reopen-plan.json"
    evidence.write_text(
        json.dumps(
            {
                "schema": "costflow.public_8443_reopen_plan.v1",
                "scope": "public_8443_only",
                "public_rule_identities": ["lighthouse-rule-8443"],
                "operations": operations,
                "internal_container_changes": [],
                "validation_artifact": {
                    "path": validation.name,
                    "sha256": _sha256(validation),
                },
            }
        ),
        encoding="utf-8",
    )
    return evidence


def test_compose_patch_inserts_business_api_between_admin_and_studio():
    original = """
name: supabase

services:
  admin_service:
    build: ./admin_service
    expose:
      - "8080"

  studio:
    image: supabase/studio:latest
""".lstrip()
    patched = _compose_patched(original)
    assert "  business_api:\n" in patched
    assert patched.index("  admin_service:") < patched.index("  business_api:")
    assert patched.index("  business_api:") < patched.index("  studio:")
    assert patched.count("  business_api:\n") == 1
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )


def test_compose_patch_updates_existing_business_api_retention_env():
    original = """
services:
  business_api:
    environment:
      BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS: "${BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS:-3600}"
""".lstrip()

    patched = _compose_patched(original)

    assert "  business_api:\n" in patched
    assert 'DIAGNOSTICS_RETENTION_DAYS: "${DIAGNOSTICS_RETENTION_DAYS:-180}"' in patched
    assert 'AUDIT_RETENTION_DAYS: "${AUDIT_RETENTION_DAYS:-3650}"' in patched
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )
    assert patched.count("  business_api:\n") == 1
    assert _compose_patched(patched) == patched


def test_compose_patch_removes_existing_server_builds_for_all_managed_services():
    original = """
services:
  business_api:
    build:
      context: .
      dockerfile: business_api/Dockerfile
    environment:
      BUSINESS_DB_DSN: "${BUSINESS_DB_DSN}"
  projection_job_executor:
    build: ./business_api
    command: [python, -m, business_api.compute_projection_jobs, --loop]
  diagnostics_retention:
    build:
      context: .
    command: [python, -m, business_api.diagnostics_retention_scheduler]
  studio:
    image: supabase/studio:latest
""".lstrip()

    patched = _compose_patched(original)

    assert "    build:" not in patched
    assert "    build: ./business_api" not in patched
    assert (
        patched.count(
            '    image: "${COSTFLOW_BUSINESS_IMAGE:?COSTFLOW_BUSINESS_IMAGE is required}"'
        )
        == 3
    )
    assert patched.count('options: {max-size: "10m", max-file: "3"}') == 3
    assert _compose_patched(patched) == patched


def test_compose_patch_normalizes_existing_wrong_business_api_proxy_value():
    original = """
services:
  business_api:
    environment:
      BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.30"
""".lstrip()

    patched = _compose_patched(original)

    assert 'BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.30"' not in patched
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )
    assert _compose_patched(patched) == patched


def test_kong_patch_inserts_business_api_before_open_auth_routes():
    original = """
_format_version: '2.1'
services:
  - name: costflow-admin
    url: http://admin_service:8080/
    routes:
      - name: costflow-admin-route
        strip_path: true
        paths:
          - /admin-api
  ## Open Auth routes
  - name: auth-v1-open
    url: http://auth:9999/verify
""".lstrip()
    patched = _kong_patched(original)
    assert "  - name: costflow-business-api\n" in patched
    assert patched.index("  - name: costflow-admin") < patched.index(
        "  - name: costflow-business-api"
    )
    assert patched.index("  - name: costflow-business-api") < patched.index("  ## Open Auth routes")
    assert patched.count("  - name: costflow-business-api\n") == 1
    assert "    connect_timeout: 60000\n" in patched
    assert "    read_timeout: 900000\n" in patched
    assert "    write_timeout: 900000\n" in patched
    assert "        request_buffering: false\n" in patched
    assert "        response_buffering: false\n" in patched


def test_kong_patch_repairs_existing_business_api_route_in_place():
    original = """
services:
  - name: costflow-business-api
    url: http://business_api:8080/
    connect_timeout: 1000
    routes:
      - name: costflow-business-api-route
        strip_path: true
        paths:
          - /business-api
  - name: auth-v1-open
    url: http://auth:9999/verify
""".lstrip()
    patched = _kong_patched(original)
    assert patched.count("  - name: costflow-business-api\n") == 1
    assert "    connect_timeout: 60000\n" in patched
    assert "    read_timeout: 900000\n" in patched
    assert "    write_timeout: 900000\n" in patched
    assert "        request_buffering: false\n" in patched
    assert "        response_buffering: false\n" in patched
    assert "  - name: auth-v1-open\n" in patched
    assert _kong_patched(patched) == patched


def test_env_patch_appends_business_api_settings_when_missing():
    original = "POSTGRES_PASSWORD=secret\nANON_KEY=anon\n"

    patched = _upsert_env_lines(
        original,
        {
            "BUSINESS_DB_DSN": "postgresql://costflow_business:pw@db:5432/postgres",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "POSTGRES_PASSWORD=secret\n" in patched
    assert "ANON_KEY=anon\n" in patched
    assert "BUSINESS_DB_DSN=postgresql://costflow_business:pw@db:5432/postgres\n" in patched
    assert "MIN_CLIENT_VERSION=2.2.0\n" in patched


def test_env_patch_replaces_existing_business_api_values():
    original = """
BUSINESS_DB_DSN=old
MIN_CLIENT_VERSION=1.0.0
""".lstrip()

    patched = _upsert_env_lines(
        original,
        {
            "BUSINESS_DB_DSN": "new",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "BUSINESS_DB_DSN=new\n" in patched
    assert "MIN_CLIENT_VERSION=2.2.0\n" in patched
    assert "BUSINESS_DB_DSN=old" not in patched


def test_deploy_env_updates_pick_prod_dsn_and_defaults():
    updates = _deploy_env_updates(
        {
            "PHASE9_PROD_DB_DSN": "postgresql://prod",
            "PHASE9_STAGING_DB_DSN": "postgresql://staging",
        },
        target="prod",
    )

    assert updates["BUSINESS_DB_DSN"] == "postgresql://prod"
    assert updates["MIN_CLIENT_VERSION"] == "2.2.1"
    assert updates["BUSINESS_API_ENABLE_DOCS"] == "0"
    assert updates["BUSINESS_API_TRUSTED_PROXY_IPS"] == "172.18.0.3"
    assert updates["DIAGNOSTICS_RETENTION_DAYS"] == "180"
    assert updates["AUDIT_RETENTION_DAYS"] == "3650"


def test_trusted_proxy_boundary_is_a_fail_closed_ingress_and_kong_subshell():
    command = deploy._trusted_proxy_topology_command("compose -f docker-compose.yml")
    snippet = deploy.NGINX_FORWARDING_SNIPPET.read_text(encoding="utf-8")

    assert command.startswith("(set -eu; ")
    assert command.endswith(")")
    assert deploy.PRODUCTION_NGINX_SITE_PATH in command
    assert "nginx -t" in command
    assert 'test "$all_xff_count" -gt 0' in command
    assert 'test "$exact_xff_count" -eq "$all_xff_count"' in command
    assert "proxy_add_x_forwarded_for" in command
    assert "remote_addr" in command
    assert "config --format json" in command
    assert "services.get" in command
    assert "business_api" in command
    assert "python3 -c" in command
    assert "trusted-proxy-ready" in command
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in snippet
    assert "proxy_add_x_forwarded_for" not in snippet


def test_trusted_proxy_boundary_executes_with_real_bash_command_substitution(tmp_path, monkeypatch):
    token = hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    nginx_path = f"/tmp/costflow-proxy-boundary-{token}.conf"
    monkeypatch.setattr(deploy, "PRODUCTION_NGINX_SITE_PATH", nginx_path)
    command = deploy._trusted_proxy_topology_command("compose -f docker-compose.yml")
    script = f"""
set -eu
trap 'rm -f {nginx_path}' EXIT
printf '%s\n' 'proxy_set_header X-Forwarded-For $remote_addr;' > {nginx_path}
nginx() {{ return 0; }}
sudo() {{ test "$1" = "-n"; shift; "$@"; }}
docker() {{
    if [ "$1" = "compose" ] && [ "$4" = "config" ]; then
        test "$5" = "--format"
        test "$6" = "json"
        if [ "$PROXY_MODE" = "ready" ]; then
            printf '%s\n' '{{"services":{{"business_api":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.3"}}}}}}}}'
        else
            printf '%s\n' '{{"services":{{"business_api":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.30"}}}},"other":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.3"}}}}}}}}'
        fi
        return 0
    fi
    if [ "$1" = "compose" ] && [ "$4" = "ps" ]; then
        test "$5" = "-q"
        test "$6" = "kong"
        printf '%s\n' 'kong-container'
        return 0
    fi
    if [ "$1" = "inspect" ]; then
        test "$4" = "kong-container"
        printf '%s\n' '172.18.0.3'
        return 0
    fi
    return 97
}}
PROXY_MODE=ready
{command}
PROXY_MODE=wrong
export PROXY_MODE
export -f nginx sudo docker
if bash -c {shlex.quote(command)}; then
    exit 88
fi
"""
    shell_command = (
        ["wsl.exe", "-e", "bash", "-c", script]
        if sys.platform == "win32"
        else ["bash", "-c", script]
    )
    try:
        completed = subprocess.run(
            shell_command,
            check=False,
            capture_output=True,
            timeout=30,
        )
    except FileNotFoundError:
        pytest.skip("bash is unavailable for the real shell boundary check")

    stderr = completed.stderr.decode("utf-8", errors="replace")
    stdout = completed.stdout.decode("utf-8", errors="replace")
    assert completed.returncode == 0, stderr
    assert stdout.strip() == "trusted-proxy-ready"


def test_deploy_env_updates_skip_blank_business_db_dsn():
    updates = _deploy_env_updates(
        {
            "PHASE9_PROD_DB_DSN": "",
        },
        target="prod",
    )

    assert "BUSINESS_DB_DSN" not in updates
    assert updates["MIN_CLIENT_VERSION"] == "2.2.1"


def test_mask_sensitive_diff_hides_dsn_values():
    diff = (
        "-BUSINESS_DB_DSN=postgresql://costflow_business:old-secret@db:5432/postgres\n"
        "+BUSINESS_DB_DSN=postgresql://costflow_business:secret@db:5432/postgres\n"
        "+MIN_CLIENT_VERSION=2.2.0\n"
    )

    masked = _mask_sensitive_diff(
        diff,
        {
            "BUSINESS_DB_DSN": "postgresql://costflow_business:secret@db:5432/postgres",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "secret" not in masked
    assert "-BUSINESS_DB_DSN=***" in masked
    assert "+BUSINESS_DB_DSN=***" in masked
    assert "MIN_CLIENT_VERSION=2.2.0" in masked


def test_default_dry_run_is_offline_and_never_inspects_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text(
        "\n".join(
            [
                "PHASE9_SERVER_SUPABASE_DIR=/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE=docker-compose.yml",
                "PHASE9_KONG_YML_PATH=volumes/api/kong.yml",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "deploy-plan.json"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("dry-run must not inspect or mutate a remote host")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)
    monkeypatch.setattr(deploy, "build_plan", forbidden)

    assert (
        deploy.main(
            [
                "--path",
                str(env_path),
                "--json-out",
                str(report_path),
            ]
        )
        == 0
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["mode"] == "dry-run"
    assert report["target"] == "prod"
    assert report["plan"]["schema"] == "costflow.business_api_deploy_plan.v2"
    assert report["plan"]["remote_inspection_performed"] is False
    assert report["plan"]["remote_mutation_performed"] is False


def test_min_client_floor_dry_run_is_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("", encoding="utf-8")
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    output = tmp_path / "floor-plan.json"
    binding = {"commit": "a" * 40}

    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: (
            {"binding": binding},
            {
                "feed_readback": {
                    "release_version": "2.2.2",
                    "sha256": "b" * 64,
                    "cache_bypassed": True,
                    "download_ready": True,
                }
            },
        ),
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("MIN_CLIENT_VERSION dry-run must not inspect production")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)

    assert (
        deploy.main(
            [
                "--path",
                str(env_path),
                "--promote-min-client-floor",
                "--prepared-manifest",
                str(prepared_path),
                "--feed-promotion-readback",
                str(feed_path),
                "--json-out",
                str(output),
            ]
        )
        == 0
    )

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "costflow.min_client_floor_plan.v1"
    assert report["production_untouched"] is True
    assert report["requested"] == {
        "before": "2.2.1",
        "after": "2.2.2",
        "restart_service": "business_api",
    }


def test_min_client_floor_apply_requires_storage_gate_before_remote_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("", encoding="utf-8")
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    output = tmp_path / "promotion.json"
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: ({"binding": {}}, {"feed_readback": {}}),
    )
    monkeypatch.setattr(
        deploy,
        "_load_production_storage_gate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("storage gate red")),
    )
    remote_events: list[str] = []
    monkeypatch.setattr(
        deploy,
        "_ssh_base",
        lambda *_args, **_kwargs: remote_events.append("ssh"),
    )

    with pytest.raises(ValueError, match="storage gate red"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--promote-min-client-floor",
                "--apply",
                "--i-understand-min-client-floor",
                "--prepared-manifest",
                str(prepared_path),
                "--feed-promotion-readback",
                str(feed_path),
                "--json-out",
                str(output),
                "--production-storage-evidence",
                str(tmp_path / "storage-gate.json"),
                "--restore-trust-policy",
                str(tmp_path / "restore-trust.json"),
                "--expected-cloud-authority-evidence-sha256",
                "0" * 64,
                "--expected-gpg-recipient-fingerprint",
                "F" * 40,
                "--expected-cloud-authority-signer-fingerprint",
                "E" * 40,
                "--expected-alert-receipt-signer-fingerprint",
                "D" * 40,
                "--expected-production-storage-evidence-sha256",
                "1" * 64,
                "--expected-current-image-id",
                MIN_FLOOR_IMAGE_ID,
                "--expected-rollback-image-id",
                MIN_FLOOR_ROLLBACK_IMAGE_ID,
                "--expected-business-image-id",
                MIN_FLOOR_IMAGE_ID,
            ]
        )

    assert remote_events == []


def test_min_client_floor_apply_changes_only_after_feed_and_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text('{"feed":"ready"}', encoding="utf-8")
    binding = {"release_version": "2.2.2", "commit": "a" * 40}
    feed = {
        "feed_readback": {
            "release_version": "2.2.2",
            "sha256": "b" * 64,
            "cache_bypassed": True,
            "download_ready": True,
            "verified_at": "2026-07-19T01:00:00+00:00",
        }
    }
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: ({"binding": binding}, feed),
    )
    remote_state = {
        "env": "ANON_KEY=secret\nMIN_CLIENT_VERSION=2.2.1\n",
    }
    events: list[str] = []

    def read_remote(_values, _path):
        events.append("read-env")
        return remote_state["env"]

    def copy_remote(_values, _source, _destination):
        events.append("backup-env")

    def upload_remote(_values, text, _path):
        events.append("upload-env")
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        if "trusted-proxy-ready" in command:
            events.append("proxy-preflight")
            stdout = "trusted-proxy-ready\n"
        elif "force-recreate" in command:
            assert "--pull never" in command
            events.append("restart")
            stdout = ""
        elif "inspect --format '{{.Image}}'" in command:
            events.append("image-readback")
            stdout = MIN_FLOOR_IMAGE_ID + "\n"
        elif "printenv MIN_CLIENT_VERSION" in command:
            events.append("container-readback")
            stdout = "2.2.2\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            events.append("proxy-readback")
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    report = deploy.promote_min_client_floor(
        {
            "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
            "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
        },
        prepared_manifest_path=prepared_path,
        feed_promotion_readback_path=feed_path,
        operator_identity="release-operator",
        business_api_base_url="https://api.costflowx.com/business-api",
        production_storage_gate=_min_floor_storage_gate(),
        expected_business_image_id=MIN_FLOOR_IMAGE_ID,
        read_remote=read_remote,
        copy_remote=copy_remote,
        upload_remote=upload_remote,
        run_ssh=run_ssh,
        public_readback=lambda _url: "2.2.2",
    )

    assert events[:4] == ["read-env", "proxy-preflight", "backup-env", "upload-env"]
    assert report["schema"] == "costflow.min_client_floor_promotion.v1"
    assert report["ready"] is True
    assert report["binding"] == binding
    assert report["business_image_id"] == MIN_FLOOR_IMAGE_ID
    assert report["min_client_floor"] == {
        "before": "2.2.1",
        "requested": "2.2.2",
        "remote_env_readback": "2.2.2",
        "business_api_readback": "2.2.2",
        "trusted_proxy_verified": True,
        "changed_after_feed_readback": True,
        "service_restart_readback": True,
    }
    assert "secret" not in json.dumps(report)


def test_min_client_floor_failure_restores_prior_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: (
            {"binding": {"release_version": "2.2.2"}},
            {
                "feed_readback": {
                    "release_version": "2.2.2",
                    "verified_at": "2026-07-19T01:00:00+00:00",
                }
            },
        ),
    )
    original = "MIN_CLIENT_VERSION=2.2.1\nPRIVATE_VALUE=must-not-leak\n"
    remote_state = {"env": original}
    uploads: list[str] = []
    restarts = 0

    def upload_remote(_values, text, _path):
        uploads.append(text)
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        nonlocal restarts
        if "trusted-proxy-ready" in command:
            return subprocess.CompletedProcess([], 0, stdout="trusted-proxy-ready\n", stderr="")
        if "force-recreate" in command:
            assert "--pull never" in command
            restarts += 1
        if "inspect --format '{{.Image}}'" in command:
            stdout = MIN_FLOOR_IMAGE_ID + "\n"
        elif "printenv MIN_CLIENT_VERSION" in command:
            stdout = "2.2.2\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    with pytest.raises(RuntimeError, match="readback mismatch"):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
            },
            prepared_manifest_path=prepared_path,
            feed_promotion_readback_path=feed_path,
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_storage_gate=_min_floor_storage_gate(),
            expected_business_image_id=MIN_FLOOR_IMAGE_ID,
            read_remote=lambda _values, _path: remote_state["env"],
            copy_remote=lambda _values, _source, _destination: None,
            upload_remote=upload_remote,
            run_ssh=run_ssh,
            public_readback=lambda _url: "2.2.1",
        )

    assert uploads[-1] == original
    assert remote_state["env"] == original
    assert restarts == 2


def test_apply_rejects_non_production_target_before_remote_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_STAGING_DB_DSN=postgresql://staging\n", encoding="utf-8")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("non-production apply must fail before remote inspection")

    monkeypatch.setattr(deploy, "build_plan", forbidden)

    with pytest.raises(SystemExit, match="only supports --target prod"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "staging",
                "--apply",
            ]
        )


def test_release_source_binding_requires_clean_exact_checkout_and_archive(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "source.zip"
    archive.write_bytes(b"release source")
    commit = "a" * 40
    tree = "b" * 40
    business_scenario, expected_binding = _write_business_scenario(
        tmp_path,
        archive=archive,
        commit=commit,
        tree=tree,
    )

    def clean_git_output(args: list[str]) -> str:
        return {
            ("rev-parse", "HEAD"): commit,
            ("rev-parse", "HEAD^{tree}"): tree,
            ("status", "--porcelain"): "",
        }[tuple(args)]

    binding = deploy._validate_release_source_binding(
        expected_commit=commit,
        expected_tree=tree,
        source_archive=archive,
        expected_source_archive_sha256=_sha256(archive),
        business_scenario=business_scenario,
        git_output=clean_git_output,
    )

    assert binding == expected_binding

    def dirty_git_output(args: list[str]) -> str:
        if args == ["status", "--porcelain"]:
            return " M tracked.py"
        return clean_git_output(args)

    with pytest.raises(ValueError, match="clean exact-H checkout"):
        deploy._validate_release_source_binding(
            expected_commit=commit,
            expected_tree=tree,
            source_archive=archive,
            expected_source_archive_sha256=_sha256(archive),
            business_scenario=business_scenario,
            git_output=dirty_git_output,
        )


def test_deploy_prebuilt_image_restart_and_readback_are_all_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approved_image_id = "sha256:" + "6" * 64
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(tmp_path / "source.zip"),
        "source_archive_sha256": "c" * 64,
        "source_archive_bytes": 123,
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
    }
    commands: list[str] = []

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        commands.append(command)
        if "config --services" in command:
            stdout = "business_api\nprojection_job_executor\ndiagnostics_retention\nkong\n"
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "config --format json" in command:
            reference = "registry.example/costflow@" + approved_image_id
            stdout = json.dumps(
                {
                    "services": {
                        service: {"image": reference}
                        for service in deploy._MANAGED_PRODUCTION_SERVICES
                    }
                    | {"kong": {"image": "kong:approved"}}
                }
            )
        elif "image inspect --format" in command:
            stdout = approved_image_id + "\n"
        elif "select migration_version" in command:
            stdout = _migration_ledger_stdout()
        elif "information_schema.columns" in command:
            stdout = _migration_schema_stdout()
        elif "business_api.vendor_match_key_upgrade" in command:
            stdout = _vendor_upgrade_stdout(legacy_null_count=2)
        elif "docker inspect" in command:
            stdout = "\n".join(
                [
                    json.dumps(
                        {
                            "Id": "container-business",
                            "Image": approved_image_id,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "business_api",
                                },
                                "Env": ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3"],
                            },
                            "State": {"Running": True},
                        }
                    ),
                    json.dumps(
                        {
                            "Id": "container-projection",
                            "Image": approved_image_id,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "projection_job_executor",
                                }
                            },
                            "State": {"Running": True},
                        }
                    ),
                    json.dumps(
                        {
                            "Id": "container-retention",
                            "Image": approved_image_id,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "diagnostics_retention",
                                }
                            },
                            "State": {"Running": True},
                        }
                    ),
                ]
            )
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)

    steps, readback = deploy._deploy_build_restart_readback(
        {},
        plan,
        release_source_binding=binding,
        expected_business_image_id=approved_image_id,
    )

    assert [step.name for step in steps] == [
        "verify:compose",
        "verify:trusted-proxy-topology",
        "verify:managed-image-bindings",
        "deploy:verify-images",
        "migration:apply-042-044",
        "migration:readback",
        "deploy:quiesce-business-api",
        "upgrade:vendor-match-keys",
        "deploy:restart",
        "readback:trusted-proxy-topology",
        "readback:vendor-match-keys",
        "evidence:local-release-source",
        "readback:containers",
    ]
    assert not any(" build " in item or "--build" in item for item in commands)
    assert any(" config --images" in item and "image inspect" in item for item in commands)
    assert any(
        " up -d --no-deps --no-build --pull never business_api projection_job_executor diagnostics_retention"
        in item
        for item in commands
    )
    assert any(
        " run --rm --no-deps --no-build --pull never business_api" in item for item in commands
    )
    assert any(" restart kong" in item for item in commands)
    assert readback["release_source"] == binding
    assert readback["migration"]["verified"] is True
    assert readback["migration"]["ordered_versions"] == ["042", "043", "044"]
    assert readback["migration"]["schema_identity_count"] == 29
    assert readback["vendor_match_key_upgrade"]["before_restart"]["updated_count"] == 2
    assert set(readback["services"]) == {
        "business_api",
        "projection_job_executor",
        "diagnostics_retention",
    }
    assert all(item["running"] is True for item in readback["services"].values())
    assert readback["trusted_proxy_verified"] is True
    assert readback["services"]["business_api"]["trusted_proxy_verified"] is True
    assert readback["services"]["projection_job_executor"]["trusted_proxy_verified"] is False
    assert readback["services"]["diagnostics_retention"]["trusted_proxy_verified"] is False


def test_deploy_rejects_wrong_managed_image_before_upgrade_or_migration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approved_image_id = "sha256:" + "6" * 64
    wrong_image_id = "sha256:" + "8" * 64
    wrong_reference = "registry.example/costflow@" + wrong_image_id
    mutation_started = False

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        nonlocal mutation_started
        if "config --services" in command:
            stdout = "business_api\nprojection_job_executor\ndiagnostics_retention\nkong\n"
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "config --format json" in command:
            stdout = json.dumps(
                {
                    "services": {
                        service: {"image": wrong_reference}
                        for service in deploy._MANAGED_PRODUCTION_SERVICES
                    }
                    | {"kong": {"image": "kong:approved"}}
                }
            )
        elif "image inspect" in command and wrong_reference in command:
            stdout = wrong_image_id + "\n"
        elif "migration" in command or "vendor_match_key_upgrade" in command or " up " in command:
            mutation_started = True
            stdout = ""
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)

    with pytest.raises(RuntimeError, match="approved current image"):
        deploy._deploy_build_restart_readback(
            {},
            {
                "server_dir": "/srv/supabase/docker",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
            },
            release_source_binding={"commit": "a" * 40, "tree": "b" * 40},
            expected_business_image_id=approved_image_id,
        )

    assert mutation_started is False


def test_production_deploy_contains_no_server_source_transfer_path() -> None:
    source = Path(deploy.__file__).read_text(encoding="utf-8")

    assert "_sync_business_api_dir" not in source
    assert "subprocess.Popen" not in source
    assert "subprocess.PIPE" not in source
    assert '"tar",' not in source
    assert "tar -C" not in source
    assert "tar -xzf" not in source
    assert "/business_api/.costflow-release-source.json" not in source


def test_production_apply_rejects_mutable_image_reference() -> None:
    values = {
        "PHASE9_PROD_DB_DSN": "postgresql://prod",
        "PHASE9_COSTFLOW_BUSINESS_IMAGE": "registry.example/costflow:latest",
    }

    with pytest.raises(RuntimeError, match="immutable sha256 image reference"):
        deploy._ensure_apply_inputs(values, target="prod")

    values["PHASE9_COSTFLOW_BUSINESS_IMAGE"] = "registry.example/costflow@sha256:" + "5" * 64
    deploy._ensure_apply_inputs(values, target="prod")


def test_deployed_service_readback_rejects_unapproved_image() -> None:
    approved = "sha256:" + "6" * 64
    wrong = "sha256:" + "8" * 64
    rows = []
    for service in deploy._MANAGED_PRODUCTION_SERVICES:
        rows.append(
            json.dumps(
                {
                    "Id": f"container-{service}",
                    "Image": wrong if service == "projection_job_executor" else approved,
                    "Config": {
                        "Labels": {"com.docker.compose.service": service},
                        "Env": (
                            ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3"]
                            if service == "business_api"
                            else []
                        ),
                    },
                    "State": {"Running": True},
                }
            )
        )

    with pytest.raises(RuntimeError, match="does not match approved current image"):
        deploy._parse_deployed_services(
            "\n".join(rows),
            expected_image_id=approved,
        )


def _compose_container_row(
    service: str,
    image_id: str,
    *,
    project: str = "costflow-prod",
    running: bool = True,
) -> str:
    return json.dumps(
        {
            "Id": f"container-{service}",
            "Image": image_id,
            "Config": {
                "Labels": {
                    "com.docker.compose.project": project,
                    "com.docker.compose.service": service,
                }
            },
            "State": {"Running": running},
        }
    )


def _prior_runtime_fixture(*, image_id: str) -> dict[str, object]:
    return {
        "project": "costflow-prod",
        "configured_services": ["business_api", "kong"],
        "containers": [
            {
                "service": "business_api",
                "image_id": image_id,
                "running": True,
                "container_id_sha256": "a" * 64,
            },
            {
                "service": "kong",
                "image_id": image_id,
                "running": True,
                "container_id_sha256": "b" * 64,
            },
        ],
    }


def test_prior_runtime_rejects_image_outside_approved_current_and_rollback() -> None:
    approved = "sha256:" + "6" * 64
    unknown = "sha256:" + "8" * 64

    with pytest.raises(RuntimeError, match="approved rollback/current set"):
        deploy._parse_prior_compose_runtime(
            compose_config_stdout=json.dumps({"services": {"business_api": {}, "kong": {}}}),
            container_inspect_stdout="\n".join(
                [
                    _compose_container_row("business_api", unknown),
                    _compose_container_row("kong", approved),
                ]
            ),
            approved_current_image_ids={approved},
            approved_rollback_image_ids={"sha256:" + "7" * 64},
        )


def test_rollback_overlay_pins_prior_managed_images_without_build_context() -> None:
    business_image = "sha256:" + "7" * 64
    worker_image = "sha256:" + "6" * 64
    prior_runtime = _prior_runtime_fixture(image_id=business_image)
    prior_runtime["configured_services"].append("projection_job_executor")
    prior_runtime["containers"].append(
        {
            "service": "projection_job_executor",
            "image_id": worker_image,
            "running": True,
            "container_id_sha256": "c" * 64,
        }
    )

    overlay = deploy._rollback_image_overlay(prior_runtime)

    assert overlay == (
        "services:\n"
        "  business_api:\n"
        f'    image: "{business_image}"\n'
        "    environment:\n"
        '      BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.3"\n'
        "  projection_job_executor:\n"
        f'    image: "{worker_image}"\n'
    )
    assert "build:" not in overlay
    assert "context:" not in overlay


@pytest.mark.parametrize(
    "actual_services",
    [
        ["business_api"],
        ["business_api", "diagnostics_retention", "kong"],
    ],
    ids=["missing-service", "new-service"],
)
def test_rollback_readback_rejects_missing_or_new_compose_service(
    actual_services: list[str],
) -> None:
    image_id = "sha256:" + "7" * 64
    expected = _prior_runtime_fixture(image_id=image_id)

    with pytest.raises(RuntimeError, match="service set"):
        deploy._validate_rollback_runtime_readback(
            compose_config_stdout=json.dumps(
                {"services": {service: {} for service in actual_services}}
            ),
            container_inspect_stdout="\n".join(
                [
                    _compose_container_row("business_api", image_id),
                    _compose_container_row("kong", image_id),
                ]
            ),
            expected_runtime=expected,
        )


def test_rollback_readback_rejects_post_restore_image_mismatch() -> None:
    expected_image = "sha256:" + "7" * 64
    wrong_image = "sha256:" + "6" * 64
    expected = _prior_runtime_fixture(image_id=expected_image)

    with pytest.raises(RuntimeError, match="service/image/running"):
        deploy._validate_rollback_runtime_readback(
            compose_config_stdout=json.dumps({"services": {"business_api": {}, "kong": {}}}),
            container_inspect_stdout="\n".join(
                [
                    _compose_container_row("business_api", wrong_image),
                    _compose_container_row("kong", expected_image),
                ]
            ),
            expected_runtime=expected,
        )


@pytest.mark.parametrize(
    "actual_rows",
    [
        ["business_api"],
        ["business_api", "diagnostics_retention", "kong"],
    ],
    ids=["missing-container", "new-container"],
)
def test_rollback_readback_rejects_missing_or_new_container(actual_rows: list[str]) -> None:
    image_id = "sha256:" + "7" * 64
    expected = _prior_runtime_fixture(image_id=image_id)

    with pytest.raises(RuntimeError, match="service/image/running"):
        deploy._validate_rollback_runtime_readback(
            compose_config_stdout=json.dumps({"services": {"business_api": {}, "kong": {}}}),
            container_inspect_stdout="\n".join(
                _compose_container_row(service, image_id) for service in actual_rows
            ),
            expected_runtime=expected,
        )


def test_migration_readback_rejects_missing_044_ledger() -> None:
    contracts = deploy._migration_contracts()

    with pytest.raises(RuntimeError, match="ordered migration ledger"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(contracts[:2]),
            schema_stdout=_migration_schema_stdout(),
            contracts=contracts,
        )


def test_migration_readback_rejects_wrong_043_generated_expression() -> None:
    altered = dict(deploy._MIGRATION_043_GENERATED_EXPRESSIONS)
    altered["contract_match_code"] = "lower(recognized_cost_code)"
    schema_stdout = _migration_schema_stdout().replace(
        json.dumps(deploy._MIGRATION_043_GENERATED_EXPRESSIONS, sort_keys=True),
        json.dumps(altered, sort_keys=True),
    )

    with pytest.raises(RuntimeError, match="generated expression identity"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(),
            schema_stdout=schema_stdout,
            contracts=deploy._migration_contracts(),
        )


def test_deploy_rejects_incomplete_vendor_resolution_coverage_before_readiness() -> None:
    payload = json.loads(_vendor_upgrade_stdout())
    payload["resolution_coverage"].update(
        {
            "current_resolution_count": 2,
            "missing_resolution_count": 1,
            "verified": False,
        }
    )

    with pytest.raises(RuntimeError, match="not verified"):
        deploy._parse_vendor_match_key_upgrade(json.dumps(payload))


def test_deploy_failure_reports_stage_and_hashes_without_remote_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_ssh(_values, command: str, *, timeout: int = 60):
        if "config --services" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout="business_api\nprojection_job_executor\ndiagnostics_retention\n",
                stderr="",
            )
        if "trusted-proxy-ready" in command:
            return subprocess.CompletedProcess(
                ["ssh"], 0, stdout="trusted-proxy-ready\n", stderr=""
            )
        if "config --format json" in command:
            reference = "registry.example/costflow@sha256:" + "6" * 64
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=json.dumps(
                    {
                        "services": {
                            service: {"image": reference}
                            for service in deploy._MANAGED_PRODUCTION_SERVICES
                        }
                    }
                ),
                stderr="",
            )
        if "select migration_version" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=_migration_ledger_stdout(),
                stderr="",
            )
        if "information_schema.columns" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=_migration_schema_stdout(),
                stderr="",
            )
        if "base64 -d" in command:
            return subprocess.CompletedProcess(["ssh"], 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            ["ssh"],
            23,
            stdout="remote output with sensitive detail",
            stderr="remote stderr with sensitive detail",
        )

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)

    with pytest.raises(RuntimeError) as captured:
        deploy._deploy_build_restart_readback(
            {},
            {
                "server_dir": "/srv/supabase/docker",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
            },
            release_source_binding={
                "commit": "a" * 40,
                "tree": "b" * 40,
                "source_archive_sha256": "c" * 64,
            },
            expected_business_image_id="sha256:" + "6" * 64,
        )

    message = str(captured.value)
    assert "verify:managed-image-id-1" in message
    assert "rc=23" in message
    assert "stdout_sha256=" in message
    assert "stderr_sha256=" in message
    assert "sensitive detail" not in message


def test_apply_requires_complete_rollback_binding_before_remote_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_PROD_DB_DSN=postgresql://prod\n", encoding="utf-8")
    inspected = False

    def forbidden_build_plan(*_args, **_kwargs):
        nonlocal inspected
        inspected = True
        raise AssertionError("remote inspection must not start")

    monkeypatch.setattr(deploy, "build_plan", forbidden_build_plan)

    with pytest.raises(SystemExit, match="cutover-run-id"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "prod",
                "--apply",
                "--json-out",
                str(tmp_path / "deploy.json"),
            ]
        )

    assert inspected is False


def test_apply_rejects_report_path_that_aliases_rollback_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_PROD_DB_DSN=postgresql://prod\n", encoding="utf-8")
    reopen = _write_public_reopen_evidence(tmp_path)
    shared_out = tmp_path / "shared.json"
    inspected = False

    def forbidden_build_plan(*_args, **_kwargs):
        nonlocal inspected
        inspected = True
        raise AssertionError("remote inspection must not start")

    monkeypatch.setattr(deploy, "build_plan", forbidden_build_plan)

    with pytest.raises(ValueError, match="must be different"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "prod",
                "--apply",
                "--cutover-run-id",
                "cutover-2.2.2-001",
                "--operator-identity",
                "release-operator",
                "--public-8443-reopen-evidence",
                str(reopen),
                "--rollback-evidence-out",
                str(shared_out),
                "--json-out",
                str(shared_out),
            ]
        )

    assert inspected is False


def test_apply_keeps_release_source_local_and_rolls_back_with_preloaded_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    events: list[str] = []
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        events.append(f"ssh:{command}")
        if "env.before" in command and "sha256sum" in command:
            stdout = "101 " + "4" * 64 + "\n"
        elif "compose.before" in command and "sha256sum" in command:
            stdout = "202 " + "5" * 64 + "\n"
        elif "kong.before" in command and "sha256sum" in command:
            stdout = "303 " + "6" * 64 + "\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)
    monkeypatch.setattr(
        deploy,
        "_upload_text",
        lambda _values, _text, path: events.append(f"upload:{path}"),
    )
    monkeypatch.setattr(
        deploy,
        "_deploy_build_restart_readback",
        lambda _values, _plan, *, release_source_binding, expected_business_image_id: (
            [deploy._step("deploy:mock", "pass", "mocked")],
            {
                "release_source": release_source_binding,
                "release_source_scope": "local_only",
                "expected_business_image_id": expected_business_image_id,
                "services": {
                    "business_api": {"running": True},
                    "projection_job_executor": {"running": True},
                    "diagnostics_retention": {"running": True},
                },
            },
        ),
    )

    def verify_prebuilt(_values, *, image_reference, expected_image_id):
        events.append("verify:prebuilt-business-image")
        return {
            "reference": image_reference,
            "reference_sha256": hashlib.sha256(image_reference.encode()).hexdigest(),
            "image_id": expected_image_id,
        }

    monkeypatch.setattr(deploy, "_verify_prebuilt_business_image", verify_prebuilt)
    prior_runtime = _prior_runtime_fixture(image_id="sha256:" + "7" * 64)
    monkeypatch.setattr(
        deploy,
        "_capture_prior_compose_runtime",
        lambda *_args, **_kwargs: prior_runtime,
    )
    values = {
        "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
        "PHASE9_SSH_HOST": "server.example",
        "PHASE9_SSH_USER": "operator",
        "PHASE9_SSH_KEY_PATH": str(tmp_path / "id_ed25519"),
        "PHASE9_COSTFLOW_BUSINESS_IMAGE": "registry.example/costflow@sha256:" + "5" * 64,
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "env_path": "/srv/supabase/docker/.env",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
        "kong_path": "/srv/supabase/docker/volumes/api/kong.yml",
        "env_changed": True,
        "compose_changed": True,
        "kong_changed": True,
        "env_new": "MIN_CLIENT_VERSION=2.2.2\n",
        "compose_new": "services: {}\n",
        "kong_new": "_format_version: '2.1'\n",
    }

    release_binding: dict[str, str] = {
        "release_version": "2.2.5",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    storage_gate, restore_trust_policy = _write_production_storage_evidence(
        tmp_path,
        captured_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
    )
    steps, rollback, deployment_readback = deploy.apply_plan(
        values,
        plan,
        cutover_run_id="cutover-2.2.2-001",
        operator_identity="release-operator",
        public_8443_reopen_evidence=reopen,
        production_backup_evidence=production_backup,
        production_storage_evidence=storage_gate,
        restore_trust_policy=restore_trust_policy,
        expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
        expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
        expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
        expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
        expected_production_storage_evidence_sha256=_sha256(storage_gate),
        expected_current_image_ids={"sha256:" + "6" * 64},
        expected_rollback_image_ids={"sha256:" + "7" * 64},
        expected_business_image_id="sha256:" + "6" * 64,
        rollback_evidence_out=rollback_out,
        release_source_binding=release_binding,
        generated_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
    )

    assert steps
    assert rollback_out.is_file()
    assert rollback["schema"] == "costflow.business_api_deploy_rollback.v1"
    assert rollback["ready"] is True
    assert rollback["release_version"] == "2.2.5"
    assert rollback["cutover_run_id"] == "cutover-2.2.2-001"
    assert rollback["prior_business_api"] == {
        "kind": "approved_preloaded_images",
        "image_ids": ["sha256:" + "7" * 64],
        "source_directory_required": False,
    }
    assert rollback["release_source_evidence"] == {
        "scope": "local_only",
        "binding": release_binding,
    }
    assert rollback["prior_compose_runtime"] == prior_runtime
    assert rollback["prior_remote_configuration"] == {
        "env": {
            "path": "/srv/supabase/docker/.costflow-rollback/"
            "business-api-20260714T020000Z/env.before",
            "size": 101,
            "sha256": "4" * 64,
        },
        "compose": {
            "path": "/srv/supabase/docker/.costflow-rollback/"
            "business-api-20260714T020000Z/compose.before",
            "size": 202,
            "sha256": "5" * 64,
        },
        "kong": {
            "path": "/srv/supabase/docker/.costflow-rollback/"
            "business-api-20260714T020000Z/kong.before",
            "size": 303,
            "sha256": "6" * 64,
        },
    }
    assert rollback["public_8443_reopen_evidence"]["sha256"] == _sha256(reopen)
    assert "phase9_full_cloud_cutover_rollback.py" in " ".join(
        rollback["commands"]["database_cutover_rollback"]
    )
    restore_command = rollback["commands"]["restore_remote_shell"]
    assert "tar " not in restore_command
    assert "/business_api" not in restore_command
    assert "business_api.before" not in restore_command
    for expected_size, expected_sha in ((101, "4" * 64), (202, "5" * 64), (303, "6" * 64)):
        assert restore_command.count(str(expected_size)) >= 2
        assert restore_command.count(expected_sha) >= 2
    assert "docker compose" in rollback["commands"]["restart_remote_shell"]
    assert rollback["trusted_proxy_security_overlay"]["expected_kong_ip"] == "172.18.0.3"
    assert len(rollback["trusted_proxy_security_overlay"]["sha256"]) == 64
    assert "trusted-proxy-security.override.yml" in rollback["commands"]["restore_remote_shell"]
    assert rollback["commands"]["restart_remote_shell"].count(" -f ") >= 2
    assert "trusted-proxy-ready" in rollback["commands"]["restart_remote_shell"]
    assert "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in rollback["commands"]["restart_remote_shell"]
    restart_command = rollback["commands"]["restart_remote_shell"]
    first_preflight = restart_command.index("test -f /etc/nginx/sites-enabled")
    service_start = restart_command.index(" up -d --no-deps --no-build --pull never business_api")
    kong_restart = restart_command.index(" restart kong")
    second_postcheck = restart_command.index(
        "test -f /etc/nginx/sites-enabled",
        first_preflight + 1,
    )
    live_env_readback = restart_command.index("printenv BUSINESS_API_TRUSTED_PROXY_IPS")
    assert restart_command.startswith("set -eu && ")
    assert first_preflight < service_start < kong_restart < second_postcheck
    assert second_postcheck < live_env_readback
    assert "--build" not in restart_command
    assert "rollback-runtime-ready" in restart_command
    assert " up -d --no-deps --no-build --pull never business_api" in restart_command
    assert "image inspect sha256:" in restart_command
    assert "up -d --no-build business_api projection_job_executor" not in restart_command
    assert "phase9_business_api_smoke.py" in " ".join(rollback["commands"]["smoke_local"])
    assert deployment_readback["release_source"] == release_binding
    assert deployment_readback["release_source_scope"] == "local_only"
    assert not any("tar " in event or "tar -" in event for event in events)
    assert not any("/business_api/" in event for event in events)
    assert not any("source.zip" in event for event in events)
    assert sum(event.startswith("upload:") for event in events) == 3
    assert events.index("verify:prebuilt-business-image") < next(
        index for index, item in enumerate(events) if item.startswith("ssh:") and "cp " in item
    )


def test_production_backup_binding_uses_explicit_future_release_version(tmp_path: Path) -> None:
    archive = tmp_path / "source.zip"
    archive.write_bytes(b"source")
    binding = {
        "release_version": "2.2.5",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": _sha256(archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    evidence = _write_production_backup_evidence(tmp_path, binding=binding)

    result = deploy._load_production_prewrite_backup(
        evidence,
        expected_binding=binding,
    )

    assert result["binding"]["release_version"] == "2.2.5"


def test_apply_rejects_existing_rollback_evidence_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    rollback_out.write_text("immutable", encoding="utf-8")
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    storage_gate, restore_trust_policy = _write_production_storage_evidence(
        tmp_path,
        captured_at=datetime.now(UTC),
    )
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="refusing to overwrite immutable rollback evidence"):
        deploy.apply_plan(
            {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker"},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "kong_path": "/srv/supabase/docker/kong.yml",
                "env_changed": False,
                "compose_changed": False,
                "kong_changed": False,
                "env_new": "",
                "compose_new": "",
                "kong_new": "",
            },
            cutover_run_id="cutover-2.2.2-001",
            operator_identity="release-operator",
            public_8443_reopen_evidence=reopen,
            production_backup_evidence=production_backup,
            production_storage_evidence=storage_gate,
            restore_trust_policy=restore_trust_policy,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            expected_production_storage_evidence_sha256=_sha256(storage_gate),
            expected_current_image_ids={"sha256:" + "6" * 64},
            expected_rollback_image_ids={"sha256:" + "7" * 64},
            expected_business_image_id="sha256:" + "6" * 64,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
        )

    assert mutated is False


def test_apply_rejects_incomplete_production_backup_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    storage_gate, restore_trust_policy = _write_production_storage_evidence(
        tmp_path,
        captured_at=datetime.now(UTC),
    )
    payload = json.loads(production_backup.read_text(encoding="utf-8"))
    payload["backups"].pop("database")
    production_backup.write_text(json.dumps(payload), encoding="utf-8")
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="must exactly cover"):
        deploy.apply_plan(
            {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker"},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "kong_path": "/srv/supabase/docker/kong.yml",
                "env_changed": False,
                "compose_changed": False,
                "kong_changed": False,
                "env_new": "",
                "compose_new": "",
                "kong_new": "",
            },
            cutover_run_id="cutover-2.2.2-001",
            operator_identity="release-operator",
            public_8443_reopen_evidence=reopen,
            production_backup_evidence=production_backup,
            production_storage_evidence=storage_gate,
            restore_trust_policy=restore_trust_policy,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            expected_production_storage_evidence_sha256=_sha256(storage_gate),
            expected_current_image_ids={"sha256:" + "6" * 64},
            expected_rollback_image_ids={"sha256:" + "7" * 64},
            expected_business_image_id="sha256:" + "6" * 64,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
        )

    assert mutated is False


def test_apply_rejects_storage_gate_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(tmp_path, binding=release_binding)
    storage_gate, restore_trust_policy = _write_production_storage_evidence(
        tmp_path,
        captured_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
        root_free_bytes=15 * 1024**3 - 1,
    )
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="root free space"):
        deploy.apply_plan(
            {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker"},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "kong_path": "/srv/supabase/docker/kong.yml",
                "env_changed": False,
                "compose_changed": False,
                "kong_changed": False,
                "env_new": "",
                "compose_new": "",
                "kong_new": "",
            },
            cutover_run_id="cutover-2.2.2-001",
            operator_identity="release-operator",
            public_8443_reopen_evidence=reopen,
            production_backup_evidence=production_backup,
            production_storage_evidence=storage_gate,
            restore_trust_policy=restore_trust_policy,
            expected_cloud_authority_evidence_sha256=CLOUD_AUTHORITY_SHA256,
            expected_gpg_recipient_fingerprint=GPG_RECIPIENT,
            expected_cloud_authority_signer_fingerprint=CLOUD_AUTHORITY_SIGNER,
            expected_alert_receipt_signer_fingerprint=ALERT_RECEIPT_SIGNER,
            expected_production_storage_evidence_sha256=_sha256(storage_gate),
            expected_current_image_ids={"sha256:" + "6" * 64},
            expected_rollback_image_ids={"sha256:" + "7" * 64},
            expected_business_image_id="sha256:" + "6" * 64,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
            generated_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
        )

    assert mutated is False


def test_cloud_cutover_runbook_documents_hash_bound_application_rollback() -> None:
    runbook = (ROOT / "docs" / "CLOUD_CUTOVER_RUNBOOK.md").read_text(encoding="utf-8")

    assert "costflow.business_api_deploy_rollback.v1" in runbook
    assert "cutover_run_id" in runbook
    assert "prior business_api source archive SHA-256" in runbook
    assert "validated public-8443 reopen evidence" in runbook
    assert "database rollback" in runbook
    assert "restore/restart/smoke" in runbook
