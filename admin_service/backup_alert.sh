#!/usr/bin/env bash
# Deliver a CostFlow backup failure to an external destination. The destination
# URL and optional authentication stay in a root-only curl config file so they
# never appear in process arguments, environment dumps, or script output.
set -Eeuo pipefail

umask 077

die() {
  printf 'costflow-backup-alert: %s\n' "$*" >&2
  exit 2
}

[[ "${EUID}" -eq 0 ]] || die "must run as root"

MODE="${1:-}"
UNIT_NAME="${2:-}"
ALERT_CONFIG="${COSTFLOW_ALERT_CURL_CONFIG:-/etc/costflow/backup-alert.curl.conf}"
DESTINATION_ID="${COSTFLOW_ALERT_DESTINATION_ID:-}"
ALERT_PROVIDER="${COSTFLOW_ALERT_PROVIDER:-}"
ALERT_STATUS_PATH="${COSTFLOW_ALERT_STATUS_PATH:-/opt/costflow/alerting-status.json}"
ALERT_RECEIPT_DIR="${COSTFLOW_ALERT_RECEIPT_DIR:-/opt/costflow/alert-receipts}"
ALERT_GPG_HOMEDIR="${COSTFLOW_ALERT_GPG_HOMEDIR:-/etc/costflow/alert-gnupg}"
ALERT_RECEIPT_SIGNER="${COSTFLOW_ALERT_RECEIPT_SIGNER:-}"
MAX_SIGNED_ACK_BYTES=262144
MAX_DECRYPTED_ACK_BYTES=65536
declare -a ACTIVE_TMP_PATHS=()
ACK_ACCEPTED_AT=""
ACK_DELIVERY_ID_SHA256=""

cleanup_tmp() {
  local path
  for path in "${ACTIVE_TMP_PATHS[@]}"; do
    [[ -f "$path" ]] && rm -f -- "$path"
  done
}
trap cleanup_tmp EXIT

[[ "$ALERT_CONFIG" = /* ]] || die "alert curl config must be an absolute path"
[[ -f "$ALERT_CONFIG" && ! -L "$ALERT_CONFIG" ]] ||
  die "external alert curl config is missing"
[[ "$(stat -c '%u' "$ALERT_CONFIG")" = "0" ]] || die "alert curl config must be owned by root"
[[ "$(stat -c '%a' "$ALERT_CONFIG")" = "600" ]] || die "alert curl config mode must be 0600"
[[ "$DESTINATION_ID" =~ ^[A-Za-z0-9._:-]{3,96}$ ]] || die "sanitized external alert destination ID is required"
[[ "$ALERT_PROVIDER" =~ ^[A-Za-z0-9._:-]{3,96}$ ]] || die "sanitized external alert provider is required"
[[ "$ALERT_STATUS_PATH" = /* && "$ALERT_RECEIPT_DIR" = /* ]] ||
  die "alert status and receipt paths must be absolute"
[[ "$ALERT_STATUS_PATH" =~ ^/[A-Za-z0-9._/-]+$ && \
  "$ALERT_RECEIPT_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] ||
  die "alert status and receipt paths contain unsafe characters"
[[ -d "$ALERT_GPG_HOMEDIR" ]] || die "alert receipt GPG public-key home is missing"
[[ "$(stat -c '%u' "$ALERT_GPG_HOMEDIR")" = "0" ]] ||
  die "alert receipt GPG public-key home must be owned by root"
[[ "$(stat -c '%a' "$ALERT_GPG_HOMEDIR")" = "700" ]] ||
  die "alert receipt GPG public-key home mode must be 0700"
[[ "$ALERT_RECEIPT_SIGNER" =~ ^[A-Fa-f0-9]{40,64}$ ]] ||
  die "full external alert receipt signer fingerprint is required"
[[ "$(grep -Ec '^[[:space:]]*url[[:space:]]*=' "$ALERT_CONFIG")" = "1" ]] ||
  die "alert curl config must have exactly one URL"
grep -Eq '^[[:space:]]*url[[:space:]]*=[[:space:]]*"?https://' "$ALERT_CONFIG" ||
  die "external alert URL must use HTTPS"
if grep -Evq '^[[:space:]]*($|#|url[[:space:]]*=|header[[:space:]]*=)' "$ALERT_CONFIG"; then
  die "alert curl config may contain only URL and header entries"
fi
if grep -q 'REPLACE_WITH' "$ALERT_CONFIG"; then
  die "alert curl config still contains a placeholder"
fi
command -v curl >/dev/null || die "curl is required for external alerts"
command -v sha256sum >/dev/null || die "sha256sum is required for host identity"
command -v python3 >/dev/null || die "python3 is required for alert status validation"
command -v gpg >/dev/null || die "gpg is required for signed alert acknowledgements"

gpg --homedir "$ALERT_GPG_HOMEDIR" --batch --with-colons --fingerprint \
  --list-keys "$ALERT_RECEIPT_SIGNER" |
  awk -F: -v wanted="${ALERT_RECEIPT_SIGNER^^}" \
    '$1 == "fpr" && toupper($10) == wanted { found = 1 } END { exit !found }' ||
  die "external alert receipt signer public key is not installed"
if gpg --homedir "$ALERT_GPG_HOMEDIR" --batch --with-colons \
  --list-secret-keys 2>/dev/null |
  awk -F: '$1 == "sec" { found = 1 } END { exit !found }'; then
  die "alert receipt keyring must not contain any private key"
fi

TARGET_ID_SHA256="$(printf '%s' "$DESTINATION_ID" | sha256sum | awk '{print $1}')"
[[ "$TARGET_ID_SHA256" =~ ^[a-f0-9]{64}$ ]] || die "alert target identity hash failed"
ALERT_CONFIG_SHA256="$(sha256sum "$ALERT_CONFIG" | awk '{print $1}')"
[[ "$ALERT_CONFIG_SHA256" =~ ^[a-f0-9]{64}$ ]] || die "alert config identity hash failed"

verify_signed_ack() {
  local signed_path="$1"
  local expected_event_id="$2"
  local maximum_age_seconds="$3"
  local ack_tmp status_tmp signed_size decrypted_size
  signed_size="$(stat -c '%s' "$signed_path" 2>/dev/null || printf invalid)"
  [[ -f "$signed_path" && "$signed_size" =~ ^[0-9]+$ ]] ||
    die "signed external alert acknowledgement is unreadable"
  ((signed_size <= MAX_SIGNED_ACK_BYTES)) ||
    die "signed external alert acknowledgement exceeds the size limit"
  ack_tmp="$(mktemp "$ALERT_RECEIPT_DIR/.ack-verify-XXXXXX")"
  status_tmp="$(mktemp "$ALERT_RECEIPT_DIR/.ack-status-XXXXXX")"
  ACTIVE_TMP_PATHS+=("$ack_tmp" "$status_tmp")
  gpg --homedir "$ALERT_GPG_HOMEDIR" --batch --status-fd 3 \
    --decrypt "$signed_path" 3>"$status_tmp" >"$ack_tmp" 2>/dev/null ||
    die "external alert acknowledgement signature verification failed"
  awk -v wanted="${ALERT_RECEIPT_SIGNER^^}" \
    '$1 == "[GNUPG:]" && $2 == "VALIDSIG" && toupper($3) == wanted { found = 1 } END { exit !found }' \
    "$status_tmp" || die "external alert acknowledgement signer is not approved"
  decrypted_size="$(stat -c '%s' "$ack_tmp" 2>/dev/null || printf invalid)"
  [[ "$decrypted_size" =~ ^[0-9]+$ ]] ||
    die "decrypted external alert acknowledgement size is invalid"
  ((decrypted_size <= MAX_DECRYPTED_ACK_BYTES)) ||
    die "decrypted external alert acknowledgement exceeds the size limit"
  local ack_fields
  ack_fields="$(python3 - "$ack_tmp" "$ALERT_PROVIDER" "$TARGET_ID_SHA256" \
    "$expected_event_id" "$maximum_age_seconds" <<'PY'
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
provider = sys.argv[2]
target_hash = sys.argv[3]
event_id = sys.argv[4]
maximum_age = dt.timedelta(seconds=int(sys.argv[5]))
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
    accepted_at = dt.datetime.fromisoformat(
        str(payload.get("accepted_at") or "").replace("Z", "+00:00")
    )
    if accepted_at.tzinfo is None:
        raise ValueError("timezone missing")
    accepted_at = accepted_at.astimezone(dt.timezone.utc)
except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
    raise SystemExit("signed alert acknowledgement is invalid")
delivery_id = str(payload.get("delivery_id") or "")
age = dt.datetime.now(dt.timezone.utc) - accepted_at
if (
    payload.get("schema") != "costflow.external_alert_ack.v1"
    or payload.get("provider") != provider
    or payload.get("target_id_sha256") != target_hash
    or payload.get("event_id") != event_id
    or not re.fullmatch(r"[A-Za-z0-9._:-]{3,200}", delivery_id)
    or age < -dt.timedelta(minutes=5)
    or age > maximum_age
):
    raise SystemExit("signed alert acknowledgement does not bind the requested terminal")
delivery_hash = hashlib.sha256(delivery_id.encode()).hexdigest()
print(f"{accepted_at.isoformat()}|{delivery_hash}")
PY
  )" || die "signed external alert acknowledgement payload is invalid"
  ACK_ACCEPTED_AT="${ack_fields%%|*}"
  ACK_DELIVERY_ID_SHA256="${ack_fields#*|}"
  [[ "$ACK_ACCEPTED_AT" != "$ack_fields" && \
    "$ACK_DELIVERY_ID_SHA256" =~ ^[a-f0-9]{64}$ ]] ||
    die "signed external alert acknowledgement fields are invalid"
  rm -f -- "$ack_tmp" "$status_tmp"
}

case "$MODE" in
  preflight)
    [[ -f "$ALERT_STATUS_PATH" && ! -L "$ALERT_STATUS_PATH" ]] ||
      die "controlled external alert canary is missing"
    [[ "$(stat -c '%u' "$ALERT_STATUS_PATH")" = "0" ]] ||
      die "alert status must be owned by root"
    [[ "$(stat -c '%a' "$ALERT_STATUS_PATH")" = "600" ]] ||
      die "alert status mode must be 0600"
    [[ -d "$ALERT_RECEIPT_DIR" ]] || die "external alert receipt directory is missing"
    [[ "$(stat -c '%u' "$ALERT_RECEIPT_DIR")" = "0" ]] ||
      die "external alert receipt directory must be owned by root"
    [[ "$(stat -c '%a' "$ALERT_RECEIPT_DIR")" = "700" ]] ||
      die "external alert receipt directory mode must be 0700"
    STATUS_FIELDS_TMP="$(mktemp "$ALERT_RECEIPT_DIR/.preflight-status-XXXXXX")"
    ACTIVE_TMP_PATHS+=("$STATUS_FIELDS_TMP")
    if ! python3 - "$ALERT_STATUS_PATH" "$ALERT_PROVIDER" "$TARGET_ID_SHA256" \
      "$ALERT_CONFIG_SHA256" "${ALERT_RECEIPT_SIGNER^^}" "$ALERT_RECEIPT_DIR" \
      >"$STATUS_FIELDS_TMP" <<'PY'; then
import hashlib
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

path = Path(sys.argv[1])
provider = sys.argv[2]
target_hash = sys.argv[3]
config_hash = sys.argv[4]
signer = sys.argv[5]
receipt_dir = Path(sys.argv[6]).resolve()
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
except (OSError, UnicodeError, json.JSONDecodeError) as exc:
    raise SystemExit(type(exc).__name__)
last_test = payload.get("last_test") if isinstance(payload, dict) else None
try:
    delivered_at = datetime.fromisoformat(
        str((last_test or {}).get("delivered_at") or "").replace("Z", "+00:00")
    )
    if delivered_at.tzinfo is None:
        raise ValueError("timezone missing")
    delivered_at = delivered_at.astimezone(UTC)
except ValueError:
    delivered_at = datetime.min.replace(tzinfo=UTC)
age = datetime.now(UTC) - delivered_at
event_id = str((last_test or {}).get("event_id") or "")
receipt_path = Path(str((last_test or {}).get("signed_receipt_path") or ""))
event_hash = hashlib.sha256(event_id.encode()).hexdigest()
if (
    not isinstance(payload, dict)
    or payload.get("schema") != "costflow.external_alert_readback.v1"
    or payload.get("provider") != provider
    or payload.get("target_id_sha256") != target_hash
    or payload.get("curl_config_sha256") != config_hash
    or payload.get("receipt_signer_fingerprint") != signer
    or payload.get("configured") is not True
    or not isinstance(last_test, dict)
    or last_test.get("status") != "accepted"
    or not re.fullmatch(r"[a-f0-9-]{36}", event_id)
    or last_test.get("event_id_sha256") != event_hash
    or not re.fullmatch(r"[a-f0-9]{64}", str(last_test.get("delivery_id_sha256") or ""))
    or not re.fullmatch(r"[a-f0-9]{64}", str(last_test.get("receipt_sha256") or ""))
    or not receipt_path.is_absolute()
    or receipt_path.parent.resolve() != receipt_dir
    or age < -timedelta(minutes=5)
    or age > timedelta(days=31)
):
    raise SystemExit("status mismatch")
print(receipt_path)
print(event_id)
print(delivered_at.isoformat())
print(last_test["delivery_id_sha256"])
print(last_test["receipt_sha256"])
PY
      die "controlled external alert canary status is invalid"
    fi
    mapfile -t STATUS_FIELDS <"$STATUS_FIELDS_TMP"
    [[ "${#STATUS_FIELDS[@]}" = "5" ]] || die "controlled external alert status fields are incomplete"
    RECEIPT_PATH="${STATUS_FIELDS[0]}"
    [[ -f "$RECEIPT_PATH" && ! -L "$RECEIPT_PATH" ]] ||
      die "signed external alert acknowledgement is missing"
    [[ "$(stat -c '%u' "$RECEIPT_PATH")" = "0" ]] ||
      die "signed external alert acknowledgement must be owned by root"
    [[ "$(stat -c '%a' "$RECEIPT_PATH")" = "600" ]] ||
      die "signed external alert acknowledgement mode must be 0600"
    [[ "$(sha256sum "$RECEIPT_PATH" | awk '{print $1}')" = "${STATUS_FIELDS[4]}" ]] ||
      die "signed external alert acknowledgement hash does not match status"
    verify_signed_ack "$RECEIPT_PATH" "${STATUS_FIELDS[1]}" 2678400
    [[ "$ACK_ACCEPTED_AT|$ACK_DELIVERY_ID_SHA256" = \
      "${STATUS_FIELDS[2]}|${STATUS_FIELDS[3]}" ]] ||
      die "signed external alert acknowledgement does not match status"
    exit 0
    ;;
  notify)
    [[ "$UNIT_NAME" =~ ^[A-Za-z0-9_.@:-]+$ ]] || die "failed unit name is invalid"
    ;;
  canary)
    UNIT_NAME="${UNIT_NAME:-costflow-backup.service}"
    [[ "$UNIT_NAME" =~ ^[A-Za-z0-9_.@:-]+$ ]] || die "canary unit name is invalid"
    ;;
  *)
    die "mode must be preflight, notify, or canary"
    ;;
esac

[[ -s /etc/machine-id ]] || die "machine identity is unavailable"
HOST_ID_SHA256="$(sha256sum /etc/machine-id | awk '{print $1}')"
[[ "$HOST_ID_SHA256" =~ ^[a-f0-9]{64}$ ]] || die "machine identity hash failed"
CAPTURED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
EVENT_ID="$(tr -d '\r\n' </proc/sys/kernel/random/uuid)"
[[ "$EVENT_ID" =~ ^[a-f0-9-]{36}$ ]] || die "alert event identity failed"
EVENT="backup_service_failed"
SEVERITY="critical"
if [[ "$MODE" = "canary" ]]; then
  EVENT="backup_alert_canary"
  SEVERITY="info"
fi

PAYLOAD="$(printf \
  '{"schema":"costflow.backup_alert.v1","event":"%s","event_id":"%s","severity":"%s","captured_at":"%s","failed_unit":"%s","destination_id":"%s","host_id_sha256":"%s"}' \
  "$EVENT" "$EVENT_ID" "$SEVERITY" "$CAPTURED_AT" "$UNIT_NAME" "$DESTINATION_ID" "$HOST_ID_SHA256")"

# Do not enable curl verbose/trace output. Suppressing curl's stderr prevents a
# provider from echoing a secret-bearing webhook URL after a transport error.
# HTTP success alone is not a delivery terminal: the provider must return a
# clear-signed acknowledgement from the independently approved receipt key.
STATUS_DIR="$(dirname "$ALERT_STATUS_PATH")"
[[ -d "$STATUS_DIR" && ! -L "$STATUS_DIR" && "$(stat -c '%u' "$STATUS_DIR")" = "0" ]] ||
  die "alert status directory must already exist and be owned by root"
[[ ! -L "$ALERT_RECEIPT_DIR" ]] || die "alert receipt directory must not be a symlink"
install -d -o root -g root -m 0700 -- "$ALERT_RECEIPT_DIR"
RESPONSE_TMP="$(mktemp "$ALERT_RECEIPT_DIR/.${MODE}-${EVENT_ID}.response-XXXXXX")"
ACTIVE_TMP_PATHS+=("$RESPONSE_TMP")
HTTP_STATUS="$(
  printf '%s' "$PAYLOAD" |
    curl -q --config "$ALERT_CONFIG" --fail --silent --max-time 30 \
      --max-filesize "$MAX_SIGNED_ACK_BYTES" \
      --proto '=https' --proto-redir '=https' \
      --request POST --header 'Content-Type: application/json' \
      --data-binary @- --output "$RESPONSE_TMP" --write-out '%{http_code}' 2>/dev/null
)" || die "external alert delivery failed for destination ID $DESTINATION_ID"
[[ "$HTTP_STATUS" =~ ^2[0-9]{2}$ && -s "$RESPONSE_TMP" ]] ||
  die "external alert provider did not return a signed acknowledgement"
verify_signed_ack "$RESPONSE_TMP" "$EVENT_ID" 300
ACCEPTED_AT="$ACK_ACCEPTED_AT"
DELIVERY_ID_SHA256="$ACK_DELIVERY_ID_SHA256"
RECEIPT_PATH="$ALERT_RECEIPT_DIR/${MODE}-${EVENT_ID}.asc"
[[ ! -e "$RECEIPT_PATH" ]] || die "immutable alert receipt path already exists"
chmod 0600 "$RESPONSE_TMP"
mv -- "$RESPONSE_TMP" "$RECEIPT_PATH"
RECEIPT_SHA256="$(sha256sum "$RECEIPT_PATH" | awk '{print $1}')"
EVENT_ID_SHA256="$(printf '%s' "$EVENT_ID" | sha256sum | awk '{print $1}')"
[[ "$RECEIPT_SHA256" =~ ^[a-f0-9]{64}$ && "$EVENT_ID_SHA256" =~ ^[a-f0-9]{64}$ ]] ||
  die "external alert acknowledgement hashing failed"

if [[ "$MODE" = "canary" ]]; then
  STATUS_TMP="$(mktemp "${ALERT_STATUS_PATH}.tmp.XXXXXX")"
  ACTIVE_TMP_PATHS+=("$STATUS_TMP")
  printf \
    '{"schema":"costflow.external_alert_readback.v1","captured_at":"%s","provider":"%s","target_id_sha256":"%s","curl_config_sha256":"%s","receipt_signer_fingerprint":"%s","last_test":{"delivered_at":"%s","event_id":"%s","event_id_sha256":"%s","delivery_id_sha256":"%s","receipt_sha256":"%s","signed_receipt_path":"%s","status":"accepted"},"configured":true}\n' \
    "$CAPTURED_AT" "$ALERT_PROVIDER" "$TARGET_ID_SHA256" "$ALERT_CONFIG_SHA256" \
    "${ALERT_RECEIPT_SIGNER^^}" "$ACCEPTED_AT" "$EVENT_ID" "$EVENT_ID_SHA256" \
    "$DELIVERY_ID_SHA256" "$RECEIPT_SHA256" "$RECEIPT_PATH" >"$STATUS_TMP"
  chmod 0600 "$STATUS_TMP"
  mv -- "$STATUS_TMP" "$ALERT_STATUS_PATH"
fi

printf 'costflow-backup-alert delivered mode=%s destination_id=%s unit=%s\n' \
  "$MODE" "$DESTINATION_ID" "$UNIT_NAME"
