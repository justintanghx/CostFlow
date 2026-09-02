"""Collect read-only production backup, recovery and storage-gate evidence.

The server is inspected for a root-owned systemd backup runtime, public-key-only
GPG state and encrypted cloud backup receipts. Restore evidence is produced in
an external isolated environment and supplied as local hash-bound JSON. This
module never sends a private key to the server and never decrypts a backup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from phase9_final_data_invariants import DEFAULT_ARTIFACT_DIR  # noqa: E402
from phase9_postgres_prepare import (  # noqa: E402
    BACKUP_SCRIPT_PATH,
    _docker_cmd,
    _ssh_base,
)
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402
from production_storage_gate import (  # noqa: E402
    CLOUD_AUTHORITY_READBACK_SCHEMA,
    EXTERNAL_ALERT_READBACK_SCHEMA,
    ISOLATED_RESTORE_EVIDENCE_SCHEMA,
    PRODUCTION_STORAGE_GATE_SCHEMA,
    REQUIRED_RUNTIME_SERVICES,
    RESTORE_TRUST_POLICY_SCHEMA,
    canonical_signed_restore_bytes,
    load_restore_trust_policy,
    validate_production_storage_gate,
    verify_signed_restore_envelope,
)

__all__ = [
    "CLOUD_AUTHORITY_READBACK_SCHEMA",
    "EXTERNAL_ALERT_READBACK_SCHEMA",
    "ISOLATED_RESTORE_EVIDENCE_SCHEMA",
    "PRODUCTION_STORAGE_GATE_SCHEMA",
    "RESTORE_TRUST_POLICY_SCHEMA",
    "canonical_signed_restore_bytes",
    "load_restore_trust_policy",
    "validate_production_storage_gate",
]

BACKUP_SERVICE = "costflow-backup.service"
BACKUP_TIMER = "costflow-backup.timer"
BACKUP_STATUS_DIR = "/opt/costflow/backups/status"
BACKUP_GPG_HOMEDIR = "/etc/costflow/gnupg"
LEGACY_ONEDRIVE_CRON = "/etc/cron.d/costflow-onedrive"
EXTERNAL_ALERT_STATUS_PATH = "/opt/costflow/alerting-status.json"
BACKUP_ALERT_HANDLER = "costflow-backup-alert@.service"
STORAGE_WATCHDOG_SERVICE = "costflow-storage-watchdog.service"
STORAGE_WATCHDOG_TIMER = "costflow-storage-watchdog.timer"
STORAGE_WATCHDOG_STATUS_PATH = "/opt/costflow/watchdog-status.json"
BACKUP_ALERT_INSTANCE = f"costflow-backup-alert@{BACKUP_SERVICE}"
STORAGE_WATCHDOG_ALERT_INSTANCE = f"costflow-backup-alert@{STORAGE_WATCHDOG_SERVICE}"
SERVER_BACKUP_STATUS_SCHEMA = "costflow.backup_status.v2"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_GPG_FINGERPRINT = re.compile(r"[0-9A-Fa-f]{40}(?:[0-9A-Fa-f]{24})?\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")


def _remote(
    values: dict[str, str], command: str, *, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_ssh_base(values), command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _remote_text(values: dict[str, str], command: str, *, timeout: int = 60) -> str:
    completed = _remote(values, command, timeout=timeout)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or command).strip())
    return (completed.stdout or "").strip()


def _server_dir(values: dict[str, str]) -> str:
    value = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not value:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    return value


def _compose_file(values: dict[str, str]) -> str:
    return (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()


def _psql(
    values: dict[str, str], sql: str, *, database: str = "postgres", timeout: int = 60
) -> str:
    server_dir = _server_dir(values)
    compose_file = _compose_file(values)
    command = f"cd {shlex.quote(server_dir)} && printf %s {shlex.quote(sql)} | " + _docker_cmd(
        "compose -f "
        f"{shlex.quote(compose_file)} exec -T db "
        f"psql -U postgres -d {shlex.quote(database)} -Atq"
    )
    return _remote_text(values, command, timeout=timeout)


def _properties(text: str) -> dict[str, str]:
    properties: dict[str, str] = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip():
            properties[key.strip()] = value.strip()
    return properties


def _status_timestamp(value: object) -> str:
    text = str(value or "").strip()
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", text):
            parsed = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        else:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("server backup status timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError("server backup status timestamp must include a timezone")
    return parsed.astimezone(UTC).isoformat()


def _read_backup_status(values: dict[str, str], *, kind: str) -> dict[str, Any]:
    path = f"{BACKUP_STATUS_DIR}/{kind}.latest.json"
    raw = _remote_text(values, f"sudo -n cat {shlex.quote(path)}")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{kind} backup status is invalid JSON") from exc
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema") != SERVER_BACKUP_STATUS_SCHEMA
        or payload.get("kind") != kind
    ):
        raise ValueError(f"{kind} backup status contract is invalid")
    component_contracts = {
        "hourly": {"database": {"cos"}},
        "daily": {"database": {"cos", "onedrive"}, "globals": {"cos", "onedrive"}},
        "release": {
            "database": {"cos", "onedrive"},
            "globals": {"cos", "onedrive"},
            "config_and_rollback": {"cos", "onedrive"},
        },
    }
    if kind not in component_contracts:
        raise ValueError("backup status kind is unsupported")
    required_components = component_contracts[kind]
    components = payload.get("components")
    if not isinstance(components, Mapping) or set(components) != set(required_components):
        raise ValueError(f"{kind} backup components are incomplete")
    normalized_components: dict[str, Any] = {}
    for component_name, required_destinations in required_components.items():
        component = components.get(component_name)
        if not isinstance(component, Mapping) or component.get("encrypted") is not True:
            raise ValueError(f"{kind} {component_name} is not encrypted")
        digest = str(component.get("sha256") or "").strip().lower()
        objects = component.get("objects")
        if not _SHA256.fullmatch(digest) or not isinstance(objects, Mapping):
            raise ValueError(f"{kind} {component_name} hash or objects are incomplete")
        if set(objects) != required_destinations:
            raise ValueError(f"{kind} {component_name} cloud destinations are incomplete")
        normalized_objects: dict[str, Any] = {}
        for destination in sorted(required_destinations):
            cloud_object = objects.get(destination)
            if not isinstance(cloud_object, Mapping):
                raise ValueError(f"{kind} {component_name} {destination} object is missing")
            object_ref = str(cloud_object.get("object") or "").strip()
            if (
                not object_ref.casefold().endswith(".gpg")
                or cloud_object.get("hash_readback_verified") is not True
            ):
                raise ValueError(
                    f"{kind} {component_name} {destination} hash readback is incomplete"
                )
            normalized_objects[destination] = {
                "object": object_ref,
                "hash_readback_verified": True,
            }
        if len({item["object"] for item in normalized_objects.values()}) != len(normalized_objects):
            raise ValueError(f"{kind} {component_name} cloud objects must be independent")
        normalized_components[component_name] = {
            "sha256": digest,
            "encrypted": True,
            "objects": normalized_objects,
        }
    cloud_authority_evidence_sha256 = (
        str(payload.get("cloud_authority_evidence_sha256") or "").strip().lower()
    )
    cloud_authority_signature_sha256 = (
        str(payload.get("cloud_authority_signature_sha256") or "").strip().lower()
    )
    cloud_authority_signer_fingerprint = (
        str(payload.get("cloud_authority_signer_fingerprint") or "").strip().upper()
    )
    backup_runtime = payload.get("backup_runtime")
    recipient_fingerprint = (
        str(backup_runtime.get("gpg_recipient_fingerprint") or "").strip().upper()
        if isinstance(backup_runtime, Mapping)
        else ""
    )
    cloud_authority = payload.get("cloud_authority")
    if (
        not _SHA256.fullmatch(cloud_authority_evidence_sha256)
        or not _SHA256.fullmatch(cloud_authority_signature_sha256)
        or not _GPG_FINGERPRINT.fullmatch(cloud_authority_signer_fingerprint)
        or not _GPG_FINGERPRINT.fullmatch(recipient_fingerprint)
        or not isinstance(backup_runtime, Mapping)
        or backup_runtime.get("run_as") != "root"
        or backup_runtime.get("server_private_key_present") is not False
        or not isinstance(cloud_authority, Mapping)
    ):
        raise ValueError(f"{kind} cloud authority binding is incomplete")
    return {
        "captured_at": _status_timestamp(payload.get("captured_at")),
        "kind": kind,
        "gpg_recipient_fingerprint": recipient_fingerprint,
        "cloud_authority_evidence_sha256": cloud_authority_evidence_sha256,
        "cloud_authority_signature_sha256": cloud_authority_signature_sha256,
        "cloud_authority_signer_fingerprint": cloud_authority_signer_fingerprint,
        "cloud_authority": dict(cloud_authority),
        "components": normalized_components,
    }


def _cloud_backup_from_status(
    status: Mapping[str, Any], *, component: str, destination: str
) -> dict[str, Any]:
    component_status = status["components"][component]
    cloud_object = component_status["objects"][destination]
    return {
        "captured_at": status["captured_at"],
        "object": cloud_object["object"],
        "sha256": component_status["sha256"],
        "encrypted": True,
        "hash_readback_verified": cloud_object["hash_readback_verified"],
    }


def inspect_release_backup_status(values: dict[str, str]) -> dict[str, Any]:
    """Verify database, globals, config allowlist and rollback bundle evidence."""

    return _read_backup_status(values, kind="release")


def _gpg_fingerprints(text: str) -> list[str]:
    fingerprints: list[str] = []
    for line in text.splitlines():
        fields = line.split(":")
        if fields and fields[0] == "fpr" and len(fields) > 9:
            fingerprint = fields[9].strip().upper()
            if _GPG_FINGERPRINT.fullmatch(fingerprint):
                fingerprints.append(fingerprint)
    return sorted(set(fingerprints))


def inspect_backup_schedule(values: dict[str, str]) -> dict[str, Any]:
    """Inspect only the root systemd/public-key/encrypted-backup boundary."""

    service_properties = _properties(
        _remote_text(
            values,
            "systemctl show "
            f"{BACKUP_SERVICE} --property=LoadState,User,Group,Result,ExecMainStatus",
        )
    )
    timer_properties = _properties(
        _remote_text(
            values,
            "systemctl show "
            f"{BACKUP_TIMER} --property=LoadState,ActiveState,UnitFileState,LastTriggerUSec",
        )
    )
    public_keys = _remote_text(
        values,
        "sudo -n gpg --homedir "
        f"{shlex.quote(BACKUP_GPG_HOMEDIR)} --batch --with-colons --list-keys",
    )
    secret_keys = _remote_text(
        values,
        "sudo -n gpg --homedir "
        f"{shlex.quote(BACKUP_GPG_HOMEDIR)} --batch --with-colons --list-secret-keys",
    )
    plaintext_text = _remote_text(
        values,
        "sudo -n find /opt/costflow/backups -type f ! -path '*/status/*' "
        "\\( -name 'costflow-hourly-*' -o -name 'costflow-daily-*' "
        "-o -name 'costflow-monthly-*' -o -name 'costflow-release-*' \\) "
        "! -name '*.gpg' ! -name '*.gpg.sha256' -printf '.' | wc -c",
    )
    legacy_cron_state = _remote_text(
        values,
        f"if sudo -n test -e {LEGACY_ONEDRIVE_CRON}; then printf present; else printf absent; fi",
    ).strip()
    if legacy_cron_state not in {"present", "absent"}:
        raise ValueError("legacy OneDrive cron readback is invalid")
    try:
        plaintext_count = int(plaintext_text.strip())
    except ValueError as exc:
        raise ValueError("plaintext backup count is invalid") from exc
    fingerprints = _gpg_fingerprints(public_keys)
    secret_key_count = sum(
        1 for line in secret_keys.splitlines() if line.startswith(("sec:", "ssb:"))
    )
    runtime = {
        "service": {
            "name": BACKUP_SERVICE,
            "load_state": service_properties.get("LoadState", ""),
            "user": service_properties.get("User", ""),
            "result": service_properties.get("Result", ""),
        },
        "timer": {
            "name": BACKUP_TIMER,
            "load_state": timer_properties.get("LoadState", ""),
            "active_state": timer_properties.get("ActiveState", ""),
            "unit_file_state": timer_properties.get("UnitFileState", ""),
        },
        "public_key_fingerprints": fingerprints,
        "secret_key_count": secret_key_count,
        "runtime_plaintext_backup_count": plaintext_count,
        "legacy_onedrive_cron": {
            "path": LEGACY_ONEDRIVE_CRON,
            "present": legacy_cron_state == "present",
        },
    }
    hourly_status = _read_backup_status(values, kind="hourly")
    daily_status = _read_backup_status(values, kind="daily")
    if (
        hourly_status["cloud_authority_evidence_sha256"]
        != daily_status["cloud_authority_evidence_sha256"]
        or hourly_status["cloud_authority_signature_sha256"]
        != daily_status["cloud_authority_signature_sha256"]
        or hourly_status["gpg_recipient_fingerprint"] != daily_status["gpg_recipient_fingerprint"]
        or hourly_status["cloud_authority_signer_fingerprint"]
        != daily_status["cloud_authority_signer_fingerprint"]
        or hourly_status["cloud_authority"] != daily_status["cloud_authority"]
    ):
        raise ValueError("cloud authority evidence differs across backup statuses")
    if hourly_status["gpg_recipient_fingerprint"] not in fingerprints:
        raise ValueError("backup status recipient is not installed in the root GPG keyring")
    if hourly_status["cloud_authority_signer_fingerprint"] not in fingerprints:
        raise ValueError("cloud authority signer is not installed in the root GPG keyring")
    backups = {
        "cos_hourly": _cloud_backup_from_status(
            hourly_status, component="database", destination="cos"
        ),
        "onedrive_daily": _cloud_backup_from_status(
            daily_status, component="database", destination="onedrive"
        ),
    }
    configured = (
        runtime["service"]["load_state"] == "loaded"
        and runtime["service"]["user"] == "root"
        and runtime["service"]["result"] == "success"
        and runtime["timer"]["load_state"] == "loaded"
        and runtime["timer"]["active_state"] == "active"
        and runtime["timer"]["unit_file_state"] == "enabled"
        and bool(fingerprints)
        and secret_key_count == 0
        and plaintext_count == 0
        and legacy_cron_state == "absent"
    )
    return {
        "script_path": BACKUP_SCRIPT_PATH,
        "backup_runtime": runtime,
        "backup_status": {"hourly": hourly_status, "daily": daily_status},
        "backups": backups,
        "cloud_authority_evidence_sha256": hourly_status["cloud_authority_evidence_sha256"],
        "cloud_authority": hourly_status["cloud_authority"],
        "configured": configured,
    }


def _read_remote_json(values: dict[str, str], path: str, *, field: str) -> dict[str, Any]:
    raw = _remote_text(values, f"sudo -n cat {shlex.quote(path)}")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field} is invalid JSON") from exc
    if not isinstance(payload, Mapping):
        raise ValueError(f"{field} must be an object")
    return dict(payload)


def inspect_monitoring(values: dict[str, str]) -> dict[str, Any]:
    candidates = _remote_text(
        values,
        " ; ".join(
            (
                "ls -1 /etc/cron.d/costflow-monitor /etc/cron.d/costflow-health 2>/dev/null || true",
                "systemctl list-timers --all --no-pager 2>/dev/null | grep -i costflow || true",
                'grep -R "business-api\\|postgres\\|costflow" /etc/cron.d /etc/systemd/system /opt/costflow 2>/dev/null | head -n 60 || true',
            )
        ),
    )
    has_business_api = bool(
        re.search(
            r"business-api|business_api|/business-api|costflow-business-api", candidates, re.I
        )
    )
    has_postgres = bool(re.search(r"postgres|pg_isready|5432|supabase-db", candidates, re.I))
    return {
        "raw_evidence": candidates.strip()[:4000],
        "business_api_health_monitor": has_business_api,
        "postgres_health_monitor": has_postgres,
    }


def inspect_alerting(values: dict[str, str], *, now: datetime | None = None) -> dict[str, Any]:
    _remote_text(
        values,
        "sudo -n /opt/costflow/backup_alert.sh preflight",
        timeout=60,
    )
    backup_properties = _properties(
        _remote_text(
            values,
            f"systemctl show {BACKUP_SERVICE} --property=OnFailure",
        )
    )
    handler_properties = _properties(
        _remote_text(
            values,
            f"systemctl show {BACKUP_ALERT_HANDLER} --property=LoadState,User",
        )
    )
    status = _read_remote_json(
        values,
        EXTERNAL_ALERT_STATUS_PATH,
        field="external alert readback",
    )
    if status.get("schema") != EXTERNAL_ALERT_READBACK_SCHEMA:
        raise ValueError("external alert readback contract is invalid")
    on_failure_units = backup_properties.get("OnFailure", "").split()
    matching_units = [BACKUP_ALERT_INSTANCE] if on_failure_units == [BACKUP_ALERT_INSTANCE] else []
    inspected_at = now or datetime.now(UTC)
    if inspected_at.tzinfo is None:
        raise ValueError("alert inspection time must include a timezone")
    status["captured_at"] = inspected_at.astimezone(UTC).isoformat()
    status["on_failure_unit"] = matching_units[0] if len(matching_units) == 1 else ""
    status["handler"] = {
        "name": BACKUP_ALERT_HANDLER,
        "load_state": handler_properties.get("LoadState", ""),
        "user": handler_properties.get("User", ""),
    }
    status["cryptographic_preflight_verified"] = True
    status["configured"] = (
        len(matching_units) == 1
        and handler_properties.get("LoadState") == "loaded"
        and handler_properties.get("User") == "root"
        and status.get("configured") is True
    )
    return status


def inspect_storage_watchdog(values: dict[str, str]) -> dict[str, Any]:
    """Run the read-only watchdog and bind its root-managed service/timer state."""

    _remote_text(values, "sudo -n /opt/costflow/backup_watchdog.sh", timeout=300)
    service = _properties(
        _remote_text(
            values,
            f"systemctl show {STORAGE_WATCHDOG_SERVICE} --property=LoadState,User,Result,OnFailure",
        )
    )
    timer = _properties(
        _remote_text(
            values,
            f"systemctl show {STORAGE_WATCHDOG_TIMER} "
            "--property=LoadState,ActiveState,UnitFileState",
        )
    )
    watchdog_on_failure = service.get("OnFailure", "").split()
    return {
        "runtime": {
            "service": {
                "name": STORAGE_WATCHDOG_SERVICE,
                "load_state": service.get("LoadState", ""),
                "user": service.get("User", ""),
                "result": service.get("Result", ""),
                "on_failure_unit": (
                    STORAGE_WATCHDOG_ALERT_INSTANCE
                    if watchdog_on_failure == [STORAGE_WATCHDOG_ALERT_INSTANCE]
                    else ""
                ),
            },
            "timer": {
                "name": STORAGE_WATCHDOG_TIMER,
                "load_state": timer.get("LoadState", ""),
                "active_state": timer.get("ActiveState", ""),
                "unit_file_state": timer.get("UnitFileState", ""),
            },
        },
        "status": _read_remote_json(
            values,
            STORAGE_WATCHDOG_STATUS_PATH,
            field="storage watchdog status",
        ),
    }


def _service_image_bindings(values: Iterable[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in values:
        service, separator, image_id = str(raw or "").partition("=")
        service = service.strip()
        image_id = image_id.strip().lower()
        if (
            not separator
            or service not in REQUIRED_RUNTIME_SERVICES
            or service in result
            or not _IMAGE_ID.fullmatch(image_id)
        ):
            raise ValueError("--expected-service-image must be unique SERVICE=sha256:ID")
        result[service] = image_id
    if set(result) != set(REQUIRED_RUNTIME_SERVICES):
        raise ValueError("exactly five --expected-service-image values are required")
    return result


def inspect_audit_retention(values: dict[str, str]) -> dict[str, Any]:
    value = ""
    try:
        value = _psql(
            values,
            "select current_setting('costflow.audit_retention_days', true);",
            timeout=60,
        ).strip()
    except RuntimeError:
        value = ""
    env_value = _remote_text(
        values,
        f"cd {shlex.quote(_server_dir(values))} && grep -E 'BUSINESS_API_.*RETENTION|AUDIT_.*RETENTION' .env 2>/dev/null || true",
    )
    days = 0
    for candidate in (value, env_value):
        match = re.search(r"(\d+)", candidate or "")
        if match:
            days = max(days, int(match.group(1)))
    return {
        "days": days,
        "configured_180_days": days >= 180,
        "raw_evidence": env_value.strip()[:2000],
    }


def load_isolated_restore_evidence(
    path: Path,
    *,
    expected_source: str,
    trust_policy: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify a signed external restore attestation and bind its exact bytes."""

    resolved = path.expanduser().resolve()
    try:
        raw = resolved.read_bytes()
        envelope = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("isolated restore evidence is unreadable") from exc
    if not isinstance(envelope, Mapping):
        raise ValueError("isolated restore evidence must be an object")
    verified = verify_signed_restore_envelope(
        envelope,
        expected_source=expected_source,
        trust_policy=trust_policy,
    )
    publisher_id = verified["publisher_id"]
    attestation = verified["attestation"]
    if attestation.get("server_decryption_performed") is not False:
        raise ValueError("isolated restore evidence reports server decryption")
    if attestation.get("server_private_key_present") is not False:
        raise ValueError("isolated restore evidence reports a server private key")
    backup = attestation.get("backup")
    checks = attestation.get("checks")
    execution = attestation.get("execution")
    if (
        not isinstance(backup, Mapping)
        or not isinstance(checks, Mapping)
        or not isinstance(execution, Mapping)
    ):
        raise ValueError("isolated restore evidence is incomplete")
    return {
        "evidence_ref": verified["evidence_ref"],
        "evidence_sha256": verified["evidence_sha256"],
        "envelope_path": str(resolved),
        "envelope_sha256": hashlib.sha256(raw).hexdigest(),
        "publisher_id": publisher_id,
        "attestation": dict(attestation),
        "signature": verified["signature"],
    }


def _verified_remote_image_ids(
    values: dict[str, str], image_ids: Iterable[str], *, field: str
) -> list[str]:
    requested = sorted({str(image_id or "").strip().lower() for image_id in image_ids})
    if not requested or any(not _IMAGE_ID.fullmatch(image_id) for image_id in requested):
        raise ValueError(f"expected {field} image IDs are missing")
    command = _docker_cmd(
        "image inspect --format '{{.Id}}' "
        + " ".join(shlex.quote(image_id) for image_id in requested)
    )
    actual = sorted(
        {
            line.strip().lower()
            for line in _remote_text(values, command).splitlines()
            if line.strip()
        }
    )
    if actual != requested:
        raise ValueError(f"remote {field} image identity does not match the approved set")
    return actual


def _installed_remote_image_ids(values: dict[str, str]) -> list[str]:
    actual = sorted(
        {
            line.strip().lower()
            for line in _remote_text(
                values,
                _docker_cmd("image ls --no-trunc --quiet"),
            ).splitlines()
            if line.strip()
        }
    )
    if not actual or any(not _IMAGE_ID.fullmatch(image_id) for image_id in actual):
        raise ValueError("installed Docker image identity readback is invalid")
    return actual


def inspect_production_storage_snapshot(
    values: dict[str, str],
    *,
    expected_current_image_ids: Iterable[str],
    expected_rollback_image_ids: Iterable[str],
    expected_cloud_authority_evidence_sha256: str,
    expected_gpg_recipient_fingerprint: str,
    expected_cloud_authority_signer_fingerprint: str,
    expected_alert_receipt_signer_fingerprint: str,
    projected_deploy_bytes: int,
) -> dict[str, Any]:
    """Read the server state needed to build a production storage gate."""

    if type(projected_deploy_bytes) is not int or projected_deploy_bytes <= 0:
        raise ValueError("projected deploy bytes must be an explicit positive integer")
    approved_recipient = str(expected_gpg_recipient_fingerprint or "").strip().upper()
    if not _GPG_FINGERPRINT.fullmatch(approved_recipient):
        raise ValueError("approved backup recipient fingerprint is invalid")
    approved_cloud_signer = str(expected_cloud_authority_signer_fingerprint or "").strip().upper()
    if not _GPG_FINGERPRINT.fullmatch(approved_cloud_signer):
        raise ValueError("approved cloud authority signer fingerprint is invalid")
    if approved_recipient == approved_cloud_signer:
        raise ValueError(
            "cloud authority signer must differ from the recovery encryption recipient"
        )
    approved_alert_signer = str(expected_alert_receipt_signer_fingerprint or "").strip().upper()
    if not _GPG_FINGERPRINT.fullmatch(approved_alert_signer):
        raise ValueError("approved external alert receipt signer fingerprint is invalid")
    if approved_alert_signer in {approved_recipient, approved_cloud_signer}:
        raise ValueError(
            "external alert receipt signer must differ from the recovery recipient and "
            "cloud authority signer"
        )

    backup = inspect_backup_schedule(values)
    approved_cloud_authority_sha256 = (
        str(expected_cloud_authority_evidence_sha256 or "").strip().lower()
    )
    if (
        not _SHA256.fullmatch(approved_cloud_authority_sha256)
        or backup["cloud_authority_evidence_sha256"] != approved_cloud_authority_sha256
    ):
        raise ValueError("server cloud authority evidence does not match the approved SHA-256")
    if any(
        status["gpg_recipient_fingerprint"] != approved_recipient
        for status in backup["backup_status"].values()
    ):
        raise ValueError("server backup recipient does not match the approved offline key")
    if any(
        status["cloud_authority_signer_fingerprint"] != approved_cloud_signer
        for status in backup["backup_status"].values()
    ):
        raise ValueError("cloud authority signer does not match the approved offline key")
    alerting = inspect_alerting(values)
    if (
        str(alerting.get("receipt_signer_fingerprint") or "").strip().upper()
        != approved_alert_signer
    ):
        raise ValueError("external alert receipt signer does not match operator approval")
    storage_watchdog = inspect_storage_watchdog(values)
    watchdog_status = storage_watchdog.get("status")
    if not isinstance(watchdog_status, Mapping):
        raise ValueError("storage watchdog status is missing")
    root_filesystem = watchdog_status.get("root_filesystem")
    if not isinstance(root_filesystem, Mapping):
        raise ValueError("storage watchdog root filesystem readback is missing")
    root_values = (
        root_filesystem.get("total_bytes"),
        root_filesystem.get("used_bytes"),
        root_filesystem.get("free_bytes"),
    )
    if any(type(value) is not int or value < 0 for value in root_values):
        raise ValueError("storage watchdog root filesystem readback is invalid")
    root_total_bytes, root_used_bytes, root_free_bytes = root_values
    backup_dir_bytes = watchdog_status.get("backup_dir_bytes")
    if type(backup_dir_bytes) is not int or backup_dir_bytes < 0:
        raise ValueError("storage watchdog backup directory readback is invalid")
    projected_free = root_free_bytes - projected_deploy_bytes
    current = _verified_remote_image_ids(values, expected_current_image_ids, field="current")
    rollback = _verified_remote_image_ids(values, expected_rollback_image_ids, field="rollback")
    return {
        "root_total_bytes": root_total_bytes,
        "root_used_bytes": root_used_bytes,
        "root_free_bytes": root_free_bytes,
        "backup_dir_bytes": backup_dir_bytes,
        "projected_deploy_bytes": projected_deploy_bytes,
        "projected_post_deploy_free_bytes": projected_free,
        "backup_runtime": backup["backup_runtime"],
        "backups": backup["backups"],
        "backup_status": backup["backup_status"],
        "cloud_authority_evidence_sha256": approved_cloud_authority_sha256,
        "cloud_authority": backup["cloud_authority"],
        "expected_gpg_recipient_fingerprint": approved_recipient,
        "expected_cloud_authority_signer_fingerprint": approved_cloud_signer,
        "alerting": alerting,
        "storage_watchdog": storage_watchdog,
        "images": {
            "current": current,
            "rollback": rollback,
            "installed": _installed_remote_image_ids(values),
        },
    }


def build_production_storage_gate_payload(
    *,
    snapshot: Mapping[str, Any],
    cos_restore_evidence: Path,
    onedrive_restore_evidence: Path,
    restore_trust_policy: Path,
    expected_current_image_ids: Iterable[str],
    expected_rollback_image_ids: Iterable[str],
    expected_cloud_authority_evidence_sha256: str,
    expected_gpg_recipient_fingerprint: str,
    expected_cloud_authority_signer_fingerprint: str,
    expected_alert_receipt_signer_fingerprint: str,
    expected_service_image_ids: Mapping[str, str],
    now: datetime | None = None,
) -> dict[str, Any]:
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None:
        raise ValueError("now must include a timezone")
    trust_policy = load_restore_trust_policy(restore_trust_policy)
    payload = {
        "schema": PRODUCTION_STORAGE_GATE_SCHEMA,
        "captured_at": current_time.astimezone(UTC).isoformat(),
        "root_total_bytes": snapshot.get("root_total_bytes"),
        "root_used_bytes": snapshot.get("root_used_bytes"),
        "root_free_bytes": snapshot.get("root_free_bytes"),
        "backup_dir_bytes": snapshot.get("backup_dir_bytes"),
        "projected_deploy_bytes": snapshot.get("projected_deploy_bytes"),
        "projected_post_deploy_free_bytes": snapshot.get("projected_post_deploy_free_bytes"),
        "backup_runtime": snapshot.get("backup_runtime"),
        "alerting": snapshot.get("alerting"),
        "backups": snapshot.get("backups"),
        "backup_status": snapshot.get("backup_status"),
        "cloud_authority": snapshot.get("cloud_authority"),
        "cloud_authority_evidence_sha256": snapshot.get("cloud_authority_evidence_sha256"),
        "restore_trust_policy_sha256": trust_policy["sha256"],
        "recovery": {
            "cos_monthly": load_isolated_restore_evidence(
                cos_restore_evidence,
                expected_source="cos",
                trust_policy=trust_policy,
            ),
            "onedrive_quarterly": load_isolated_restore_evidence(
                onedrive_restore_evidence,
                expected_source="onedrive",
                trust_policy=trust_policy,
            ),
        },
        "service_image_bindings": dict(expected_service_image_ids),
        "storage_watchdog": snapshot.get("storage_watchdog"),
        "images": snapshot.get("images"),
    }
    return validate_production_storage_gate(
        payload,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        restore_trust_policy=restore_trust_policy,
        expected_cloud_authority_evidence_sha256=(expected_cloud_authority_evidence_sha256),
        expected_gpg_recipient_fingerprint=expected_gpg_recipient_fingerprint,
        expected_cloud_authority_signer_fingerprint=(expected_cloud_authority_signer_fingerprint),
        expected_alert_receipt_signer_fingerprint=(expected_alert_receipt_signer_fingerprint),
        now=current_time,
    )


def build_report(
    *,
    env_file: Path,
    timestamp: str,
    cos_restore_evidence: Path,
    onedrive_restore_evidence: Path,
    restore_trust_policy: Path,
    expected_current_image_ids: Iterable[str],
    expected_rollback_image_ids: Iterable[str],
    expected_cloud_authority_evidence_sha256: str,
    expected_gpg_recipient_fingerprint: str,
    expected_cloud_authority_signer_fingerprint: str,
    expected_alert_receipt_signer_fingerprint: str,
    expected_service_image_ids: Mapping[str, str],
    projected_deploy_bytes: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    values = _parse_env(env_file)
    snapshot = inspect_production_storage_snapshot(
        values,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        expected_cloud_authority_evidence_sha256=(expected_cloud_authority_evidence_sha256),
        expected_gpg_recipient_fingerprint=expected_gpg_recipient_fingerprint,
        expected_cloud_authority_signer_fingerprint=(expected_cloud_authority_signer_fingerprint),
        expected_alert_receipt_signer_fingerprint=(expected_alert_receipt_signer_fingerprint),
        projected_deploy_bytes=projected_deploy_bytes,
    )
    storage_gate = build_production_storage_gate_payload(
        snapshot=snapshot,
        cos_restore_evidence=cos_restore_evidence,
        onedrive_restore_evidence=onedrive_restore_evidence,
        restore_trust_policy=restore_trust_policy,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        expected_cloud_authority_evidence_sha256=(expected_cloud_authority_evidence_sha256),
        expected_gpg_recipient_fingerprint=expected_gpg_recipient_fingerprint,
        expected_cloud_authority_signer_fingerprint=(expected_cloud_authority_signer_fingerprint),
        expected_alert_receipt_signer_fingerprint=(expected_alert_receipt_signer_fingerprint),
        expected_service_image_ids=expected_service_image_ids,
        now=now,
    )
    monitoring = inspect_monitoring(values)
    alerting = storage_gate["alerting"]
    retention = inspect_audit_retention(values)
    report = {
        "generated_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "timestamp": timestamp,
        "mode": "inspect-external-recovery",
        "backup_schedule_configured": True,
        "restore_drill_passed": True,
        "business_api_health_monitor": monitoring["business_api_health_monitor"],
        "postgres_health_monitor": monitoring["postgres_health_monitor"],
        "alerting_configured": alerting["configured"],
        "audit_retention_180_days": retention["configured_180_days"],
        "production_storage_gate": storage_gate,
        "evidence": {
            "backup": {
                "backup_runtime": storage_gate["backup_runtime"],
                "backups": storage_gate["backups"],
                "backup_status": storage_gate["backup_status"],
            },
            "restore_drill": storage_gate["recovery"],
            "monitoring": monitoring,
            "alerting": alerting,
            "audit_retention": retention,
        },
    }
    report["ready"] = (
        all(
            report[key] is True
            for key in (
                "backup_schedule_configured",
                "restore_drill_passed",
                "business_api_health_monitor",
                "postgres_health_monitor",
                "alerting_configured",
                "audit_retention_180_days",
            )
        )
        and storage_gate["ready"] is True
    )
    return report


def _write_report(path: Path, report: dict[str, Any]) -> None:
    _write_immutable_json(path, report)


def _write_immutable_json(path: Path, payload: Mapping[str, Any]) -> None:
    resolved = path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    try:
        with resolved.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except FileExistsError as exc:
        raise ValueError(f"refusing to overwrite immutable evidence: {resolved}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--timestamp", default="")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--storage-gate-out", type=Path, required=True)
    parser.add_argument("--cos-restore-evidence", type=Path, required=True)
    parser.add_argument("--onedrive-restore-evidence", type=Path, required=True)
    parser.add_argument("--restore-trust-policy", type=Path, required=True)
    parser.add_argument("--expected-current-image-id", action="append", required=True)
    parser.add_argument("--expected-rollback-image-id", action="append", required=True)
    parser.add_argument("--expected-cloud-authority-evidence-sha256", required=True)
    parser.add_argument("--expected-gpg-recipient-fingerprint", required=True)
    parser.add_argument("--expected-cloud-authority-signer-fingerprint", required=True)
    parser.add_argument("--expected-alert-receipt-signer-fingerprint", required=True)
    parser.add_argument("--expected-service-image", action="append", required=True)
    parser.add_argument("--projected-deploy-bytes", type=int, required=True)
    args = parser.parse_args(argv)

    timestamp = args.timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    expected_service_image_ids = _service_image_bindings(args.expected_service_image)
    report = build_report(
        env_file=args.env_file,
        timestamp=timestamp,
        cos_restore_evidence=args.cos_restore_evidence,
        onedrive_restore_evidence=args.onedrive_restore_evidence,
        restore_trust_policy=args.restore_trust_policy,
        expected_current_image_ids=args.expected_current_image_id,
        expected_rollback_image_ids=args.expected_rollback_image_id,
        expected_cloud_authority_evidence_sha256=(args.expected_cloud_authority_evidence_sha256),
        expected_gpg_recipient_fingerprint=args.expected_gpg_recipient_fingerprint,
        expected_cloud_authority_signer_fingerprint=(
            args.expected_cloud_authority_signer_fingerprint
        ),
        expected_alert_receipt_signer_fingerprint=(args.expected_alert_receipt_signer_fingerprint),
        expected_service_image_ids=expected_service_image_ids,
        projected_deploy_bytes=args.projected_deploy_bytes,
    )
    output = args.json_out or (
        DEFAULT_ARTIFACT_DIR / f"phase9_ops_backup_restore_monitoring_{timestamp}.json"
    )
    output = output.expanduser().resolve()
    storage_gate_output = args.storage_gate_out.expanduser().resolve()
    if output == storage_gate_output:
        raise ValueError("--json-out and --storage-gate-out must be different files")
    for candidate in (output, storage_gate_output):
        if candidate.exists():
            raise ValueError(f"refusing to overwrite immutable evidence: {candidate}")
    _write_immutable_json(storage_gate_output, report["production_storage_gate"])
    report["production_storage_gate_sha256"] = hashlib.sha256(
        storage_gate_output.read_bytes()
    ).hexdigest()
    _write_report(output, report)
    print(output)
    print(f"storage_gate_sha256={report['production_storage_gate_sha256']}")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
