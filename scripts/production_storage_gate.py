"""Validate the fail-closed production storage and recovery deployment gate.

The validator is deliberately version-neutral. It consumes a recent, sanitized
readback document and exact expected Docker image IDs; it never connects to the
server and never mutates local or remote state.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PRODUCTION_STORAGE_GATE_SCHEMA = "costflow.production_storage_gate.v4"
EXTERNAL_ALERT_READBACK_SCHEMA = "costflow.external_alert_readback.v1"
CLOUD_AUTHORITY_READBACK_SCHEMA = "costflow.cloud_backup_authority.v1"
ISOLATED_RESTORE_EVIDENCE_SCHEMA = "costflow.isolated_restore_evidence.v2"
RESTORE_TRUST_POLICY_SCHEMA = "costflow.restore_trust_policy.v1"
MIN_ROOT_FREE_BYTES = 15 * 1024**3
MIN_PROJECTED_POST_DEPLOY_FREE_BYTES = 12 * 1024**3
MAX_ROOT_USAGE_PERCENT = 65
MAX_BACKUP_DIR_BYTES = 3 * 1024**3
MAX_GATE_AGE = timedelta(minutes=10)
MAX_COS_HOURLY_AGE = timedelta(hours=2)
MAX_ONEDRIVE_DAILY_AGE = timedelta(hours=26)
MAX_COS_MONTHLY_RESTORE_AGE = timedelta(days=31)
MAX_ONEDRIVE_QUARTERLY_RESTORE_AGE = timedelta(days=92)
MAX_CLOUD_AUTHORITY_VALIDITY = timedelta(days=31)
MAX_ALERT_DELIVERY_TEST_AGE = timedelta(days=31)
MAX_RESTORE_COMMAND_ATTESTATION_LAG = timedelta(hours=12)
REQUIRED_RUNTIME_SERVICES = (
    "business_api",
    "projection_job_executor",
    "diagnostics_retention",
    "admin_service",
    "ai-gateway",
)
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_GPG_FINGERPRINT = re.compile(r"[0-9A-Fa-f]{40}(?:[0-9A-Fa-f]{24})?\Z")
_REMOTE_TARGET = re.compile(r"[A-Za-z0-9._:/-]+\Z")
_COS_AUTHORITY = re.compile(r"tencent-cos:[A-Za-z0-9._:/-]{3,240}\Z")
_ONEDRIVE_AUTHORITY = re.compile(r"onedrive:[A-Za-z0-9._:/-]{3,240}\Z")
_REQUIRED_RESTORE_COMMANDS = {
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
}


def _utc_datetime(value: object, *, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _age(value: object, *, field: str, now: datetime, maximum: timedelta) -> datetime:
    captured_at = _utc_datetime(value, field=field)
    age = now - captured_at
    if age < -timedelta(minutes=1) or age > maximum:
        raise ValueError(f"{field} is stale or from the future")
    return captured_at


def _positive_int(value: object, *, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _nonnegative_int(value: object, *, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _image_ids(values: object, *, field: str) -> set[str]:
    if not isinstance(values, list):
        raise ValueError(f"{field} image IDs must be a list")
    normalized = {str(value or "").strip().lower() for value in values}
    if not normalized or any(not _IMAGE_ID.fullmatch(value) for value in normalized):
        raise ValueError(f"{field} image identity is incomplete")
    if len(normalized) != len(values):
        raise ValueError(f"{field} image identity contains duplicates")
    return normalized


def _expected_image_ids(values: Iterable[str], *, field: str) -> set[str]:
    normalized = {str(value or "").strip().lower() for value in values}
    if not normalized or any(not _IMAGE_ID.fullmatch(value) for value in normalized):
        raise ValueError(f"expected {field} image identity is incomplete")
    return normalized


def canonical_signed_restore_bytes(
    *,
    publisher_id: str,
    evidence_ref: str,
    evidence_sha256: str,
    attestation: Mapping[str, Any],
) -> bytes:
    signed = {
        "schema": ISOLATED_RESTORE_EVIDENCE_SCHEMA,
        "publisher_id": publisher_id,
        "evidence_ref": evidence_ref,
        "evidence_sha256": evidence_sha256,
        "attestation": attestation,
    }
    return json.dumps(
        signed,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def load_restore_trust_policy_bytes(raw: bytes, *, source_path: str) -> dict[str, Any]:
    """Parse exact trust-policy bytes without reopening their source."""

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("restore trust policy is unreadable") from exc
    if not isinstance(payload, Mapping) or payload.get("schema") != RESTORE_TRUST_POLICY_SCHEMA:
        raise ValueError("restore trust policy contract is invalid")
    publishers = payload.get("publishers")
    if not isinstance(publishers, list) or not publishers:
        raise ValueError("restore trust policy has no trusted publishers")
    normalized: dict[str, Any] = {}
    for publisher in publishers:
        if not isinstance(publisher, Mapping):
            raise ValueError("restore trust publisher is invalid")
        publisher_id = str(publisher.get("publisher_id") or "").strip()
        allowed_sources = publisher.get("allowed_sources")
        public_key_pem = str(publisher.get("public_key_pem") or "").strip()
        expected_key_sha256 = str(publisher.get("public_key_sha256") or "").strip().lower()
        if (
            not publisher_id
            or publisher_id in normalized
            or publisher.get("algorithm") != "ed25519"
            or not isinstance(allowed_sources, list)
            or not allowed_sources
            or set(allowed_sources) - {"cos", "onedrive"}
            or len(set(allowed_sources)) != len(allowed_sources)
            or not _SHA256.fullmatch(expected_key_sha256)
        ):
            raise ValueError("restore trust publisher contract is invalid")
        try:
            public_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise ValueError("restore trust publisher public key is invalid") from exc
        if not isinstance(public_key, Ed25519PublicKey):
            raise ValueError("restore trust publisher key must be Ed25519")
        der = public_key.public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        actual_key_sha256 = hashlib.sha256(der).hexdigest()
        if actual_key_sha256 != expected_key_sha256:
            raise ValueError("restore trust publisher public key hash does not match")
        normalized[publisher_id] = {
            "algorithm": "ed25519",
            "allowed_sources": frozenset(allowed_sources),
            "public_key": public_key,
            "public_key_sha256": actual_key_sha256,
        }
    return {
        "path": source_path,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "publishers": normalized,
    }


def load_restore_trust_policy(path: Path) -> dict[str, Any]:
    """Load operator-selected Ed25519 public keys and bind their exact policy bytes."""

    resolved = path.expanduser().resolve()
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise ValueError("restore trust policy is unreadable") from exc
    return load_restore_trust_policy_bytes(raw, source_path=str(resolved))


def _backup(
    value: object,
    *,
    field: str,
    now: datetime,
    maximum_age: timedelta,
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} backup evidence is missing")
    captured_at = _age(
        value.get("captured_at"),
        field=field,
        now=now,
        maximum=maximum_age,
    )
    object_ref = str(value.get("object") or "").strip()
    if not object_ref or ":" not in object_ref:
        raise ValueError(f"{field} object reference is incomplete")
    if "costflow/velopack" in object_ref.casefold():
        raise ValueError(f"{field} must not use the public release prefix")
    digest = str(value.get("sha256") or "").strip().lower()
    if not _SHA256.fullmatch(digest):
        raise ValueError(f"{field} SHA-256 is invalid")
    if value.get("hash_readback_verified") is not True:
        raise ValueError(f"{field} hash readback is not verified")
    if value.get("encrypted") is not True or not object_ref.casefold().endswith(".gpg"):
        raise ValueError(f"{field} backup is not encrypted ciphertext")
    return {
        "captured_at": captured_at.isoformat(),
        "object": object_ref,
        "sha256": digest,
        "encrypted": True,
        "hash_readback_verified": True,
    }


def _backup_component_status(
    value: object,
    *,
    field: str,
    destinations: set[str],
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("encrypted") is not True:
        raise ValueError(f"{field} is not encrypted")
    digest = str(value.get("sha256") or "").strip().lower()
    objects = value.get("objects")
    if not _SHA256.fullmatch(digest) or not isinstance(objects, Mapping):
        raise ValueError(f"{field} hash or objects are incomplete")
    if set(objects) != destinations:
        raise ValueError(f"{field} cloud destinations are incomplete")
    normalized_objects: dict[str, Any] = {}
    for destination in sorted(destinations):
        cloud_object = objects.get(destination)
        if not isinstance(cloud_object, Mapping):
            raise ValueError(f"{field} {destination} object is missing")
        object_ref = str(cloud_object.get("object") or "").strip()
        if (
            not object_ref.casefold().endswith(".gpg")
            or "costflow/velopack" in object_ref.casefold()
            or cloud_object.get("hash_readback_verified") is not True
        ):
            raise ValueError(f"{field} {destination} hash readback is incomplete")
        normalized_objects[destination] = {
            "object": object_ref,
            "hash_readback_verified": True,
        }
    if len({item["object"] for item in normalized_objects.values()}) != len(normalized_objects):
        raise ValueError(f"{field} cloud objects must be independent")
    return {
        "sha256": digest,
        "encrypted": True,
        "objects": normalized_objects,
    }


def _backup_status(
    value: object,
    *,
    now: datetime,
    expected_gpg_recipient_fingerprint: str,
    expected_cloud_authority_signer_fingerprint: str,
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"hourly", "daily"}:
        raise ValueError("exact hourly and daily backup component status is required")
    contracts = {
        "hourly": {
            "maximum_age": MAX_COS_HOURLY_AGE,
            "components": {"database": {"cos"}},
        },
        "daily": {
            "maximum_age": MAX_ONEDRIVE_DAILY_AGE,
            "components": {
                "database": {"cos", "onedrive"},
                "globals": {"cos", "onedrive"},
            },
        },
    }
    normalized: dict[str, Any] = {}
    for kind, contract in contracts.items():
        status = value.get(kind)
        if not isinstance(status, Mapping) or status.get("kind") != kind:
            raise ValueError(f"{kind} backup status is invalid")
        components = status.get("components")
        required_components = contract["components"]
        if not isinstance(components, Mapping) or set(components) != set(required_components):
            raise ValueError(f"{kind} backup components are incomplete")
        normalized_components = {
            component: _backup_component_status(
                components[component],
                field=f"{kind} {component}",
                destinations=destinations,
            )
            for component, destinations in required_components.items()
        }
        captured_at = _age(
            status.get("captured_at"),
            field=f"{kind} backup status",
            now=now,
            maximum=contract["maximum_age"],
        )
        authority_sha256 = str(status.get("cloud_authority_evidence_sha256") or "").strip().lower()
        authority_signature_sha256 = (
            str(status.get("cloud_authority_signature_sha256") or "").strip().lower()
        )
        authority_signer_fingerprint = (
            str(status.get("cloud_authority_signer_fingerprint") or "").strip().upper()
        )
        recipient_fingerprint = str(status.get("gpg_recipient_fingerprint") or "").strip().upper()
        authority = status.get("cloud_authority")
        if (
            not _SHA256.fullmatch(authority_sha256)
            or not _SHA256.fullmatch(authority_signature_sha256)
            or recipient_fingerprint != expected_gpg_recipient_fingerprint
            or authority_signer_fingerprint != expected_cloud_authority_signer_fingerprint
            or not isinstance(authority, Mapping)
        ):
            raise ValueError(f"{kind} cloud authority binding is incomplete")
        normalized[kind] = {
            "captured_at": captured_at.isoformat(),
            "kind": kind,
            "gpg_recipient_fingerprint": recipient_fingerprint,
            "cloud_authority_evidence_sha256": authority_sha256,
            "cloud_authority_signature_sha256": authority_signature_sha256,
            "cloud_authority_signer_fingerprint": authority_signer_fingerprint,
            "cloud_authority": dict(authority),
            "components": normalized_components,
        }
    return normalized


def _backup_runtime(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("backup runtime evidence is missing")
    service = value.get("service")
    timer = value.get("timer")
    if not isinstance(service, Mapping) or not isinstance(timer, Mapping):
        raise ValueError("backup systemd service and timer evidence is missing")
    normalized_service = {
        "name": str(service.get("name") or "").strip(),
        "load_state": str(service.get("load_state") or "").strip(),
        "user": str(service.get("user") or "").strip(),
        "result": str(service.get("result") or "").strip(),
    }
    if normalized_service != {
        "name": "costflow-backup.service",
        "load_state": "loaded",
        "user": "root",
        "result": "success",
    }:
        raise ValueError("backup systemd service must be loaded, successful and root-managed")
    normalized_timer = {
        "name": str(timer.get("name") or "").strip(),
        "load_state": str(timer.get("load_state") or "").strip(),
        "active_state": str(timer.get("active_state") or "").strip(),
        "unit_file_state": str(timer.get("unit_file_state") or "").strip(),
    }
    if normalized_timer != {
        "name": "costflow-backup.timer",
        "load_state": "loaded",
        "active_state": "active",
        "unit_file_state": "enabled",
    }:
        raise ValueError("backup systemd timer must be loaded, active and enabled")
    fingerprints = value.get("public_key_fingerprints")
    if not isinstance(fingerprints, list) or not fingerprints:
        raise ValueError("backup public-key evidence is missing")
    normalized_fingerprints = sorted(
        {str(fingerprint or "").strip().upper() for fingerprint in fingerprints}
    )
    if len(normalized_fingerprints) != len(fingerprints) or any(
        not _GPG_FINGERPRINT.fullmatch(fingerprint) for fingerprint in normalized_fingerprints
    ):
        raise ValueError("backup public-key fingerprint is invalid")
    secret_key_count = _nonnegative_int(
        value.get("secret_key_count"), field="backup private key count"
    )
    if secret_key_count != 0:
        raise ValueError("backup server must not contain a decryption private key")
    runtime_plaintext_backup_count = _nonnegative_int(
        value.get("runtime_plaintext_backup_count"),
        field="new backup runtime plaintext count",
    )
    if runtime_plaintext_backup_count != 0:
        raise ValueError("new backup runtime plaintext files are forbidden")
    legacy_cron = value.get("legacy_onedrive_cron")
    if not isinstance(legacy_cron, Mapping) or {
        "path": str(legacy_cron.get("path") or "").strip(),
        "present": legacy_cron.get("present"),
    } != {"path": "/etc/cron.d/costflow-onedrive", "present": False}:
        raise ValueError("legacy OneDrive cron must be absent")
    return {
        "service": normalized_service,
        "timer": normalized_timer,
        "public_key_fingerprints": normalized_fingerprints,
        "secret_key_count": 0,
        "runtime_plaintext_backup_count": 0,
        "legacy_onedrive_cron": {
            "path": "/etc/cron.d/costflow-onedrive",
            "present": False,
        },
    }


def _cloud_control(
    value: object,
    *,
    field: str,
    expected_values: set[str],
    captured_at: datetime,
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("verified") is not True:
        raise ValueError(f"{field} must be verified by provider readback")
    readback_value = str(value.get("value") or "").strip()
    if readback_value not in expected_values:
        raise ValueError(f"{field} readback has an unsafe value")
    checked_at = _utc_datetime(value.get("checked_at"), field=f"{field} readback")
    if checked_at > captured_at + timedelta(minutes=5) or captured_at - checked_at > timedelta(
        hours=24
    ):
        raise ValueError(f"{field} readback is outside the provider evidence window")
    response_sha256 = str(value.get("response_sha256") or "").strip().lower()
    if not _SHA256.fullmatch(response_sha256):
        raise ValueError(f"{field} provider response hash is invalid")
    return {
        "verified": True,
        "value": readback_value,
        "checked_at": checked_at.isoformat(),
        "response_sha256": response_sha256,
    }


def _cloud_authority(
    value: object,
    *,
    now: datetime,
    object_refs: Mapping[str, list[str]],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("dual-cloud authority readback is missing")
    if value.get("schema") != CLOUD_AUTHORITY_READBACK_SCHEMA:
        raise ValueError("dual-cloud authority readback schema is invalid")
    captured_at = _utc_datetime(value.get("captured_at"), field="dual-cloud authority readback")
    valid_until = _utc_datetime(value.get("valid_until"), field="dual-cloud authority validity")
    if (
        captured_at > now + timedelta(minutes=5)
        or valid_until <= now
        or valid_until <= captured_at
        or valid_until - captured_at > MAX_CLOUD_AUTHORITY_VALIDITY
    ):
        raise ValueError("dual-cloud authority readback is expired or has an invalid validity")
    cos = value.get("cos")
    onedrive = value.get("onedrive")
    if not isinstance(cos, Mapping) or not isinstance(onedrive, Mapping):
        raise ValueError("both COS and OneDrive authority readbacks are required")

    cos_remote = str(cos.get("remote") or "").strip()
    onedrive_remote = str(onedrive.get("remote") or "").strip()
    if not _REMOTE_TARGET.fullmatch(cos_remote) or not _REMOTE_TARGET.fullmatch(onedrive_remote):
        raise ValueError("dual-cloud remote identity is invalid")
    if cos_remote.casefold() == onedrive_remote.casefold():
        raise ValueError("COS and OneDrive remotes must be distinct")
    cos_authority = str(cos.get("authority_id") or "").strip()
    onedrive_authority = str(onedrive.get("authority_id") or "").strip()
    if (
        not _COS_AUTHORITY.fullmatch(cos_authority)
        or not _ONEDRIVE_AUTHORITY.fullmatch(onedrive_authority)
        or cos_authority == onedrive_authority
    ):
        raise ValueError("COS and OneDrive authority identities must be complete and distinct")
    if str(cos.get("backend") or "").strip().casefold() != "s3":
        raise ValueError("COS backend must be S3")
    if str(cos.get("provider") or "").strip().casefold() != "tencentcos":
        raise ValueError("COS provider must be Tencent COS")
    if str(onedrive.get("backend") or "").strip().casefold() != "onedrive":
        raise ValueError("OneDrive backend is invalid")
    if str(onedrive.get("provider") or "").strip().casefold() != "microsoftonedrive":
        raise ValueError("OneDrive provider is invalid")
    cos_readback = cos.get("readback")
    onedrive_readback = onedrive.get("readback")
    if not isinstance(cos_readback, Mapping) or not isinstance(onedrive_readback, Mapping):
        raise ValueError("cloud provider readback objects are missing")
    normalized_cos = {
        "remote": cos_remote,
        "authority_id": cos_authority,
        "backend": "s3",
        "provider": "TencentCOS",
        "readback": {
            "private_acl": _cloud_control(
                cos_readback.get("private_acl"),
                field="COS private ACL",
                expected_values={"private"},
                captured_at=captured_at,
            ),
            "versioning": _cloud_control(
                cos_readback.get("versioning"),
                field="COS versioning",
                expected_values={"Enabled"},
                captured_at=captured_at,
            ),
            "server_side_encryption": _cloud_control(
                cos_readback.get("server_side_encryption"),
                field="COS server-side encryption",
                expected_values={"AES256", "KMS"},
                captured_at=captured_at,
            ),
        },
    }
    destination_identity = onedrive_readback.get("destination_identity")
    destination_value = (
        str(destination_identity.get("value") or "").strip()
        if isinstance(destination_identity, Mapping)
        else ""
    )
    normalized_onedrive = {
        "remote": onedrive_remote,
        "authority_id": onedrive_authority,
        "backend": "onedrive",
        "provider": "MicrosoftOneDrive",
        "readback": {
            "destination_identity": _cloud_control(
                destination_identity,
                field="OneDrive destination identity",
                expected_values={destination_value},
                captured_at=captured_at,
            )
        },
    }
    if not normalized_onedrive["readback"]["destination_identity"]["value"]:
        raise ValueError("OneDrive destination identity readback is empty")
    for destination, remote in (("cos", cos_remote), ("onedrive", onedrive_remote)):
        refs = object_refs.get(destination, [])
        prefix = remote.rstrip("/") + "/"
        if not refs or any(not ref.startswith(prefix) for ref in refs):
            raise ValueError(f"{destination} authority does not bind every backup object")
    return {
        "schema": CLOUD_AUTHORITY_READBACK_SCHEMA,
        "captured_at": captured_at.isoformat(),
        "valid_until": valid_until.isoformat(),
        "cos": normalized_cos,
        "onedrive": normalized_onedrive,
    }


def _alerting(
    value: object,
    *,
    now: datetime,
    expected_receipt_signer_fingerprint: str,
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("schema") != EXTERNAL_ALERT_READBACK_SCHEMA:
        raise ValueError("structured external alert readback is missing")
    captured_at = _age(
        value.get("captured_at"),
        field="external alert readback",
        now=now,
        maximum=MAX_GATE_AGE,
    )
    on_failure_unit = str(value.get("on_failure_unit") or "").strip()
    handler = value.get("handler")
    if not isinstance(handler, Mapping):
        raise ValueError("external alert handler readback is missing")
    normalized_handler = {
        "name": str(handler.get("name") or "").strip(),
        "load_state": str(handler.get("load_state") or "").strip(),
        "user": str(handler.get("user") or "").strip(),
    }
    if on_failure_unit != "costflow-backup-alert@costflow-backup.service" or normalized_handler != {
        "name": "costflow-backup-alert@.service",
        "load_state": "loaded",
        "user": "root",
    }:
        raise ValueError("backup failure is not bound to the root external alert handler")
    provider = str(value.get("provider") or "").strip().casefold()
    if not provider or provider in {"file", "local", "log", "none", "stdout"}:
        raise ValueError("alert target must be an external provider")
    target_id_sha256 = str(value.get("target_id_sha256") or "").strip().lower()
    curl_config_sha256 = str(value.get("curl_config_sha256") or "").strip().lower()
    receipt_signer_fingerprint = str(value.get("receipt_signer_fingerprint") or "").strip().upper()
    approved_receipt_signer = str(expected_receipt_signer_fingerprint or "").strip().upper()
    if (
        not _SHA256.fullmatch(target_id_sha256)
        or not _SHA256.fullmatch(curl_config_sha256)
        or not _GPG_FINGERPRINT.fullmatch(receipt_signer_fingerprint)
        or not _GPG_FINGERPRINT.fullmatch(approved_receipt_signer)
        or receipt_signer_fingerprint != approved_receipt_signer
    ):
        raise ValueError("external alert target or approved receipt signer identity is invalid")
    last_test = value.get("last_test")
    if not isinstance(last_test, Mapping):
        raise ValueError("external alert delivery test is missing")
    delivered_at = _age(
        last_test.get("delivered_at"),
        field="external alert delivery test",
        now=now,
        maximum=MAX_ALERT_DELIVERY_TEST_AGE,
    )
    delivery_id_sha256 = str(last_test.get("delivery_id_sha256") or "").strip().lower()
    receipt_sha256 = str(last_test.get("receipt_sha256") or "").strip().lower()
    event_id = str(last_test.get("event_id") or "").strip().lower()
    event_id_sha256 = str(last_test.get("event_id_sha256") or "").strip().lower()
    signed_receipt_path = str(last_test.get("signed_receipt_path") or "").strip()
    if (
        last_test.get("status") != "accepted"
        or not re.fullmatch(r"[a-f0-9-]{36}", event_id)
        or event_id_sha256 != hashlib.sha256(event_id.encode()).hexdigest()
        or not _SHA256.fullmatch(delivery_id_sha256)
        or not _SHA256.fullmatch(receipt_sha256)
        or not signed_receipt_path.startswith("/opt/costflow/alert-receipts/")
        or not signed_receipt_path.endswith(".asc")
    ):
        raise ValueError("external alert delivery test is not an accepted hash-bound readback")
    if (
        value.get("configured") is not True
        or value.get("cryptographic_preflight_verified") is not True
    ):
        raise ValueError("external alerting is not configured")
    return {
        "schema": EXTERNAL_ALERT_READBACK_SCHEMA,
        "captured_at": captured_at.isoformat(),
        "on_failure_unit": on_failure_unit,
        "handler": normalized_handler,
        "provider": provider,
        "target_id_sha256": target_id_sha256,
        "curl_config_sha256": curl_config_sha256,
        "receipt_signer_fingerprint": receipt_signer_fingerprint,
        "cryptographic_preflight_verified": True,
        "last_test": {
            "delivered_at": delivered_at.isoformat(),
            "event_id": event_id,
            "event_id_sha256": event_id_sha256,
            "delivery_id_sha256": delivery_id_sha256,
            "receipt_sha256": receipt_sha256,
            "signed_receipt_path": signed_receipt_path,
            "status": "accepted",
        },
        "configured": True,
    }


def _restore_command_results(
    value: object,
    *,
    field: str,
    now: datetime,
    captured_at: datetime,
    maximum_age: timedelta,
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != _REQUIRED_RESTORE_COMMANDS:
        raise ValueError(f"{field} command evidence is incomplete")
    normalized: dict[str, Any] = {}
    command_hashes: set[str] = set()
    for name in sorted(_REQUIRED_RESTORE_COMMANDS):
        receipt = value.get(name)
        if not isinstance(receipt, Mapping):
            raise ValueError(f"{field} {name} command receipt is missing")
        command_sha256 = str(receipt.get("command_sha256") or "").strip().lower()
        stdout_sha256 = str(receipt.get("stdout_sha256") or "").strip().lower()
        stderr_sha256 = str(receipt.get("stderr_sha256") or "").strip().lower()
        if (
            not _SHA256.fullmatch(command_sha256)
            or not _SHA256.fullmatch(stdout_sha256)
            or not _SHA256.fullmatch(stderr_sha256)
            or receipt.get("exit_code") != 0
            or receipt.get("result") != "success"
        ):
            raise ValueError(f"{field} {name} command did not produce a successful hash readback")
        completed_at = _age(
            receipt.get("completed_at"),
            field=f"{field} {name} command",
            now=now,
            maximum=maximum_age,
        )
        if (
            completed_at > captured_at + timedelta(minutes=1)
            or captured_at - completed_at > MAX_RESTORE_COMMAND_ATTESTATION_LAG
        ):
            raise ValueError(f"{field} {name} command is outside the attestation run window")
        if command_sha256 in command_hashes:
            raise ValueError(f"{field} command identities are not distinct")
        command_hashes.add(command_sha256)
        normalized[name] = {
            "command_sha256": command_sha256,
            "stdout_sha256": stdout_sha256,
            "stderr_sha256": stderr_sha256,
            "exit_code": 0,
            "result": "success",
            "completed_at": completed_at.isoformat(),
        }
    return normalized


def verify_signed_restore_envelope(
    value: object,
    *,
    expected_source: str,
    trust_policy: Mapping[str, Any],
    field: str = "isolated restore evidence",
) -> dict[str, Any]:
    """Verify one Ed25519 attestation against an operator-selected trust policy."""

    if not isinstance(value, Mapping):
        raise ValueError(f"{field} evidence is missing")
    if "schema" in value and value.get("schema") != ISOLATED_RESTORE_EVIDENCE_SCHEMA:
        raise ValueError(f"{field} signature envelope schema is invalid")
    publisher_id = str(value.get("publisher_id") or "").strip()
    evidence_ref = str(value.get("evidence_ref") or "").strip()
    evidence_sha256 = str(value.get("evidence_sha256") or "").strip().lower()
    attestation = value.get("attestation")
    encoded_signature = str(value.get("signature") or "").strip()
    if (
        not publisher_id
        or not evidence_ref
        or not _SHA256.fullmatch(evidence_sha256)
        or not isinstance(attestation, Mapping)
        or not encoded_signature
    ):
        raise ValueError(f"{field} trusted publisher signature envelope is incomplete")
    publishers = trust_policy.get("publishers")
    publisher = publishers.get(publisher_id) if isinstance(publishers, Mapping) else None
    if not isinstance(publisher, Mapping) or expected_source not in publisher.get(
        "allowed_sources", frozenset()
    ):
        raise ValueError(f"{field} publisher is not trusted for this source")
    public_key = publisher.get("public_key")
    if not isinstance(public_key, Ed25519PublicKey):
        raise ValueError(f"{field} trusted publisher public key is missing")
    try:
        signature_bytes = base64.b64decode(encoded_signature, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(f"{field} signature encoding is invalid") from exc
    try:
        public_key.verify(
            signature_bytes,
            canonical_signed_restore_bytes(
                publisher_id=publisher_id,
                evidence_ref=evidence_ref,
                evidence_sha256=evidence_sha256,
                attestation=attestation,
            ),
        )
    except InvalidSignature as exc:
        raise ValueError(f"{field} trusted publisher signature is invalid") from exc
    source = str(attestation.get("source") or "").strip().casefold()
    if source != expected_source:
        raise ValueError(f"{field} source is invalid")
    return {
        "publisher_id": publisher_id,
        "evidence_ref": evidence_ref,
        "evidence_sha256": evidence_sha256,
        "publisher": publisher,
        "attestation": attestation,
        "signature": encoded_signature,
        "signature_bytes": signature_bytes,
    }


def _recovery(
    value: object,
    *,
    field: str,
    expected_source: str,
    trust_policy: Mapping[str, Any],
    now: datetime,
    maximum_age: timedelta,
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} evidence is missing")
    verified = verify_signed_restore_envelope(
        value,
        expected_source=expected_source,
        trust_policy=trust_policy,
        field=field,
    )
    publisher_id = verified["publisher_id"]
    evidence_ref = verified["evidence_ref"]
    evidence_sha256 = verified["evidence_sha256"]
    publisher = verified["publisher"]
    attestation = verified["attestation"]
    encoded_signature = verified["signature"]
    signature_bytes = verified["signature_bytes"]
    source = expected_source
    captured_at = _age(attestation.get("captured_at"), field=field, now=now, maximum=maximum_age)
    backup = attestation.get("backup")
    if not isinstance(backup, Mapping):
        raise ValueError(f"{field} backup binding is missing")
    object_ref = str(backup.get("object") or "").strip()
    backup_sha256 = str(backup.get("sha256") or "").strip().lower()
    if (
        not object_ref
        or ":" not in object_ref
        or not object_ref.casefold().endswith(".gpg")
        or "costflow/velopack" in object_ref.casefold()
        or not _SHA256.fullmatch(backup_sha256)
        or backup.get("hash_readback_verified") is not True
    ):
        raise ValueError(f"{field} encrypted backup hash readback is invalid")
    if (
        attestation.get("isolated") is not True
        or attestation.get("ephemeral_environment") is not True
    ):
        raise ValueError(f"{field} must run in an isolated ephemeral environment")
    if attestation.get("server_decryption_performed") is not False:
        raise ValueError(f"{field} must not perform server decryption")
    if attestation.get("server_private_key_present") is not False:
        raise ValueError(f"{field} proves a server decryption private key is present")
    public_key_sha256 = str(publisher.get("public_key_sha256") or "").strip().lower()
    signature_sha256 = hashlib.sha256(signature_bytes).hexdigest()
    trust_policy_sha256 = str(trust_policy.get("sha256") or "").strip().lower()
    attestation_id = str(attestation.get("attestation_id") or "").strip()
    execution = attestation.get("execution")
    if not attestation_id or not isinstance(execution, Mapping):
        raise ValueError(f"{field} external execution identity is missing")
    provider = str(execution.get("provider") or "").strip().casefold()
    environment_id_sha256 = str(execution.get("environment_id_sha256") or "").strip().lower()
    run_id_sha256 = str(execution.get("run_id_sha256") or "").strip().lower()
    if (
        not provider
        or provider in {"production", "production-server", "local", "desktop"}
        or execution.get("external") is not True
        or execution.get("ephemeral") is not True
        or execution.get("production_server_contacted") is not False
        or not _SHA256.fullmatch(environment_id_sha256)
        or not _SHA256.fullmatch(run_id_sha256)
    ):
        raise ValueError(f"{field} did not run in a proven external ephemeral environment")
    ciphertext_sha256 = str(execution.get("ciphertext_sha256_readback") or "").strip().lower()
    restore_id_sha256 = str(execution.get("database_restore_id_sha256") or "").strip().lower()
    destroy_receipt_sha256 = (
        str(execution.get("environment_destroy_receipt_sha256") or "").strip().lower()
    )
    if (
        ciphertext_sha256 != backup_sha256
        or not _SHA256.fullmatch(restore_id_sha256)
        or execution.get("environment_destroyed") is not True
        or not _SHA256.fullmatch(destroy_receipt_sha256)
    ):
        raise ValueError(f"{field} restore or environment-destruction readback is incomplete")
    command_results = _restore_command_results(
        execution.get("command_results"),
        field=field,
        now=now,
        captured_at=captured_at,
        maximum_age=maximum_age,
    )
    checks = attestation.get("checks")
    required_checks = {
        "schema",
        "key_table_counts",
        "authentication",
        "representative_api",
        "background_jobs",
    }
    if not isinstance(checks, Mapping) or set(checks) != required_checks:
        raise ValueError(f"{field} checks are incomplete")
    for check in required_checks - {"key_table_counts"}:
        if checks.get(check) is not True:
            raise ValueError(f"{field} {check.replace('_', ' ')} check is not GREEN")
    table_counts = checks.get("key_table_counts")
    if not isinstance(table_counts, Mapping) or not table_counts:
        raise ValueError(f"{field} key table counts are missing")
    normalized_counts: dict[str, int] = {}
    for table, count in table_counts.items():
        table_name = str(table or "").strip()
        if not table_name:
            raise ValueError(f"{field} key table name is missing")
        normalized_counts[table_name] = _nonnegative_int(count, field=f"{field} key table count")
    if attestation.get("ready") is not True:
        raise ValueError(f"{field} evidence is not GREEN")
    return {
        "source": source,
        "captured_at": captured_at.isoformat(),
        "evidence_ref": evidence_ref,
        "evidence_sha256": evidence_sha256,
        "publisher_id": publisher_id,
        "attestation": dict(attestation),
        "signature": encoded_signature,
        "attestation_id": attestation_id,
        "signature_readback": {
            "publisher_id": publisher_id,
            "algorithm": "ed25519",
            "public_key_sha256": public_key_sha256,
            "signature_sha256": signature_sha256,
            "trust_policy_sha256": trust_policy_sha256,
            "verified": True,
        },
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
            "provider": provider,
            "environment_id_sha256": environment_id_sha256,
            "run_id_sha256": run_id_sha256,
            "external": True,
            "ephemeral": True,
            "production_server_contacted": False,
            "ciphertext_sha256_readback": ciphertext_sha256,
            "database_restore_id_sha256": restore_id_sha256,
            "environment_destroyed": True,
            "environment_destroy_receipt_sha256": destroy_receipt_sha256,
            "command_results": command_results,
        },
        "checks": {
            "schema": True,
            "key_table_counts": dict(sorted(normalized_counts.items())),
            "authentication": True,
            "representative_api": True,
            "background_jobs": True,
        },
        "ready": True,
    }


def validate_signed_restore_evidence(
    envelope: object,
    *,
    expected_source: str,
    restore_trust_policy: Path | Mapping[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate one complete signed restore terminal for periodic monitoring."""

    source = str(expected_source or "").strip().casefold()
    maximum_age = {
        "cos": MAX_COS_MONTHLY_RESTORE_AGE,
        "onedrive": MAX_ONEDRIVE_QUARTERLY_RESTORE_AGE,
    }.get(source)
    if maximum_age is None:
        raise ValueError("restore evidence source must be cos or onedrive")
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        raise ValueError("now must include a timezone")
    current_time = current_time.astimezone(UTC)
    trust_policy = (
        load_restore_trust_policy(restore_trust_policy)
        if isinstance(restore_trust_policy, Path)
        else dict(restore_trust_policy)
    )
    if not _SHA256.fullmatch(str(trust_policy.get("sha256") or "")) or not isinstance(
        trust_policy.get("publishers"), Mapping
    ):
        raise ValueError("restore trust policy normalized contract is invalid")
    return _recovery(
        envelope,
        field=f"{source} isolated restore",
        expected_source=source,
        trust_policy=trust_policy,
        now=current_time,
        maximum_age=maximum_age,
    )


def _watchdog_runtime(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("storage watchdog runtime evidence is missing")
    service = value.get("service")
    timer = value.get("timer")
    if not isinstance(service, Mapping) or not isinstance(timer, Mapping):
        raise ValueError("storage watchdog service and timer evidence is missing")
    normalized_service = {
        "name": str(service.get("name") or "").strip(),
        "load_state": str(service.get("load_state") or "").strip(),
        "user": str(service.get("user") or "").strip(),
        "result": str(service.get("result") or "").strip(),
        "on_failure_unit": str(service.get("on_failure_unit") or "").strip(),
    }
    if normalized_service != {
        "name": "costflow-storage-watchdog.service",
        "load_state": "loaded",
        "user": "root",
        "result": "success",
        "on_failure_unit": "costflow-backup-alert@costflow-storage-watchdog.service",
    }:
        raise ValueError("storage watchdog service must be loaded, successful and root-managed")
    normalized_timer = {
        "name": str(timer.get("name") or "").strip(),
        "load_state": str(timer.get("load_state") or "").strip(),
        "active_state": str(timer.get("active_state") or "").strip(),
        "unit_file_state": str(timer.get("unit_file_state") or "").strip(),
    }
    if normalized_timer != {
        "name": "costflow-storage-watchdog.timer",
        "load_state": "loaded",
        "active_state": "active",
        "unit_file_state": "enabled",
    }:
        raise ValueError("storage watchdog timer must be loaded, active and enabled")
    return {"service": normalized_service, "timer": normalized_timer}


def _storage_watchdog(
    value: object,
    *,
    now: datetime,
    root_total: int,
    root_used: int,
    root_free: int,
    backup_dir_bytes: int,
    current_images: set[str],
    rollback_images: set[str],
    installed_images: set[str],
    service_image_bindings: Mapping[str, str],
    restore_trust_policy_sha256: str,
    cloud_authority: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"runtime", "status"}:
        raise ValueError("exact storage watchdog runtime and status evidence is required")
    runtime = _watchdog_runtime(value.get("runtime"))
    status = value.get("status")
    if (
        not isinstance(status, Mapping)
        or status.get("schema") != "costflow.storage_watchdog_status.v1"
    ):
        raise ValueError("storage watchdog status contract is invalid")
    captured_at = _age(
        status.get("captured_at"),
        field="storage watchdog status",
        now=now,
        maximum=MAX_GATE_AGE,
    )
    timer = status.get("backup_timer")
    if not isinstance(timer, Mapping) or {
        "name": str(timer.get("name") or ""),
        "load_state": str(timer.get("load_state") or ""),
        "active_state": str(timer.get("active_state") or ""),
        "unit_file_state": str(timer.get("unit_file_state") or ""),
    } != {
        "name": "costflow-backup.timer",
        "load_state": "loaded",
        "active_state": "active",
        "unit_file_state": "enabled",
    }:
        raise ValueError("storage watchdog does not bind an active backup timer")
    filesystem = status.get("root_filesystem")
    if not isinstance(filesystem, Mapping) or (
        filesystem.get("total_bytes"),
        filesystem.get("used_bytes"),
        filesystem.get("free_bytes"),
    ) != (root_total, root_used, root_free):
        raise ValueError("storage watchdog filesystem readback differs from the gate")
    if status.get("backup_dir_bytes") != backup_dir_bytes:
        raise ValueError("storage watchdog backup directory readback differs from the gate")
    journald = status.get("journald")
    docker_daemon = status.get("docker_daemon")
    if not isinstance(journald, Mapping) or journald.get("system_max_use") != "512M":
        raise ValueError("storage watchdog journald limit is not 512M")
    if not isinstance(docker_daemon, Mapping) or {
        "driver": docker_daemon.get("driver"),
        "max_size": docker_daemon.get("max_size"),
        "max_file": docker_daemon.get("max_file"),
    } != {"driver": "json-file", "max_size": "10m", "max_file": "3"}:
        raise ValueError("storage watchdog Docker daemon logging defaults are not 10m times 3")
    images = status.get("images")
    if not isinstance(images, Mapping):
        raise ValueError("storage watchdog image readback is missing")
    if (
        _image_ids(images.get("current"), field="watchdog current") != current_images
        or _image_ids(images.get("rollback"), field="watchdog rollback") != rollback_images
        or _image_ids(images.get("installed"), field="watchdog installed") != installed_images
    ):
        raise ValueError("storage watchdog image identity differs from the gate")

    all_running = status.get("all_running_container_logging")
    if not isinstance(all_running, Mapping) or type(all_running.get("count")) is not int:
        raise ValueError("all-running container logging readback is missing")
    containers = all_running.get("containers")
    if (
        not isinstance(containers, Mapping)
        or all_running["count"] != len(containers)
        or not containers
    ):
        raise ValueError("all-running container logging count is invalid")
    normalized_running: dict[str, Any] = {}
    for container, logging in containers.items():
        if not isinstance(container, str) or not container or not isinstance(logging, Mapping):
            raise ValueError("all-running container logging identity is invalid")
        image_id = str(logging.get("image_id") or "").strip().lower()
        if image_id not in installed_images or {
            "driver": logging.get("driver"),
            "max_size": logging.get("max_size"),
            "max_file": logging.get("max_file"),
        } != {"driver": "json-file", "max_size": "10m", "max_file": "3"}:
            raise ValueError("one or more running containers have unbounded or unapproved logging")
        normalized_running[container] = {
            "image_id": image_id,
            "driver": "json-file",
            "max_size": "10m",
            "max_file": "3",
        }

    service_logging = status.get("service_logging")
    if not isinstance(service_logging, Mapping) or set(service_logging) != set(
        REQUIRED_RUNTIME_SERVICES
    ):
        raise ValueError("storage watchdog must bind exactly five managed services")
    normalized_services: dict[str, Any] = {}
    used_containers: set[str] = set()
    for service in REQUIRED_RUNTIME_SERVICES:
        logging = service_logging.get(service)
        if not isinstance(logging, Mapping):
            raise ValueError(f"storage watchdog {service} runtime is missing")
        container = str(logging.get("container") or "").strip()
        image_id = str(logging.get("image_id") or "").strip().lower()
        if (
            not container
            or container in used_containers
            or image_id != service_image_bindings[service]
            or image_id not in current_images
            or container not in normalized_running
            or normalized_running[container]["image_id"] != image_id
            or {
                "driver": logging.get("driver"),
                "max_size": logging.get("max_size"),
                "max_file": logging.get("max_file"),
            }
            != {"driver": "json-file", "max_size": "10m", "max_file": "3"}
        ):
            raise ValueError(f"storage watchdog {service} image, state or logging is not approved")
        used_containers.add(container)
        normalized_services[service] = {
            "container": container,
            "image_id": image_id,
            "driver": "json-file",
            "max_size": "10m",
            "max_file": "3",
        }

    backup_freshness = status.get("backup_freshness")
    if not isinstance(backup_freshness, Mapping) or set(backup_freshness) != {
        "hourly",
        "daily",
    }:
        raise ValueError("storage watchdog dual-cloud backup freshness is missing")
    normalized_freshness: dict[str, Any] = {}
    for kind, maximum_age in (
        ("hourly", MAX_COS_HOURLY_AGE),
        ("daily", MAX_ONEDRIVE_DAILY_AGE),
    ):
        freshness = backup_freshness.get(kind)
        if not isinstance(freshness, Mapping):
            raise ValueError(f"storage watchdog {kind} freshness is missing")
        backup_captured = _age(
            freshness.get("captured_at"),
            field=f"storage watchdog {kind} backup",
            now=now,
            maximum=maximum_age,
        )
        authority = freshness.get("cloud_authority")
        if not isinstance(authority, Mapping):
            raise ValueError("storage watchdog cloud authority is missing")
        authority_valid_until = _utc_datetime(
            authority.get("valid_until"), field="storage watchdog cloud authority validity"
        )
        if (
            authority.get("schema") != CLOUD_AUTHORITY_READBACK_SCHEMA
            or authority.get("fresh") is not True
            or authority_valid_until <= now
            or authority.get("captured_at") != cloud_authority.get("captured_at")
            or authority.get("valid_until") != cloud_authority.get("valid_until")
            or backup_captured >= authority_valid_until
        ):
            raise ValueError("storage watchdog cloud authority is expired or differs from the gate")
        normalized_freshness[kind] = {
            "captured_at": backup_captured.isoformat(),
            "age_limit_seconds": int(maximum_age.total_seconds()),
            "cloud_authority": dict(authority),
        }

    restore_receipts = status.get("restore_receipts")
    expected_restores = {"cos_monthly": "cos", "onedrive_quarterly": "onedrive"}
    if not isinstance(restore_receipts, Mapping) or set(restore_receipts) != set(expected_restores):
        raise ValueError("storage watchdog dual-cloud restore verification is missing")
    normalized_restores: dict[str, Any] = {}
    for field, source in expected_restores.items():
        receipt = restore_receipts.get(field)
        if (
            not isinstance(receipt, Mapping)
            or receipt.get("source") != source
            or receipt.get("cryptographically_verified") is not True
            or receipt.get("environment_destroyed") is not True
            or receipt.get("trust_policy_sha256") != restore_trust_policy_sha256
            or not _SHA256.fullmatch(str(receipt.get("signature_sha256") or ""))
            or not _SHA256.fullmatch(str(receipt.get("envelope_sha256") or ""))
        ):
            raise ValueError(f"storage watchdog {source} restore is not cryptographically verified")
        normalized_restores[field] = dict(receipt)
    if status.get("ready") is not True:
        raise ValueError("storage watchdog is not GREEN")
    return {
        "runtime": runtime,
        "status": {
            "schema": "costflow.storage_watchdog_status.v1",
            "captured_at": captured_at.isoformat(),
            "backup_timer": dict(timer),
            "root_filesystem": dict(filesystem),
            "backup_dir_bytes": backup_dir_bytes,
            "journald": dict(journald),
            "docker_daemon": dict(docker_daemon),
            "images": {
                "current": sorted(current_images),
                "rollback": sorted(rollback_images),
                "installed": sorted(installed_images),
            },
            "all_running_container_logging": {
                "count": len(normalized_running),
                "containers": dict(sorted(normalized_running.items())),
            },
            "service_logging": normalized_services,
            "backup_freshness": normalized_freshness,
            "restore_receipts": normalized_restores,
            "ready": True,
        },
    }


def validate_production_storage_gate(
    payload: object,
    *,
    expected_current_image_ids: Iterable[str],
    expected_rollback_image_ids: Iterable[str],
    restore_trust_policy: Path | Mapping[str, Any],
    expected_cloud_authority_evidence_sha256: str,
    expected_gpg_recipient_fingerprint: str,
    expected_cloud_authority_signer_fingerprint: str,
    expected_alert_receipt_signer_fingerprint: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return a normalized GREEN gate or raise on the first unsafe condition."""

    if not isinstance(payload, Mapping):
        raise ValueError("production storage gate must be an object")
    if payload.get("schema") != PRODUCTION_STORAGE_GATE_SCHEMA:
        raise ValueError(
            f"production storage gate schema must equal {PRODUCTION_STORAGE_GATE_SCHEMA}"
        )
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        raise ValueError("now must include a timezone")
    current_time = current_time.astimezone(UTC)
    trust_policy = (
        load_restore_trust_policy(restore_trust_policy)
        if isinstance(restore_trust_policy, Path)
        else dict(restore_trust_policy)
    )
    if not _SHA256.fullmatch(str(trust_policy.get("sha256") or "")) or not isinstance(
        trust_policy.get("publishers"), Mapping
    ):
        raise ValueError("restore trust policy normalized contract is invalid")
    captured_at = _age(
        payload.get("captured_at"),
        field="production storage gate",
        now=current_time,
        maximum=MAX_GATE_AGE,
    )

    root_total = _positive_int(payload.get("root_total_bytes"), field="root total space")
    root_used = _nonnegative_int(payload.get("root_used_bytes"), field="root used space")
    root_free = _positive_int(payload.get("root_free_bytes"), field="root free space")
    if root_used > root_total or root_free > root_total or root_used + root_free > root_total:
        raise ValueError("root filesystem byte readback is inconsistent")
    if root_used * 100 > root_total * MAX_ROOT_USAGE_PERCENT:
        raise ValueError("root filesystem usage is above 65 percent")
    if root_free < MIN_ROOT_FREE_BYTES:
        raise ValueError("root free space is below 15 GiB")
    backup_dir_bytes = _nonnegative_int(
        payload.get("backup_dir_bytes"), field="backup directory size"
    )
    if backup_dir_bytes > MAX_BACKUP_DIR_BYTES:
        raise ValueError("backup directory is above 3 GiB")
    projected_deploy_bytes = _positive_int(
        payload.get("projected_deploy_bytes"), field="projected deploy bytes"
    )
    projected_free = _positive_int(
        payload.get("projected_post_deploy_free_bytes"),
        field="projected post-deploy free space",
    )
    if projected_free != root_free - projected_deploy_bytes:
        raise ValueError("projected post-deploy free space is not bound to deploy bytes")
    if projected_free < MIN_PROJECTED_POST_DEPLOY_FREE_BYTES:
        raise ValueError("projected post-deploy free space is below 12 GiB")

    approved_gpg_recipient = str(expected_gpg_recipient_fingerprint or "").strip().upper()
    if not _GPG_FINGERPRINT.fullmatch(approved_gpg_recipient):
        raise ValueError("expected GPG recipient fingerprint is invalid")
    approved_cloud_authority_signer = (
        str(expected_cloud_authority_signer_fingerprint or "").strip().upper()
    )
    if not _GPG_FINGERPRINT.fullmatch(approved_cloud_authority_signer):
        raise ValueError("expected cloud authority signer fingerprint is invalid")
    if approved_gpg_recipient == approved_cloud_authority_signer:
        raise ValueError(
            "cloud authority signer must differ from the recovery encryption recipient"
        )
    approved_alert_receipt_signer = (
        str(expected_alert_receipt_signer_fingerprint or "").strip().upper()
    )
    if not _GPG_FINGERPRINT.fullmatch(approved_alert_receipt_signer):
        raise ValueError("expected external alert receipt signer fingerprint is invalid")
    if approved_alert_receipt_signer in {
        approved_gpg_recipient,
        approved_cloud_authority_signer,
    }:
        raise ValueError(
            "external alert receipt signer must differ from the recovery recipient and "
            "cloud authority signer"
        )
    normalized_runtime = _backup_runtime(payload.get("backup_runtime"))
    if approved_gpg_recipient not in normalized_runtime["public_key_fingerprints"]:
        raise ValueError("approved GPG recipient is not installed in the backup keyring")
    if approved_cloud_authority_signer not in normalized_runtime["public_key_fingerprints"]:
        raise ValueError("approved cloud authority signer is not installed in the keyring")
    normalized_alerting = _alerting(
        payload.get("alerting"),
        now=current_time,
        expected_receipt_signer_fingerprint=approved_alert_receipt_signer,
    )

    backups = payload.get("backups")
    if not isinstance(backups, Mapping) or set(backups) != {"cos_hourly", "onedrive_daily"}:
        raise ValueError("production storage gate must contain exact dual-cloud backup evidence")
    normalized_backups = {
        "cos_hourly": _backup(
            backups["cos_hourly"],
            field="COS hourly",
            now=current_time,
            maximum_age=MAX_COS_HOURLY_AGE,
        ),
        "onedrive_daily": _backup(
            backups["onedrive_daily"],
            field="OneDrive daily",
            now=current_time,
            maximum_age=MAX_ONEDRIVE_DAILY_AGE,
        ),
    }
    if normalized_backups["cos_hourly"]["object"] == normalized_backups["onedrive_daily"]["object"]:
        raise ValueError("dual-cloud backup objects must be independent")
    normalized_backup_status = _backup_status(
        payload.get("backup_status"),
        now=current_time,
        expected_gpg_recipient_fingerprint=approved_gpg_recipient,
        expected_cloud_authority_signer_fingerprint=approved_cloud_authority_signer,
    )
    approved_cloud_authority_sha256 = (
        str(expected_cloud_authority_evidence_sha256 or "").strip().lower()
    )
    gate_cloud_authority_sha256 = (
        str(payload.get("cloud_authority_evidence_sha256") or "").strip().lower()
    )
    if (
        not _SHA256.fullmatch(approved_cloud_authority_sha256)
        or gate_cloud_authority_sha256 != approved_cloud_authority_sha256
        or any(
            status["cloud_authority_evidence_sha256"] != approved_cloud_authority_sha256
            for status in normalized_backup_status.values()
        )
    ):
        raise ValueError("cloud authority evidence does not match the approved SHA-256")
    if any(
        status["cloud_authority"] != payload.get("cloud_authority")
        for status in normalized_backup_status.values()
    ):
        raise ValueError("cloud authority evidence differs across backup statuses")
    if (
        len(
            {
                status["cloud_authority_signature_sha256"]
                for status in normalized_backup_status.values()
            }
        )
        != 1
    ):
        raise ValueError("cloud authority signature differs across backup statuses")
    hourly_database = normalized_backup_status["hourly"]["components"]["database"]
    daily_database = normalized_backup_status["daily"]["components"]["database"]
    if (
        normalized_backups["cos_hourly"]["captured_at"]
        != normalized_backup_status["hourly"]["captured_at"]
        or normalized_backups["cos_hourly"]["object"] != hourly_database["objects"]["cos"]["object"]
        or normalized_backups["cos_hourly"]["sha256"] != hourly_database["sha256"]
        or normalized_backups["onedrive_daily"]["captured_at"]
        != normalized_backup_status["daily"]["captured_at"]
        or normalized_backups["onedrive_daily"]["object"]
        != daily_database["objects"]["onedrive"]["object"]
        or normalized_backups["onedrive_daily"]["sha256"] != daily_database["sha256"]
    ):
        raise ValueError("backup freshness evidence does not match component status")

    recovery = payload.get("recovery")
    if not isinstance(recovery, Mapping) or set(recovery) != {
        "cos_monthly",
        "onedrive_quarterly",
    }:
        raise ValueError("production storage gate must contain exact dual-cloud recovery evidence")
    normalized_recovery = {
        "cos_monthly": _recovery(
            recovery["cos_monthly"],
            field="COS monthly restore",
            expected_source="cos",
            trust_policy=trust_policy,
            now=current_time,
            maximum_age=MAX_COS_MONTHLY_RESTORE_AGE,
        ),
        "onedrive_quarterly": _recovery(
            recovery["onedrive_quarterly"],
            field="OneDrive quarterly restore",
            expected_source="onedrive",
            trust_policy=trust_policy,
            now=current_time,
            maximum_age=MAX_ONEDRIVE_QUARTERLY_RESTORE_AGE,
        ),
    }
    expected_trust_policy_sha256 = str(trust_policy.get("sha256") or "").strip().lower()
    gate_trust_policy_sha256 = str(payload.get("restore_trust_policy_sha256") or "").strip().lower()
    if (
        not _SHA256.fullmatch(expected_trust_policy_sha256)
        or gate_trust_policy_sha256 != expected_trust_policy_sha256
        or any(
            item["signature_readback"]["trust_policy_sha256"] != expected_trust_policy_sha256
            for item in normalized_recovery.values()
        )
    ):
        raise ValueError("restore evidence is not bound to the expected trust policy")
    if (
        normalized_recovery["cos_monthly"]["backup"]["object"]
        == normalized_recovery["onedrive_quarterly"]["backup"]["object"]
        or normalized_recovery["cos_monthly"]["evidence_ref"]
        == normalized_recovery["onedrive_quarterly"]["evidence_ref"]
        or normalized_recovery["cos_monthly"]["attestation_id"]
        == normalized_recovery["onedrive_quarterly"]["attestation_id"]
        or normalized_recovery["cos_monthly"]["execution"]["environment_id_sha256"]
        == normalized_recovery["onedrive_quarterly"]["execution"]["environment_id_sha256"]
        or normalized_recovery["cos_monthly"]["execution"]["run_id_sha256"]
        == normalized_recovery["onedrive_quarterly"]["execution"]["run_id_sha256"]
        or normalized_recovery["cos_monthly"]["signature_readback"]["signature_sha256"]
        == normalized_recovery["onedrive_quarterly"]["signature_readback"]["signature_sha256"]
    ):
        raise ValueError("dual-cloud recovery evidence must be independent")

    cloud_object_refs = {"cos": [], "onedrive": []}
    cloud_object_refs["cos"].extend(
        [
            normalized_backups["cos_hourly"]["object"],
            normalized_recovery["cos_monthly"]["backup"]["object"],
        ]
    )
    cloud_object_refs["onedrive"].extend(
        [
            normalized_backups["onedrive_daily"]["object"],
            normalized_recovery["onedrive_quarterly"]["backup"]["object"],
        ]
    )
    for status in normalized_backup_status.values():
        for component in status["components"].values():
            for destination, cloud_object in component["objects"].items():
                cloud_object_refs[destination].append(cloud_object["object"])
    normalized_cloud_authority = _cloud_authority(
        payload.get("cloud_authority"),
        now=current_time,
        object_refs=cloud_object_refs,
    )

    images = payload.get("images")
    if not isinstance(images, Mapping) or set(images) != {"current", "rollback", "installed"}:
        raise ValueError("current, rollback and installed image identity is required")
    current = _image_ids(images["current"], field="current")
    rollback = _image_ids(images["rollback"], field="rollback")
    installed = _image_ids(images["installed"], field="installed")
    expected_current = _expected_image_ids(expected_current_image_ids, field="current")
    expected_rollback = _expected_image_ids(expected_rollback_image_ids, field="rollback")
    if current != expected_current:
        raise ValueError("current image identity does not match the approved set")
    if rollback != expected_rollback:
        raise ValueError("rollback image identity does not match the approved set")
    if current & rollback:
        raise ValueError("current and rollback image sets must be distinct")
    if installed != current | rollback:
        raise ValueError("installed Docker images must equal current plus rollback")
    raw_service_bindings = payload.get("service_image_bindings")
    if not isinstance(raw_service_bindings, Mapping) or set(raw_service_bindings) != set(
        REQUIRED_RUNTIME_SERVICES
    ):
        raise ValueError("exact five-service image bindings are required")
    service_bindings = {
        service: str(raw_service_bindings[service] or "").strip().lower()
        for service in REQUIRED_RUNTIME_SERVICES
    }
    if any(
        not _IMAGE_ID.fullmatch(image_id) or image_id not in current
        for image_id in service_bindings.values()
    ):
        raise ValueError("five-service image bindings must use approved current images")
    normalized_watchdog = _storage_watchdog(
        payload.get("storage_watchdog"),
        now=current_time,
        root_total=root_total,
        root_used=root_used,
        root_free=root_free,
        backup_dir_bytes=backup_dir_bytes,
        current_images=current,
        rollback_images=rollback,
        installed_images=installed,
        service_image_bindings=service_bindings,
        restore_trust_policy_sha256=expected_trust_policy_sha256,
        cloud_authority=normalized_cloud_authority,
    )

    return {
        "schema": PRODUCTION_STORAGE_GATE_SCHEMA,
        "captured_at": captured_at.isoformat(),
        "root_total_bytes": root_total,
        "root_used_bytes": root_used,
        "root_free_bytes": root_free,
        "backup_dir_bytes": backup_dir_bytes,
        "projected_deploy_bytes": projected_deploy_bytes,
        "projected_post_deploy_free_bytes": projected_free,
        "backup_runtime": normalized_runtime,
        "alerting": normalized_alerting,
        "backups": normalized_backups,
        "backup_status": normalized_backup_status,
        "cloud_authority": normalized_cloud_authority,
        "cloud_authority_evidence_sha256": approved_cloud_authority_sha256,
        "gpg_recipient_fingerprint": approved_gpg_recipient,
        "cloud_authority_signer_fingerprint": approved_cloud_authority_signer,
        "restore_trust_policy_sha256": expected_trust_policy_sha256,
        "recovery": normalized_recovery,
        "service_image_bindings": service_bindings,
        "storage_watchdog": normalized_watchdog,
        "images": {
            "current": sorted(current),
            "rollback": sorted(rollback),
            "installed": sorted(installed),
        },
        "ready": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--expected-current-image-id", action="append", default=[])
    parser.add_argument("--expected-rollback-image-id", action="append", default=[])
    parser.add_argument("--restore-trust-policy", type=Path, required=True)
    parser.add_argument("--expected-cloud-authority-evidence-sha256", required=True)
    parser.add_argument("--expected-gpg-recipient-fingerprint", required=True)
    parser.add_argument("--expected-cloud-authority-signer-fingerprint", required=True)
    parser.add_argument("--expected-alert-receipt-signer-fingerprint", required=True)
    args = parser.parse_args(argv)
    payload = json.loads(args.evidence.read_text(encoding="utf-8"))
    normalized = validate_production_storage_gate(
        payload,
        expected_current_image_ids=args.expected_current_image_id,
        expected_rollback_image_ids=args.expected_rollback_image_id,
        restore_trust_policy=args.restore_trust_policy,
        expected_cloud_authority_evidence_sha256=(args.expected_cloud_authority_evidence_sha256),
        expected_gpg_recipient_fingerprint=args.expected_gpg_recipient_fingerprint,
        expected_cloud_authority_signer_fingerprint=(
            args.expected_cloud_authority_signer_fingerprint
        ),
        expected_alert_receipt_signer_fingerprint=(args.expected_alert_receipt_signer_fingerprint),
    )
    print(json.dumps(normalized, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
