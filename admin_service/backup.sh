#!/usr/bin/env bash
# Root-only CostFlow backup runtime. The systemd timer calls `scheduled` hourly.
# Database bytes stream directly from PostgreSQL into GPG: no plaintext dump is
# written to disk. Cloud destinations are immutable object names and use rclone
# copyto plus a full ciphertext hash readback. Cloud object expiry is handled
# only from a separately approved explicit manifest; this script never uses a
# mirror operation or broad cloud cleanup.
set -Eeuo pipefail

umask 077

die() {
  printf 'costflow-backup: %s\n' "$*" >&2
  exit 2
}

require_var() {
  local name="$1"
  [[ -n "${!name:-}" ]] || die "$name is required"
}

[[ "${EUID}" -eq 0 ]] || die "must run as root"

require_var COSTFLOW_GPG_RECIPIENT
require_var COSTFLOW_COS_REMOTE
require_var COSTFLOW_ONEDRIVE_REMOTE
require_var COSTFLOW_CLOUD_AUTHORITY_EVIDENCE_SHA256
require_var COSTFLOW_CLOUD_AUTHORITY_SIGNER

BACKUP_DIR="${COSTFLOW_BACKUP_DIR:-/opt/costflow/backups}"
DB_CONTAINER="${COSTFLOW_DB_CONTAINER:-supabase-db}"
DB_NAME="${COSTFLOW_DB_NAME:-postgres}"
GPG_HOMEDIR="${COSTFLOW_GPG_HOMEDIR:-/etc/costflow/gnupg}"
RCLONE_CONFIG="${COSTFLOW_RCLONE_CONFIG:-/etc/costflow/rclone.conf}"
CLOUD_AUTHORITY_EVIDENCE="${COSTFLOW_CLOUD_AUTHORITY_EVIDENCE:-/etc/costflow/cloud-backup-authority.json}"
CLOUD_AUTHORITY_SIGNATURE="${COSTFLOW_CLOUD_AUTHORITY_SIGNATURE:-$CLOUD_AUTHORITY_EVIDENCE.sig}"
COS_REMOTE="${COSTFLOW_COS_REMOTE%/}"
ONEDRIVE_REMOTE="${COSTFLOW_ONEDRIVE_REMOTE%/}"
RELEASE_ALLOWLIST="${COSTFLOW_RELEASE_CONFIG_ALLOWLIST:-}"
MODE="${1:-scheduled}"
ACTIVE_TMP=""
declare -a AUXILIARY_TMP_PATHS=()

cleanup_tmp() {
  local path
  if [[ -n "$ACTIVE_TMP" && -f "$ACTIVE_TMP" ]]; then
    rm -f -- "$ACTIVE_TMP"
  fi
  for path in "${AUXILIARY_TMP_PATHS[@]}"; do
    [[ -f "$path" ]] && rm -f -- "$path"
  done
}
trap cleanup_tmp EXIT

[[ -f "$RCLONE_CONFIG" && ! -L "$RCLONE_CONFIG" ]] || die "root rclone config is missing"
[[ "$(stat -c '%u' "$RCLONE_CONFIG")" = "0" ]] || die "rclone config must be owned by root"
[[ "$(stat -c '%a' "$RCLONE_CONFIG")" = "600" ]] || die "rclone config mode must be 0600"
[[ -f "$CLOUD_AUTHORITY_EVIDENCE" && ! -L "$CLOUD_AUTHORITY_EVIDENCE" ]] ||
  die "cloud authority readback evidence is missing"
[[ "$(stat -c '%u' "$CLOUD_AUTHORITY_EVIDENCE")" = "0" ]] || die "cloud authority evidence must be owned by root"
[[ "$(stat -c '%a' "$CLOUD_AUTHORITY_EVIDENCE")" = "600" ]] || die "cloud authority evidence mode must be 0600"
[[ -f "$CLOUD_AUTHORITY_SIGNATURE" && ! -L "$CLOUD_AUTHORITY_SIGNATURE" ]] ||
  die "cloud authority detached signature is missing"
[[ "$(stat -c '%u' "$CLOUD_AUTHORITY_SIGNATURE")" = "0" ]] || die "cloud authority signature must be owned by root"
[[ "$(stat -c '%a' "$CLOUD_AUTHORITY_SIGNATURE")" = "600" ]] || die "cloud authority signature mode must be 0600"
[[ -d "$GPG_HOMEDIR" ]] || die "GPG public-key home is missing"
[[ "$(stat -c '%u' "$GPG_HOMEDIR")" = "0" ]] || die "GPG public-key home must be owned by root"
[[ "$(stat -c '%a' "$GPG_HOMEDIR")" = "700" ]] || die "GPG public-key home mode must be 0700"
[[ "$COSTFLOW_GPG_RECIPIENT" =~ ^([A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})$ ]] ||
  die "full GPG recipient fingerprint required"
[[ "$COSTFLOW_CLOUD_AUTHORITY_SIGNER" =~ ^([A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})$ ]] ||
  die "full cloud authority signer fingerprint required"
[[ "${COSTFLOW_GPG_RECIPIENT^^}" != "${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" ]] ||
  die "cloud authority signer must differ from the recovery encryption recipient"
[[ "$COSTFLOW_CLOUD_AUTHORITY_EVIDENCE_SHA256" =~ ^[A-Fa-f0-9]{64}$ ]] || die "full cloud authority evidence SHA-256 required"
[[ "$COS_REMOTE" != "$ONEDRIVE_REMOTE" ]] || die "COS and OneDrive remotes must differ"
[[ "$COS_REMOTE" != *"costflow/velopack"* ]] || die "public costflow/velopack prefix is forbidden"
[[ "$COS_REMOTE" =~ ^[A-Za-z0-9._-]+:[A-Za-z0-9._/-]+$ ]] || die "COS remote is invalid"
[[ "$ONEDRIVE_REMOTE" =~ ^[A-Za-z0-9._-]+:[A-Za-z0-9._/-]+$ ]] || die "OneDrive remote is invalid"

command -v docker >/dev/null
command -v gpg >/dev/null
command -v rclone >/dev/null
command -v sha256sum >/dev/null
command -v python3 >/dev/null
command -v flock >/dev/null
command -v mktemp >/dev/null

[[ "$BACKUP_DIR" = /* ]] || die "backup directory must be an absolute path"
[[ ! -L "$BACKUP_DIR" ]] || die "backup directory must not be a symlink"
install -d -o root -g root -m 0700 -- "$BACKUP_DIR"
[[ "$(stat -c '%u' "$BACKUP_DIR")" = "0" ]] || die "backup directory must be owned by root"
[[ "$(stat -c '%a' "$BACKUP_DIR")" = "700" ]] || die "backup directory mode must be 0700"
exec 9>"$BACKUP_DIR/.backup.lock"
flock -n 9 || die "another backup run already owns the backup directory"

# Snapshot the separately renewed evidence/signature pair once under the global
# backup lock. Every later hash, parse and signature check uses these exact bytes.
# If renewal lands between the two copies, detached-signature verification fails
# closed instead of combining fields from different generations.
AUTHORITY_EVIDENCE_SNAPSHOT="$(mktemp "$BACKUP_DIR/.cloud-authority-evidence.XXXXXX")"
AUXILIARY_TMP_PATHS+=("$AUTHORITY_EVIDENCE_SNAPSHOT")
AUTHORITY_SIGNATURE_SNAPSHOT="$(mktemp "$BACKUP_DIR/.cloud-authority-signature.XXXXXX")"
AUXILIARY_TMP_PATHS+=("$AUTHORITY_SIGNATURE_SNAPSHOT")
cp -- "$CLOUD_AUTHORITY_EVIDENCE" "$AUTHORITY_EVIDENCE_SNAPSHOT"
cp -- "$CLOUD_AUTHORITY_SIGNATURE" "$AUTHORITY_SIGNATURE_SNAPSHOT"
chmod 0600 "$AUTHORITY_EVIDENCE_SNAPSHOT" "$AUTHORITY_SIGNATURE_SNAPSHOT"
CLOUD_AUTHORITY_EVIDENCE="$AUTHORITY_EVIDENCE_SNAPSHOT"
CLOUD_AUTHORITY_SIGNATURE="$AUTHORITY_SIGNATURE_SNAPSHOT"

CLOUD_AUTHORITY_EVIDENCE_SHA256="$(sha256sum "$CLOUD_AUTHORITY_EVIDENCE" | awk '{print $1}')"
[[ "$CLOUD_AUTHORITY_EVIDENCE_SHA256" = "${COSTFLOW_CLOUD_AUTHORITY_EVIDENCE_SHA256,,}" ]] ||
  die "cloud authority evidence SHA-256 does not match the approved value"

# The evidence file is generated only from provider/API readback. It contains no
# credentials. Binding its complete SHA-256 here prevents a label-only remote
# rename from being treated as proof of independent clouds or private COS
# controls. The sanitized JSON emitted below is safe to include in status.
CLOUD_AUTHORITY_JSON="$(
  python3 - "$CLOUD_AUTHORITY_EVIDENCE" "$COS_REMOTE" "$ONEDRIVE_REMOTE" <<'PY'
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path


def fail(message: str) -> None:
    raise SystemExit(f"invalid cloud authority evidence: {message}")


def timestamp(value: object, field: str) -> dt.datetime:
    if not isinstance(value, str):
        fail(f"{field} must be an RFC3339 timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        fail(f"{field} must be an RFC3339 timestamp")
    if parsed.tzinfo is None:
        fail(f"{field} must include a timezone")
    return parsed.astimezone(dt.timezone.utc)


def text(node: dict[str, object], field: str) -> str:
    value = node.get(field)
    if not isinstance(value, str) or not value.strip():
        fail(f"{field} must be a nonempty string")
    return value


def readback(node: object, field: str, expected: str | None = None) -> dict[str, str | bool]:
    if not isinstance(node, dict) or node.get("verified") is not True:
        fail(f"{field} must be verified by provider readback")
    value = text(node, "value")
    if expected is not None and value != expected:
        fail(f"{field} must read back as {expected}")
    checked_at = text(node, "checked_at")
    timestamp(checked_at, f"{field}.checked_at")
    response_sha256 = text(node, "response_sha256").lower()
    if not re.fullmatch(r"[a-f0-9]{64}", response_sha256):
        fail(f"{field}.response_sha256 must be complete")
    return {
        "verified": True,
        "value": value,
        "checked_at": checked_at,
        "response_sha256": response_sha256,
    }


path = Path(sys.argv[1])
cos_remote = sys.argv[2]
onedrive_remote = sys.argv[3]
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
except (OSError, UnicodeError, json.JSONDecodeError) as exc:
    fail(f"cannot parse JSON: {type(exc).__name__}")
if not isinstance(payload, dict) or payload.get("schema") != "costflow.cloud_backup_authority.v1":
    fail("schema must be costflow.cloud_backup_authority.v1")

captured_at = text(payload, "captured_at")
valid_until = text(payload, "valid_until")
captured = timestamp(captured_at, "captured_at")
valid = timestamp(valid_until, "valid_until")
now = dt.datetime.now(dt.timezone.utc)
if captured > now + dt.timedelta(minutes=5):
    fail("captured_at is in the future")
if valid <= captured:
    fail("evidence validity is invalid")
if valid - captured > dt.timedelta(days=31):
    fail("evidence validity may not exceed 31 days")

cos = payload.get("cos")
onedrive = payload.get("onedrive")
if not isinstance(cos, dict) or not isinstance(onedrive, dict):
    fail("cos and onedrive objects are required")
if text(cos, "remote") != cos_remote or text(onedrive, "remote") != onedrive_remote:
    fail("evidence remotes must exactly match runtime remotes")
if text(cos, "backend") != "s3" or text(cos, "provider") != "TencentCOS":
    fail("COS must read back as the TencentCOS s3 backend")
if text(onedrive, "backend") != "onedrive" or text(onedrive, "provider") != "MicrosoftOneDrive":
    fail("OneDrive must read back as the MicrosoftOneDrive backend")
cos_authority = text(cos, "authority_id")
onedrive_authority = text(onedrive, "authority_id")
if not re.fullmatch(r"tencent-cos:[A-Za-z0-9._:/-]{3,240}", cos_authority):
    fail("COS authority ID must be a sanitized tencent-cos identity")
if not re.fullmatch(r"onedrive:[A-Za-z0-9._:/-]{3,240}", onedrive_authority):
    fail("OneDrive authority ID must be a sanitized onedrive identity")
if cos_authority == onedrive_authority:
    fail("COS and OneDrive authority IDs must differ")

cos_readback = cos.get("readback")
onedrive_readback = onedrive.get("readback")
if not isinstance(cos_readback, dict) or not isinstance(onedrive_readback, dict):
    fail("provider readback objects are required")
private_acl = readback(cos_readback.get("private_acl"), "cos.private_acl", "private")
versioning = readback(cos_readback.get("versioning"), "cos.versioning", "Enabled")
sse = readback(cos_readback.get("server_side_encryption"), "cos.server_side_encryption")
if sse["value"] not in {"AES256", "KMS"}:
    fail("COS server-side encryption must read back as AES256 or KMS")
destination_identity = readback(
    onedrive_readback.get("destination_identity"),
    "onedrive.destination_identity",
)
for field, proof in (
    ("cos.private_acl", private_acl),
    ("cos.versioning", versioning),
    ("cos.server_side_encryption", sse),
    ("onedrive.destination_identity", destination_identity),
):
    checked = timestamp(proof["checked_at"], f"{field}.checked_at")
    if checked > captured + dt.timedelta(minutes=5):
        fail(f"{field}.checked_at is newer than captured_at")
    if captured - checked > dt.timedelta(hours=24):
        fail(f"{field}.checked_at is more than 24 hours before captured_at")

sanitized = {
    "schema": payload["schema"],
    "captured_at": captured_at,
    "valid_until": valid_until,
    "fresh": valid > now,
    "cos": {
        "backend": "s3",
        "provider": "TencentCOS",
        "authority_id": cos_authority,
        "remote": cos_remote,
        "readback": {
            "private_acl": private_acl,
            "versioning": versioning,
            "server_side_encryption": sse,
        },
    },
    "onedrive": {
        "backend": "onedrive",
        "provider": "MicrosoftOneDrive",
        "authority_id": onedrive_authority,
        "remote": onedrive_remote,
        "readback": {"destination_identity": destination_identity},
    },
}
print(json.dumps(sanitized, separators=(",", ":"), sort_keys=True))
PY
)" || die "cloud authority evidence validation failed"

gpg --homedir "$GPG_HOMEDIR" --batch --with-colons --fingerprint \
  --list-keys "$COSTFLOW_GPG_RECIPIENT" |
  awk -F: -v wanted="${COSTFLOW_GPG_RECIPIENT^^}" \
    '$1 == "fpr" && toupper($10) == wanted { found = 1 } END { exit !found }' ||
  die "GPG public recipient is not installed"
gpg --homedir "$GPG_HOMEDIR" --batch --with-colons --fingerprint \
  --list-keys "$COSTFLOW_CLOUD_AUTHORITY_SIGNER" |
  awk -F: -v wanted="${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" \
    '$1 == "fpr" && toupper($10) == wanted { found = 1 } END { exit !found }' ||
  die "cloud authority signer public key is not installed"
gpg --homedir "$GPG_HOMEDIR" --batch --status-fd 1 \
  --verify "$CLOUD_AUTHORITY_SIGNATURE" "$CLOUD_AUTHORITY_EVIDENCE" 2>/dev/null |
  awk -v wanted="${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" \
    '$1 == "[GNUPG:]" && $2 == "VALIDSIG" && toupper($3) == wanted { found = 1 } END { exit !found }' ||
  die "cloud authority evidence must carry a valid detached signature from the approved offline key"
CLOUD_AUTHORITY_SIGNATURE_SHA256="$(sha256sum "$CLOUD_AUTHORITY_SIGNATURE" | awk '{print $1}')"
[[ "$CLOUD_AUTHORITY_SIGNATURE_SHA256" =~ ^[a-f0-9]{64}$ ]] ||
  die "cloud authority signature SHA-256 verification failed"
if gpg --homedir "$GPG_HOMEDIR" --batch --with-colons \
  --list-secret-keys 2>/dev/null |
  awk -F: '$1 == "sec" { found = 1 } END { exit !found }'; then
  die "server GPG home must not contain any private key"
fi

install -d -o root -g root -m 0700 -- \
  "$BACKUP_DIR/hourly" "$BACKUP_DIR/daily" "$BACKUP_DIR/monthly" \
  "$BACKUP_DIR/release" "$BACKUP_DIR/status"

NOW="$(date -u +%Y%m%dT%H%M%SZ)"
DAY="$(date -u +%Y%m%d)"

status_covers_period() {
  local kind="$1"
  local period="$2"
  local path="$BACKUP_DIR/status/$kind.latest.json"
  [[ -f "$path" ]] || return 1
  python3 - "$path" "$kind" "$period" <<'PY'
import datetime as dt
import json
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
kind = sys.argv[2]
period = sys.argv[3]
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw = str(payload.get("captured_at") or "")
    if re.fullmatch(r"\d{8}T\d{6}Z", raw):
        captured = dt.datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=dt.timezone.utc
        )
    else:
        captured = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if captured.tzinfo is None:
            raise ValueError("timezone missing")
        captured = captured.astimezone(dt.timezone.utc)
except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
    raise SystemExit(1)
if payload.get("schema") != "costflow.backup_status.v2" or payload.get("kind") != kind:
    raise SystemExit(1)
rendered = captured.strftime("%Y%m%d" if kind == "daily" else "%Y%m")
raise SystemExit(0 if rendered == period else 1)
PY
}

prepare_output() {
  local output="$1"
  [[ ! -e "$output" && ! -e "$output.sha256" ]] ||
    die "immutable local backup already exists: $output"
  ACTIVE_TMP="$(mktemp "${output}.tmp.XXXXXX")"
}

finish_ciphertext() {
  local output="$1"
  local digest sidecar_tmp
  gpg --homedir "$GPG_HOMEDIR" --batch --list-packets "$ACTIVE_TMP" >/dev/null
  digest="$(sha256sum "$ACTIVE_TMP" | awk '{print $1}')"
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || die "ciphertext SHA-256 verification failed"
  mv -- "$ACTIVE_TMP" "$output"
  ACTIVE_TMP="$(mktemp "${output}.sha256.tmp.XXXXXX")"
  sidecar_tmp="$ACTIVE_TMP"
  printf '%s  %s\n' "$digest" "$(basename "$output")" > "$sidecar_tmp"
  mv -- "$sidecar_tmp" "$output.sha256"
  ACTIVE_TMP=""
  LAST_ARTIFACT="$output"
  LAST_SHA256="$digest"
}

encrypt_database() {
  local output="$1"
  prepare_output "$output"
  docker exec "$DB_CONTAINER" pg_dump -U postgres -Fc -d "$DB_NAME" |
    gpg --homedir "$GPG_HOMEDIR" --batch --yes --trust-model always \
      --recipient "$COSTFLOW_GPG_RECIPIENT" --encrypt --output "$ACTIVE_TMP"
  finish_ciphertext "$output"
}

encrypt_globals() {
  local output="$1"
  prepare_output "$output"
  docker exec "$DB_CONTAINER" pg_dumpall -U postgres --globals-only |
    gpg --homedir "$GPG_HOMEDIR" --batch --yes --trust-model always \
      --recipient "$COSTFLOW_GPG_RECIPIENT" --encrypt --output "$ACTIVE_TMP"
  finish_ciphertext "$output"
}

encrypt_release_files() {
  local output="$1"
  local rollback_manifest="$2"
  [[ -n "$RELEASE_ALLOWLIST" && -f "$RELEASE_ALLOWLIST" ]] || die "release config allowlist is missing"
  [[ -f "$rollback_manifest" ]] || die "release rollback manifest is missing"
  local -a paths=("$rollback_manifest")
  local item
  while IFS= read -r item; do
    [[ -z "$item" || "$item" = \#* ]] && continue
    [[ "$item" = /* && -e "$item" ]] || die "release allowlist entry must be an existing absolute path"
    paths+=("$item")
  done < "$RELEASE_ALLOWLIST"
  [[ "${#paths[@]}" -gt 1 ]] || die "release config allowlist has no usable entry"
  prepare_output "$output"
  tar -cf - -- "${paths[@]}" |
    gpg --homedir "$GPG_HOMEDIR" --batch --yes --trust-model always \
      --recipient "$COSTFLOW_GPG_RECIPIENT" --encrypt --output "$ACTIVE_TMP"
  finish_ciphertext "$output"
}

remote_absent() {
  local object="$1"
  local parent="${object%/*}"
  local name="${object##*/}"
  local found
  found="$(rclone --config "$RCLONE_CONFIG" lsf "$parent" --files-only --max-depth 1 --include "$name")"
  [[ -z "$found" ]] || die "immutable cloud object already exists: $object"
}

upload_and_verify() {
  local local_path="$1"
  local object="$2"
  local expected="$3"
  remote_absent "$object"
  rclone --config "$RCLONE_CONFIG" copyto "$local_path" "$object" --immutable
  local readback
  readback="$(rclone --config "$RCLONE_CONFIG" cat "$object" | sha256sum | awk '{print $1}')"
  [[ "$readback" = "$expected" ]] || die "cloud ciphertext hash readback mismatch: $object"
  local sidecar="$object.sha256"
  remote_absent "$sidecar"
  rclone --config "$RCLONE_CONFIG" copyto "$local_path.sha256" "$sidecar" --immutable
}

publish() {
  local tier="$1"
  local backup_id="$2"
  local local_path="$3"
  local remote="$4"
  local object="$remote/$tier/$backup_id/$(basename "$local_path")"
  upload_and_verify "$local_path" "$object" "$LAST_SHA256"
  LAST_OBJECT="$object"
}

status_component() {
  local local_path="$1"
  local digest="$2"
  local cos_object="$3"
  local onedrive_object="$4"
  [[ -n "$local_path" ]] || {
    printf 'null'
    return
  }
  [[ "$local_path" =~ ^[A-Za-z0-9._:/-]+$ ]] || die "status local path is invalid"
  [[ "$cos_object" =~ ^[A-Za-z0-9._:/-]+$ ]] || die "status COS object is invalid"
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || die "status SHA-256 is invalid"
  if [[ -n "$onedrive_object" ]]; then
    [[ "$onedrive_object" =~ ^[A-Za-z0-9._:/-]+$ ]] || die "status OneDrive object is invalid"
    printf \
      '{"sha256":"%s","encrypted":true,"objects":{"cos":{"object":"%s","hash_readback_verified":true},"onedrive":{"object":"%s","hash_readback_verified":true}}}' \
      "$digest" "$cos_object" "$onedrive_object"
    return
  fi
  printf \
    '{"sha256":"%s","encrypted":true,"objects":{"cos":{"object":"%s","hash_readback_verified":true}}}' \
    "$digest" "$cos_object"
}

write_status() {
  local kind="$1"
  local backup_id="$2"
  local components_json="$3"
  local path="$BACKUP_DIR/status/$kind.latest.json"
  local tmp
  [[ "$kind" =~ ^(hourly|daily|monthly|release)$ ]] || die "status kind is invalid"
  [[ "$backup_id" =~ ^[A-Za-z0-9._-]+$ ]] || die "status backup ID is invalid"
  tmp="$(mktemp "${path}.tmp.XXXXXX")"
  ACTIVE_TMP="$tmp"
  printf \
    '{"schema":"costflow.backup_status.v2","kind":"%s","backup_id":"%s","captured_at":"%s","encrypted":true,"backup_runtime":{"run_as":"root","gpg_recipient_fingerprint":"%s","server_private_key_present":false},"cloud_authority_evidence_sha256":"%s","cloud_authority_signature_sha256":"%s","cloud_authority_signer_fingerprint":"%s","cloud_authority":%s,"components":%s}\n' \
    "$kind" "$backup_id" "$NOW" "${COSTFLOW_GPG_RECIPIENT^^}" \
    "$CLOUD_AUTHORITY_EVIDENCE_SHA256" "$CLOUD_AUTHORITY_SIGNATURE_SHA256" \
    "${COSTFLOW_CLOUD_AUTHORITY_SIGNER^^}" "$CLOUD_AUTHORITY_JSON" \
    "$components_json" > "$tmp"
  mv -- "$tmp" "$path"
  ACTIVE_TMP=""
}

run_hourly() {
  local id="hourly-$NOW"
  local database_artifact database_sha cos_database database_json
  encrypt_database "$BACKUP_DIR/hourly/costflow-$id-database.dump.gpg"
  database_artifact="$LAST_ARTIFACT"
  database_sha="$LAST_SHA256"
  publish hourly "$id" "$database_artifact" "$COS_REMOTE"
  cos_database="$LAST_OBJECT"
  database_json="$(status_component "$database_artifact" "$database_sha" "$cos_database" "")"
  write_status hourly "$id" "{\"database\":$database_json}"
}

run_daily() {
  local id="daily-$NOW"
  local cos_database onedrive_database database_artifact database_sha database_json
  local cos_globals onedrive_globals globals_artifact globals_sha globals_json
  encrypt_database "$BACKUP_DIR/daily/costflow-$id-database.dump.gpg"
  database_artifact="$LAST_ARTIFACT"
  database_sha="$LAST_SHA256"
  publish daily "$id" "$database_artifact" "$COS_REMOTE"
  cos_database="$LAST_OBJECT"
  LAST_SHA256="$database_sha"
  publish daily "$id" "$database_artifact" "$ONEDRIVE_REMOTE"
  onedrive_database="$LAST_OBJECT"
  database_json="$(status_component "$database_artifact" "$database_sha" "$cos_database" "$onedrive_database")"
  encrypt_globals "$BACKUP_DIR/daily/costflow-$id-globals.sql.gpg"
  globals_artifact="$LAST_ARTIFACT"
  globals_sha="$LAST_SHA256"
  publish daily "$id" "$globals_artifact" "$COS_REMOTE"
  cos_globals="$LAST_OBJECT"
  LAST_SHA256="$globals_sha"
  publish daily "$id" "$globals_artifact" "$ONEDRIVE_REMOTE"
  onedrive_globals="$LAST_OBJECT"
  globals_json="$(status_component "$globals_artifact" "$globals_sha" "$cos_globals" "$onedrive_globals")"
  write_status daily "$id" "{\"database\":$database_json,\"globals\":$globals_json}"
  if ! status_covers_period monthly "${DAY:0:6}"; then
    local monthly_id="monthly-$DAY-$NOW"
    local monthly_cos_database monthly_onedrive_database monthly_database_json
    local monthly_cos_globals monthly_onedrive_globals monthly_globals_json
    LAST_SHA256="$database_sha"
    publish monthly "$monthly_id" "$database_artifact" "$COS_REMOTE"
    monthly_cos_database="$LAST_OBJECT"
    LAST_SHA256="$database_sha"
    publish monthly "$monthly_id" "$database_artifact" "$ONEDRIVE_REMOTE"
    monthly_onedrive_database="$LAST_OBJECT"
    monthly_database_json="$(status_component "$database_artifact" "$database_sha" "$monthly_cos_database" "$monthly_onedrive_database")"
    LAST_SHA256="$globals_sha"
    publish monthly "$monthly_id" "$globals_artifact" "$COS_REMOTE"
    monthly_cos_globals="$LAST_OBJECT"
    LAST_SHA256="$globals_sha"
    publish monthly "$monthly_id" "$globals_artifact" "$ONEDRIVE_REMOTE"
    monthly_onedrive_globals="$LAST_OBJECT"
    monthly_globals_json="$(status_component "$globals_artifact" "$globals_sha" "$monthly_cos_globals" "$monthly_onedrive_globals")"
    write_status monthly "$monthly_id" "{\"database\":$monthly_database_json,\"globals\":$monthly_globals_json}"
  fi
}

run_release() {
  local rollback_manifest="$1"
  [[ -n "$rollback_manifest" ]] || die "release mode requires an exact rollback manifest"
  local id="release-$NOW"
  local database_artifact database_sha cos_database onedrive_database database_json
  local globals_artifact globals_sha cos_globals onedrive_globals globals_json
  local config_artifact config_sha cos_config onedrive_config config_json
  encrypt_database "$BACKUP_DIR/release/costflow-$id-database.dump.gpg"
  database_artifact="$LAST_ARTIFACT"
  database_sha="$LAST_SHA256"
  publish release "$id" "$database_artifact" "$COS_REMOTE"
  cos_database="$LAST_OBJECT"
  LAST_SHA256="$database_sha"
  publish release "$id" "$database_artifact" "$ONEDRIVE_REMOTE"
  onedrive_database="$LAST_OBJECT"
  database_json="$(status_component "$database_artifact" "$database_sha" "$cos_database" "$onedrive_database")"
  encrypt_globals "$BACKUP_DIR/release/costflow-$id-globals.sql.gpg"
  globals_artifact="$LAST_ARTIFACT"
  globals_sha="$LAST_SHA256"
  publish release "$id" "$globals_artifact" "$COS_REMOTE"
  cos_globals="$LAST_OBJECT"
  LAST_SHA256="$globals_sha"
  publish release "$id" "$globals_artifact" "$ONEDRIVE_REMOTE"
  onedrive_globals="$LAST_OBJECT"
  globals_json="$(status_component "$globals_artifact" "$globals_sha" "$cos_globals" "$onedrive_globals")"
  encrypt_release_files "$BACKUP_DIR/release/costflow-$id-config-and-rollback.tar.gpg" "$rollback_manifest"
  config_artifact="$LAST_ARTIFACT"
  config_sha="$LAST_SHA256"
  publish release "$id" "$config_artifact" "$COS_REMOTE"
  cos_config="$LAST_OBJECT"
  LAST_SHA256="$config_sha"
  publish release "$id" "$config_artifact" "$ONEDRIVE_REMOTE"
  onedrive_config="$LAST_OBJECT"
  config_json="$(status_component "$config_artifact" "$config_sha" "$cos_config" "$onedrive_config")"
  write_status release "$id" "{\"database\":$database_json,\"globals\":$globals_json,\"config_and_rollback\":$config_json}"
}

case "$MODE" in
  scheduled)
    run_hourly
    if ! status_covers_period daily "$DAY" ||
      ! status_covers_period monthly "${DAY:0:6}"; then
      run_daily
    fi
    ;;
  hourly)
    run_hourly
    ;;
  daily)
    run_daily
    ;;
  release)
    run_release "${2:-}"
    ;;
  *)
    die "mode must be scheduled, hourly, daily, or release"
    ;;
esac

printf 'costflow-backup complete mode=%s backup_id_time=%s\n' "$MODE" "$NOW"
