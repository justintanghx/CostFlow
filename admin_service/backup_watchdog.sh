#!/usr/bin/env bash
# Root-only, read-only health watchdog for CostFlow storage and recovery gates.
# It never removes backups or Docker images. On GREEN it atomically replaces a
# small, secret-free status document; every failed check exits nonzero so
# systemd OnFailure can notify an external destination.
set -Eeuo pipefail

umask 077

die() {
  printf 'costflow-storage-watchdog: %s\n' "$*" >&2
  exit 2
}

require_var() {
  local name="$1"
  [[ -n "${!name:-}" ]] || die "$name is required"
}

[[ "${EUID}" -eq 0 ]] || die "must run as root"

require_var COSTFLOW_WATCHDOG_CURRENT_IMAGE_IDS
require_var COSTFLOW_WATCHDOG_ROLLBACK_IMAGE_IDS
require_var COSTFLOW_WATCHDOG_BUSINESS_API_CONTAINER
require_var COSTFLOW_WATCHDOG_PROJECTION_JOB_EXECUTOR_CONTAINER
require_var COSTFLOW_WATCHDOG_DIAGNOSTICS_RETENTION_CONTAINER
require_var COSTFLOW_WATCHDOG_ADMIN_CONTAINER
require_var COSTFLOW_WATCHDOG_AI_GATEWAY_CONTAINER
require_var COSTFLOW_WATCHDOG_COS_MONTHLY_VERIFIED_RECEIPT
require_var COSTFLOW_WATCHDOG_ONEDRIVE_QUARTERLY_VERIFIED_RECEIPT
require_var COSTFLOW_WATCHDOG_COS_RESTORE_PUBLISHER
require_var COSTFLOW_WATCHDOG_ONEDRIVE_RESTORE_PUBLISHER
require_var COSTFLOW_WATCHDOG_RESTORE_VALIDATOR
require_var COSTFLOW_WATCHDOG_RESTORE_TRUST_POLICY
require_var COSTFLOW_WATCHDOG_RESTORE_TRUST_POLICY_SHA256
require_var COSTFLOW_GPG_RECIPIENT
require_var COSTFLOW_CLOUD_AUTHORITY_SIGNER
[[ "$COSTFLOW_GPG_RECIPIENT" =~ ^([A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})$ ]] ||
  die "full GPG recipient fingerprint required"
[[ "$COSTFLOW_CLOUD_AUTHORITY_SIGNER" =~ ^([A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})$ ]] ||
  die "full cloud authority signer fingerprint required"
[[ "${COSTFLOW_GPG_RECIPIENT^^}" != "${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" ]] ||
  die "cloud authority signer must differ from the recovery encryption recipient"
[[ ! -e /etc/cron.d/costflow-onedrive ]] ||
  die "legacy OneDrive cron must be absent before the storage watchdog can pass"

BACKUP_DIR="${COSTFLOW_BACKUP_DIR:-/opt/costflow/backups}"
STATUS_PATH="${COSTFLOW_WATCHDOG_STATUS_PATH:-/opt/costflow/watchdog-status.json}"
CURRENT_IMAGE_IDS="${COSTFLOW_WATCHDOG_CURRENT_IMAGE_IDS}"
ROLLBACK_IMAGE_IDS="${COSTFLOW_WATCHDOG_ROLLBACK_IMAGE_IDS}"
BUSINESS_CONTAINER="${COSTFLOW_WATCHDOG_BUSINESS_API_CONTAINER}"
PROJECTION_CONTAINER="${COSTFLOW_WATCHDOG_PROJECTION_JOB_EXECUTOR_CONTAINER}"
RETENTION_CONTAINER="${COSTFLOW_WATCHDOG_DIAGNOSTICS_RETENTION_CONTAINER}"
ADMIN_CONTAINER="${COSTFLOW_WATCHDOG_ADMIN_CONTAINER}"
AI_GATEWAY_CONTAINER="${COSTFLOW_WATCHDOG_AI_GATEWAY_CONTAINER}"
COS_RESTORE_RECEIPT="${COSTFLOW_WATCHDOG_COS_MONTHLY_VERIFIED_RECEIPT}"
ONEDRIVE_RESTORE_RECEIPT="${COSTFLOW_WATCHDOG_ONEDRIVE_QUARTERLY_VERIFIED_RECEIPT}"
COS_RESTORE_PUBLISHER="${COSTFLOW_WATCHDOG_COS_RESTORE_PUBLISHER}"
ONEDRIVE_RESTORE_PUBLISHER="${COSTFLOW_WATCHDOG_ONEDRIVE_RESTORE_PUBLISHER}"
RESTORE_VALIDATOR="${COSTFLOW_WATCHDOG_RESTORE_VALIDATOR}"
RESTORE_TRUST_POLICY="${COSTFLOW_WATCHDOG_RESTORE_TRUST_POLICY}"
RESTORE_TRUST_POLICY_SHA256="${COSTFLOW_WATCHDOG_RESTORE_TRUST_POLICY_SHA256}"
VALIDATOR_PYTHON="${COSTFLOW_WATCHDOG_VALIDATOR_PYTHON:-/opt/costflow/backup-venv/bin/python}"
DOCKER_DAEMON_CONFIG="${COSTFLOW_WATCHDOG_DOCKER_DAEMON_CONFIG:-/etc/docker/daemon.json}"
BACKUP_TIMER_UNIT="costflow-backup.timer"
HOURLY_STATUS="$BACKUP_DIR/status/hourly.latest.json"
DAILY_STATUS="$BACKUP_DIR/status/daily.latest.json"

for path in "$BACKUP_DIR" "$STATUS_PATH" "$COS_RESTORE_RECEIPT" \
  "$ONEDRIVE_RESTORE_RECEIPT" "$RESTORE_VALIDATOR" "$RESTORE_TRUST_POLICY" \
  "$VALIDATOR_PYTHON" "$DOCKER_DAEMON_CONFIG"; do
  [[ "$path" = /* ]] || die "all watchdog paths must be absolute"
done
[[ -d "$BACKUP_DIR" && ! -L "$BACKUP_DIR" ]] || die "backup directory is missing or unsafe"

command -v systemctl >/dev/null || die "systemctl is required"
command -v systemd-analyze >/dev/null || die "systemd-analyze is required"
command -v df >/dev/null || die "df is required"
command -v du >/dev/null || die "du is required"
command -v docker >/dev/null || die "docker is required"
command -v python3 >/dev/null || die "python3 is required"
command -v stat >/dev/null || die "stat is required"
command -v dirname >/dev/null || die "dirname is required"
command -v readlink >/dev/null || die "readlink is required"
[[ "$RESTORE_TRUST_POLICY_SHA256" =~ ^[a-f0-9]{64}$ ]] ||
  die "restore trust policy SHA-256 is invalid"

TIMER_LOAD_STATE="$(
  systemctl show "$BACKUP_TIMER_UNIT" --property=LoadState --value --no-pager
)" || die "cannot read backup timer load state"
TIMER_ACTIVE_STATE="$(
  systemctl show "$BACKUP_TIMER_UNIT" --property=ActiveState --value --no-pager
)" || die "cannot read backup timer active state"
TIMER_UNIT_FILE_STATE="$(
  systemctl show "$BACKUP_TIMER_UNIT" --property=UnitFileState --value --no-pager
)" || die "cannot read backup timer enablement state"
[[ "$TIMER_LOAD_STATE" = "loaded" ]] || die "backup timer is not loaded"
[[ "$TIMER_ACTIVE_STATE" = "active" ]] || die "backup timer is not active"
[[ "$TIMER_UNIT_FILE_STATE" = "enabled" ]] || die "backup timer is not enabled"

JOURNALD_CONFIG_READBACK="$(
  systemd-analyze --no-pager cat-config systemd/journald.conf
)" || die "cannot read effective journald configuration"
JOURNALD_JSON="$(
  python3 - "$JOURNALD_CONFIG_READBACK" <<'PY'
# COSTFLOW_WATCHDOG_JOURNALD_VALIDATOR_BEGIN
import json
import re
import sys


section = ""
system_max_use = None
for raw_line in sys.argv[1].splitlines():
    line = raw_line.strip()
    if not line or line.startswith(("#", ";")):
        continue
    section_match = re.fullmatch(r"\[([^]]+)]", line)
    if section_match:
        section = section_match.group(1)
        continue
    if section != "Journal" or "=" not in line:
        continue
    key, value = (part.strip() for part in line.split("=", maxsplit=1))
    if key == "SystemMaxUse":
        system_max_use = value
if system_max_use != "512M":
    raise SystemExit("effective journald SystemMaxUse must equal 512M")
print(
    json.dumps(
        {
            "readback_source": "systemd-analyze cat-config systemd/journald.conf",
            "system_max_use": system_max_use,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
)
# COSTFLOW_WATCHDOG_JOURNALD_VALIDATOR_END
PY
)" || die "journald storage limit is not GREEN"

ROOT_DF_READBACK="$(
  df -B1 --output=size,used,avail,pcent / | awk 'NR == 2 {print $1, $2, $3, $4}'
)" || die "cannot read root filesystem usage"
read -r ROOT_TOTAL ROOT_USED ROOT_FREE ROOT_USAGE_RAW <<<"$ROOT_DF_READBACK" ||
  die "cannot parse root filesystem usage"
[[ "$ROOT_TOTAL" =~ ^[0-9]+$ && "$ROOT_USED" =~ ^[0-9]+$ && \
  "$ROOT_FREE" =~ ^[0-9]+$ && "$ROOT_USAGE_RAW" =~ ^[0-9]+%$ ]] ||
  die "root filesystem usage readback is invalid"
ROOT_USAGE_PERCENT="${ROOT_USAGE_RAW%%%}"
((ROOT_TOTAL > 0 && ROOT_USED <= ROOT_TOTAL && ROOT_FREE <= ROOT_TOTAL)) ||
  die "root filesystem byte readback is inconsistent"
((ROOT_USED + ROOT_FREE <= ROOT_TOTAL && ROOT_USAGE_PERCENT <= 100)) ||
  die "root filesystem usage readback is inconsistent"
((ROOT_FREE >= 15 * 1024 * 1024 * 1024)) || die "root free space is below 15 GiB"
((ROOT_USED * 100 > ROOT_TOTAL * 65)) && die "root filesystem usage is above 65 percent"
((ROOT_USAGE_PERCENT <= 65)) || die "root filesystem usage is above 65 percent"

BACKUP_DIR_BYTES="$(du -sb -- "$BACKUP_DIR" | awk 'NR == 1 {print $1}')" ||
  die "cannot read backup directory size"
[[ "$BACKUP_DIR_BYTES" =~ ^[0-9]+$ ]] || die "backup directory size readback is invalid"
((BACKUP_DIR_BYTES <= 3 * 1024 * 1024 * 1024)) ||
  die "backup directory is above 3 GiB"

verify_root_managed_file() {
  local path="$1"
  local expected_mode="${2:-}"
  local parent mode
  [[ -f "$path" && ! -L "$path" ]] || die "required root-managed file is missing"
  parent="$(dirname -- "$path")"
  [[ -d "$parent" && ! -L "$parent" ]] || die "receipt directory is missing or unsafe"
  [[ "$(stat -c '%u' "$parent")" = "0" ]] || die "receipt directory must be owned by root"
  mode="$(stat -c '%a' "$parent")"
  [[ "$mode" =~ ^[0-7]{3,4}$ ]] || die "receipt directory mode is invalid"
  (((8#$mode & 8#022) == 0)) || die "receipt directory must not be writable by other users"
  [[ "$(stat -c '%u' "$path")" = "0" ]] || die "file must be owned by root"
  mode="$(stat -c '%a' "$path")"
  [[ "$mode" =~ ^[0-7]{3,4}$ ]] || die "file mode is invalid"
  (((8#$mode & 8#022) == 0)) || die "file must not be writable by other users"
  if [[ -n "$expected_mode" && "$mode" != "$expected_mode" ]]; then
    die "root-managed file mode does not match the required mode"
  fi
}

verify_root_managed_file "$HOURLY_STATUS" 600
verify_root_managed_file "$DAILY_STATUS" 600
verify_root_managed_file "$COS_RESTORE_RECEIPT" 600
verify_root_managed_file "$ONEDRIVE_RESTORE_RECEIPT" 600
verify_root_managed_file "$RESTORE_VALIDATOR"
verify_root_managed_file "$RESTORE_TRUST_POLICY"
verify_root_managed_file "$DOCKER_DAEMON_CONFIG"
[[ -x "$VALIDATOR_PYTHON" ]] || die "restore validator Python is not executable"
VALIDATOR_PYTHON_TARGET="$(readlink -f -- "$VALIDATOR_PYTHON")" ||
  die "restore validator Python cannot be resolved"
verify_root_managed_file "$VALIDATOR_PYTHON_TARGET"

COS_RESTORE_JSON="$(
  "$VALIDATOR_PYTHON" "$RESTORE_VALIDATOR" \
    --evidence "$COS_RESTORE_RECEIPT" \
    --trust-policy "$RESTORE_TRUST_POLICY" \
    --expected-source cos \
    --expected-publisher "$COS_RESTORE_PUBLISHER" \
    --expected-trust-policy-sha256 "$RESTORE_TRUST_POLICY_SHA256"
)" || die "COS restore evidence signature is not GREEN"
ONEDRIVE_RESTORE_JSON="$(
  "$VALIDATOR_PYTHON" "$RESTORE_VALIDATOR" \
    --evidence "$ONEDRIVE_RESTORE_RECEIPT" \
    --trust-policy "$RESTORE_TRUST_POLICY" \
    --expected-source onedrive \
    --expected-publisher "$ONEDRIVE_RESTORE_PUBLISHER" \
    --expected-trust-policy-sha256 "$RESTORE_TRUST_POLICY_SHA256"
)" || die "OneDrive restore evidence signature is not GREEN"

# The standalone validator verifies each external Ed25519 envelope against an
# operator-approved trust-policy hash. The inline validator below checks backup
# freshness, cloud-authority validity and the sanitized cryptographic results.
EVIDENCE_JSON="$(
  python3 - "$HOURLY_STATUS" "$DAILY_STATUS" "$COS_RESTORE_JSON" \
    "$ONEDRIVE_RESTORE_JSON" "$RESTORE_TRUST_POLICY_SHA256" \
    "$COSTFLOW_GPG_RECIPIENT" "$COSTFLOW_CLOUD_AUTHORITY_SIGNER" <<'PY'
# COSTFLOW_WATCHDOG_EVIDENCE_VALIDATOR_BEGIN
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path


SHA256 = re.compile(r"[a-f0-9]{64}\Z")
FINGERPRINT = re.compile(r"[A-F0-9]{40}(?:[A-F0-9]{24})?\Z")
NOW = dt.datetime.now(dt.timezone.utc)


def fail(message: str) -> None:
    raise SystemExit(f"invalid watchdog evidence: {message}")


def load(path: str, field: str) -> dict[str, object]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        fail(f"{field} is unreadable: {type(exc).__name__}")
    if not isinstance(value, dict):
        fail(f"{field} must be an object")
    return value


def timestamp(value: object, field: str) -> dt.datetime:
    raw = str(value or "")
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", raw):
            parsed = dt.datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=dt.timezone.utc
            )
        else:
            parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timezone missing")
            parsed = parsed.astimezone(dt.timezone.utc)
    except ValueError:
        fail(f"{field} timestamp is invalid")
    return parsed


def fresh(value: object, field: str, maximum: dt.timedelta) -> dt.datetime:
    captured = timestamp(value, field)
    age = NOW - captured
    if age < -dt.timedelta(minutes=5) or age > maximum:
        fail(f"{field} is stale or from the future")
    return captured


def backup_component(
    value: object,
    field: str,
    destinations: set[str],
) -> None:
    if not isinstance(value, dict) or value.get("encrypted") is not True:
        fail(f"{field} is not encrypted")
    digest_value = value.get("sha256")
    objects = value.get("objects")
    if (
        not isinstance(digest_value, str)
        or not SHA256.fullmatch(digest_value)
        or not isinstance(objects, dict)
    ):
        fail(f"{field} hash or cloud objects are incomplete")
    if set(objects) != destinations:
        fail(f"{field} cloud destinations are incomplete")
    for destination in destinations:
        item = objects.get(destination)
        if not isinstance(item, dict):
            fail(f"{field} {destination} object is missing")
        object_ref = str(item.get("object") or "")
        if (
            not object_ref.endswith(".gpg")
            or ":" not in object_ref
            or "costflow/velopack" in object_ref.casefold()
            or item.get("hash_readback_verified") is not True
        ):
            fail(f"{field} {destination} hash readback is incomplete")


def cloud_authority(
    value: object,
    *,
    backup_captured: dt.datetime,
    expected_recipient: str,
    expected_signer: str,
    payload: dict[str, object],
) -> dict[str, object]:
    expected_recipient = expected_recipient.upper()
    expected_signer = expected_signer.upper()
    if expected_recipient == expected_signer:
        fail("cloud authority signer must differ from the recovery encryption recipient")
    if not isinstance(value, dict) or value.get("schema") != "costflow.cloud_backup_authority.v1":
        fail("cloud authority schema is invalid")
    captured = timestamp(value.get("captured_at"), "cloud authority captured_at")
    valid_until = timestamp(value.get("valid_until"), "cloud authority valid_until")
    if (
        value.get("fresh") is not True
        or captured > NOW + dt.timedelta(minutes=5)
        or valid_until <= NOW
        or valid_until <= captured
        or valid_until - captured > dt.timedelta(days=31)
        or backup_captured < captured
        or backup_captured >= valid_until
    ):
        fail("cloud authority is expired or not valid for this backup")
    recipient = str(payload.get("gpg_recipient_fingerprint") or "").upper()
    signer = str(payload.get("cloud_authority_signer_fingerprint") or "").upper()
    evidence_sha = str(payload.get("cloud_authority_evidence_sha256") or "").lower()
    signature_sha = str(payload.get("cloud_authority_signature_sha256") or "").lower()
    if (
        not FINGERPRINT.fullmatch(expected_recipient)
        or recipient != expected_recipient
        or not FINGERPRINT.fullmatch(expected_signer)
        or signer != expected_signer
        or not SHA256.fullmatch(evidence_sha)
        or not SHA256.fullmatch(signature_sha)
    ):
        fail("cloud authority signer, recipient or hash binding is incomplete")
    return {
        "schema": value["schema"],
        "captured_at": captured.isoformat(),
        "valid_until": valid_until.isoformat(),
        "fresh": True,
        "evidence_sha256": evidence_sha,
        "signature_sha256": signature_sha,
        "signer_fingerprint": signer,
        "gpg_recipient_fingerprint": recipient,
    }


def backup(
    path: str,
    kind: str,
    maximum: dt.timedelta,
    expected_recipient: str,
    expected_signer: str,
) -> dict[str, object]:
    payload = load(path, f"{kind} backup status")
    if (
        payload.get("schema") != "costflow.backup_status.v2"
        or payload.get("kind") != kind
        or payload.get("encrypted") is not True
    ):
        fail(f"{kind} backup status contract is invalid")
    components = payload.get("components")
    expected = {"database"} if kind == "hourly" else {"database", "globals"}
    destinations = {"cos"} if kind == "hourly" else {"cos", "onedrive"}
    if not isinstance(components, dict) or set(components) != expected:
        fail(f"{kind} backup components are incomplete")
    for name in expected:
        backup_component(components[name], f"{kind} {name}", destinations)
    captured = fresh(payload.get("captured_at"), f"{kind} backup status", maximum)
    return {
        "captured_at": captured.isoformat(),
        "age_limit_seconds": int(maximum.total_seconds()),
        "cloud_authority": cloud_authority(
            payload.get("cloud_authority"),
            backup_captured=captured,
            expected_recipient=expected_recipient,
            expected_signer=expected_signer,
            payload=payload,
        ),
    }


def restore(raw: str, source: str, field: str, maximum: dt.timedelta) -> dict[str, object]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        fail(f"{field} validator output is unreadable: {type(exc).__name__}")
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "costflow.verified_restore_watchdog.v1"
        or payload.get("source") != source
        or payload.get("ready") is not True
        or payload.get("environment_destroyed") is not True
    ):
        fail(f"{field} cryptographic verification is incomplete")
    captured = fresh(payload.get("captured_at"), field, maximum)
    if payload.get("trust_policy_sha256") != sys.argv[5]:
        fail(f"{field} trust policy does not match approval")
    signature_raw = payload.get("signature_sha256")
    envelope_raw = payload.get("envelope_sha256")
    if not isinstance(signature_raw, str) or not isinstance(envelope_raw, str):
        fail(f"{field} signature or envelope hash is invalid")
    signature_value = signature_raw.lower()
    envelope_sha = envelope_raw.lower()
    if not SHA256.fullmatch(signature_value) or not SHA256.fullmatch(envelope_sha):
        fail(f"{field} signature or envelope hash is invalid")
    return {
        "source": source,
        "captured_at": captured.isoformat(),
        "age_limit_seconds": int(maximum.total_seconds()),
        "publisher_id": payload.get("publisher_id"),
        "signature_sha256": signature_value,
        "envelope_sha256": envelope_sha,
        "trust_policy_sha256": payload["trust_policy_sha256"],
        "environment_destroyed": True,
        "cryptographically_verified": True,
    }


result = {
    "backup_freshness": {
        "hourly": backup(
            sys.argv[1], "hourly", dt.timedelta(hours=2), sys.argv[6], sys.argv[7]
        ),
        "daily": backup(
            sys.argv[2], "daily", dt.timedelta(hours=26), sys.argv[6], sys.argv[7]
        ),
    },
    "restore_receipts": {
        "cos_monthly": restore(
            sys.argv[3],
            "cos",
            "COS monthly signed restore",
            dt.timedelta(days=31),
        ),
        "onedrive_quarterly": restore(
            sys.argv[4],
            "onedrive",
            "OneDrive quarterly signed restore",
            dt.timedelta(days=92),
        ),
    },
}
if (
    result["backup_freshness"]["hourly"]["cloud_authority"]
    != result["backup_freshness"]["daily"]["cloud_authority"]
):
    fail("cloud authority differs across hourly and daily status")
print(json.dumps(result, separators=(",", ":"), sort_keys=True))
# COSTFLOW_WATCHDOG_EVIDENCE_VALIDATOR_END
PY
)" || die "backup or restore evidence is not GREEN"

INSTALLED_IMAGE_IDS="$(docker image ls -a --no-trunc --quiet)" ||
  die "cannot read installed Docker image IDs"
IMAGE_JSON="$(
  python3 - "$CURRENT_IMAGE_IDS" "$ROLLBACK_IMAGE_IDS" "$INSTALLED_IMAGE_IDS" <<'PY'
import json
import re
import sys


pattern = re.compile(r"sha256:[a-f0-9]{64}\Z")


def expected(raw: str, field: str) -> set[str]:
    values = [value.strip() for value in raw.split(",")]
    if not values or any(not value for value in values):
        raise SystemExit(f"{field} Docker image IDs are missing")
    if any(not pattern.fullmatch(value) for value in values):
        raise SystemExit(f"{field} Docker image identity is incomplete")
    if len(set(values)) != len(values):
        raise SystemExit(f"{field} Docker image identity contains duplicates")
    return set(values)


current = expected(sys.argv[1], "current")
rollback = expected(sys.argv[2], "rollback")
if current & rollback:
    raise SystemExit("current and rollback Docker image IDs must be distinct")
installed_values = [value.strip() for value in sys.argv[3].splitlines() if value.strip()]
if not installed_values or any(not pattern.fullmatch(value) for value in installed_values):
    raise SystemExit("installed Docker image identity is incomplete")
installed = set(installed_values)
if installed != current | rollback:
    raise SystemExit("installed Docker image set differs from exact current plus rollback")
print(
    json.dumps(
        {
            "current": sorted(current),
            "rollback": sorted(rollback),
            "installed": sorted(installed),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
)
PY
)" || die "Docker image lifecycle is not GREEN"

DOCKER_DAEMON_JSON="$(
  python3 - "$DOCKER_DAEMON_CONFIG" <<'PY'
import json
import sys
from pathlib import Path


try:
    value = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, UnicodeError, json.JSONDecodeError) as exc:
    raise SystemExit("Docker daemon configuration is unreadable") from exc
if not isinstance(value, dict) or value.get("log-driver") != "json-file":
    raise SystemExit("Docker daemon log driver must equal json-file")
options = value.get("log-opts")
if not isinstance(options, dict) or options.get("max-size") != "10m" or options.get("max-file") != "3":
    raise SystemExit("Docker daemon log rotation must equal 10m times 3")
print(
    json.dumps(
        {
            "config_path": sys.argv[1],
            "driver": "json-file",
            "max_size": "10m",
            "max_file": "3",
        },
        separators=(",", ":"),
        sort_keys=True,
    )
)
PY
)" || die "Docker daemon logging defaults are not GREEN"

RUNNING_CONTAINER_IDS="$(docker ps --no-trunc --quiet)" ||
  die "cannot enumerate running containers"
[[ -n "$RUNNING_CONTAINER_IDS" ]] || die "no running Docker containers were found"
RUNNING_CONTAINER_INSPECTS="$(
  docker inspect --type container --format '{{json .}}' $RUNNING_CONTAINER_IDS
)" || die "cannot inspect every running container"
ALL_RUNNING_LOGGING_JSON="$(
  python3 - "$RUNNING_CONTAINER_INSPECTS" <<'PY'
# COSTFLOW_WATCHDOG_ALL_RUNNING_LOGGING_VALIDATOR_BEGIN
import json
import re
import sys


image_pattern = re.compile(r"sha256:[a-f0-9]{64}\Z")
result = {}
for raw in sys.argv[1].splitlines():
    if not raw.strip():
        continue
    try:
        inspect = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit("running container inspect readback is invalid") from exc
    name = str(inspect.get("Name") or "").removeprefix("/")
    state = inspect.get("State")
    image_id = str(inspect.get("Image") or "").lower()
    host_config = inspect.get("HostConfig")
    log_config = host_config.get("LogConfig") if isinstance(host_config, dict) else None
    options = log_config.get("Config") if isinstance(log_config, dict) else None
    if not name or name in result or not isinstance(state, dict) or state.get("Running") is not True:
        raise SystemExit("running container identity or state is invalid")
    if not image_pattern.fullmatch(image_id):
        raise SystemExit(f"{name} image identity is invalid")
    if not isinstance(options, dict) or log_config.get("Type") != "json-file":
        raise SystemExit(f"{name} logging driver must be json-file")
    if options.get("max-size") != "10m" or options.get("max-file") != "3":
        raise SystemExit(f"{name} logging rotation must equal 10m times 3")
    result[name] = {
        "image_id": image_id,
        "driver": "json-file",
        "max_size": "10m",
        "max_file": "3",
    }
if not result:
    raise SystemExit("no running container logging readback is available")
print(
    json.dumps(
        {"count": len(result), "containers": result},
        separators=(",", ":"),
        sort_keys=True,
    )
)
# COSTFLOW_WATCHDOG_ALL_RUNNING_LOGGING_VALIDATOR_END
PY
)" || die "one or more running containers have unbounded logging"

BUSINESS_INSPECT="$(
  docker inspect --type container --format '{{json .}}' "$BUSINESS_CONTAINER"
)" || die "cannot inspect business API container"
PROJECTION_INSPECT="$(
  docker inspect --type container --format '{{json .}}' "$PROJECTION_CONTAINER"
)" || die "cannot inspect projection executor container"
RETENTION_INSPECT="$(
  docker inspect --type container --format '{{json .}}' "$RETENTION_CONTAINER"
)" || die "cannot inspect diagnostics retention container"
ADMIN_INSPECT="$(
  docker inspect --type container --format '{{json .}}' "$ADMIN_CONTAINER"
)" || die "cannot inspect CostFlow admin container"
AI_GATEWAY_INSPECT="$(
  docker inspect --type container --format '{{json .}}' "$AI_GATEWAY_CONTAINER"
)" || die "cannot inspect AI gateway container"

LOGGING_JSON="$(
  python3 - "$IMAGE_JSON" "$ALL_RUNNING_LOGGING_JSON" \
    "business_api" "$BUSINESS_CONTAINER" "$BUSINESS_INSPECT" \
    "projection_job_executor" "$PROJECTION_CONTAINER" "$PROJECTION_INSPECT" \
    "diagnostics_retention" "$RETENTION_CONTAINER" "$RETENTION_INSPECT" \
    "admin_service" "$ADMIN_CONTAINER" "$ADMIN_INSPECT" \
    "ai-gateway" "$AI_GATEWAY_CONTAINER" "$AI_GATEWAY_INSPECT" <<'PY'
# COSTFLOW_WATCHDOG_LOGGING_VALIDATOR_BEGIN
import json
import re
import sys


container_pattern = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
try:
    image_contract = json.loads(sys.argv[1])
    current_images = set(image_contract["current"])
    all_running = json.loads(sys.argv[2])["containers"]
except (json.JSONDecodeError, KeyError, TypeError) as exc:
    raise SystemExit("current Docker image contract is invalid") from exc
args = sys.argv[3:]
if len(args) != 15:
    raise SystemExit("exactly five service log configurations are required")
result = {}
containers = set()
for offset in range(0, len(args), 3):
    service, container, raw = args[offset : offset + 3]
    if not container_pattern.fullmatch(container) or container in containers:
        raise SystemExit(f"{service} container identity is invalid or duplicated")
    containers.add(container)
    try:
        inspect = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{service} container readback is invalid") from exc
    if not isinstance(inspect, dict) or inspect.get("Name") != f"/{container}":
        raise SystemExit(f"{service} container identity does not match inspect readback")
    config = inspect.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    state = inspect.get("State")
    if not isinstance(labels, dict) or labels.get("com.docker.compose.service") != service:
        raise SystemExit(f"{service} Compose service identity is invalid")
    if not isinstance(state, dict) or state.get("Running") is not True:
        raise SystemExit(f"{service} container is not running")
    if inspect.get("Image") not in current_images:
        raise SystemExit(f"{service} container is not using an approved current image")
    if container not in all_running or all_running[container].get("image_id") != inspect.get("Image"):
        raise SystemExit(f"{service} container is absent from the all-running readback")
    host_config = inspect.get("HostConfig")
    log_config = host_config.get("LogConfig") if isinstance(host_config, dict) else None
    options = log_config.get("Config") if isinstance(log_config, dict) else None
    if not isinstance(options, dict) or log_config.get("Type") != "json-file":
        raise SystemExit(f"{service} logging driver must be json-file")
    if options.get("max-size") != "10m" or options.get("max-file") != "3":
        raise SystemExit(f"{service} logging rotation must equal 10m times 3")
    result[service] = {
        "container": container,
        "image_id": inspect["Image"],
        "driver": "json-file",
        "max_size": "10m",
        "max_file": "3",
    }
print(json.dumps(result, separators=(",", ":"), sort_keys=True))
# COSTFLOW_WATCHDOG_LOGGING_VALIDATOR_END
PY
)" || die "service log rotation is not GREEN"

python3 - \
  --status-path "$STATUS_PATH" \
  --root-total "$ROOT_TOTAL" \
  --root-used "$ROOT_USED" \
  --root-free "$ROOT_FREE" \
  --root-usage-percent "$ROOT_USAGE_PERCENT" \
  --backup-dir-bytes "$BACKUP_DIR_BYTES" \
  --timer-load-state "$TIMER_LOAD_STATE" \
  --timer-active-state "$TIMER_ACTIVE_STATE" \
  --timer-unit-file-state "$TIMER_UNIT_FILE_STATE" \
  --journald-json "$JOURNALD_JSON" \
  --evidence-json "$EVIDENCE_JSON" \
  --image-json "$IMAGE_JSON" \
  --docker-daemon-json "$DOCKER_DAEMON_JSON" \
  --all-running-logging-json "$ALL_RUNNING_LOGGING_JSON" \
  --logging-json "$LOGGING_JSON" <<'PY' || die "cannot publish watchdog status"
import argparse
import datetime as dt
import json
import os
import stat
import uuid
from pathlib import Path


parser = argparse.ArgumentParser()
parser.add_argument("--status-path", required=True)
parser.add_argument("--root-total", required=True, type=int)
parser.add_argument("--root-used", required=True, type=int)
parser.add_argument("--root-free", required=True, type=int)
parser.add_argument("--root-usage-percent", required=True, type=int)
parser.add_argument("--backup-dir-bytes", required=True, type=int)
parser.add_argument("--timer-load-state", required=True)
parser.add_argument("--timer-active-state", required=True)
parser.add_argument("--timer-unit-file-state", required=True)
parser.add_argument("--journald-json", required=True)
parser.add_argument("--evidence-json", required=True)
parser.add_argument("--image-json", required=True)
parser.add_argument("--docker-daemon-json", required=True)
parser.add_argument("--all-running-logging-json", required=True)
parser.add_argument("--logging-json", required=True)
args = parser.parse_args()

path = Path(args.status_path)
if not path.is_absolute() or path.is_symlink():
    raise SystemExit("watchdog status path must be an absolute non-symlink")
parent = path.parent
try:
    parent_stat = parent.lstat()
except OSError as exc:
    raise SystemExit("watchdog status directory is unavailable") from exc
if (
    not stat.S_ISDIR(parent_stat.st_mode)
    or parent.is_symlink()
    or parent_stat.st_uid != 0
    or stat.S_IMODE(parent_stat.st_mode) & 0o022
):
    raise SystemExit("watchdog status directory must be root-owned and not writable by others")
if path.exists():
    current = path.lstat()
    if current.st_uid != 0 or stat.S_IMODE(current.st_mode) != 0o600:
        raise SystemExit("existing watchdog status must be root-owned mode 0600")

payload = {
    "schema": "costflow.storage_watchdog_status.v1",
    "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    "backup_timer": {
        "name": "costflow-backup.timer",
        "load_state": args.timer_load_state,
        "active_state": args.timer_active_state,
        "unit_file_state": args.timer_unit_file_state,
    },
    "root_filesystem": {
        "total_bytes": args.root_total,
        "used_bytes": args.root_used,
        "free_bytes": args.root_free,
        "usage_percent": args.root_usage_percent,
    },
    "backup_dir_bytes": args.backup_dir_bytes,
    "journald": json.loads(args.journald_json),
    **json.loads(args.evidence_json),
    "images": json.loads(args.image_json),
    "docker_daemon": json.loads(args.docker_daemon_json),
    "all_running_container_logging": json.loads(args.all_running_logging_json),
    "service_logging": json.loads(args.logging_json),
    "ready": True,
}
rendered = (json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n").encode()
temporary = parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
descriptor = os.open(temporary, flags, 0o600)
try:
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(rendered)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
except BaseException:
    # This is the only removal performed by the watchdog: its own unique,
    # unpublished status temporary. Backups, images and receipts stay read-only.
    temporary.unlink(missing_ok=True)
    raise
PY

printf 'costflow-storage-watchdog GREEN status=%s\n' "$STATUS_PATH"
