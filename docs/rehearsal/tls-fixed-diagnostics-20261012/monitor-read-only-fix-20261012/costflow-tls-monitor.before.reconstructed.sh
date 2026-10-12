#!/bin/sh
set -eu
STATE_DIR=/var/lib/costflow-tls-monitor
STATUS_FILE="$STATE_DIR/status.json"
STATE_FILE="$STATE_DIR/certificate-set.sha256"
THRESHOLD_SECONDS=2592000
WEB_CERT=/etc/nginx/ssl/costflowx.com/fullchain.pem
API_CERT=/etc/nginx/ssl/api.costflowx.com/fullchain.pem
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
now_epoch=$(date -u +%s)
now_iso=$(date -u +%Y-%m-%dT%H:%M:%SZ)
status=passed
failure=""
inspect_cert() {
    cert_path=$1
    prefix=$2
    if [ ! -r "$cert_path" ]; then
        status=failed
        failure="${prefix}_certificate_missing"
        eval "${prefix}_fp=missing"
        eval "${prefix}_expiry=0"
        return
    fi
    fp=$(openssl x509 -in "$cert_path" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d ':')
    expiry_text=$(openssl x509 -in "$cert_path" -noout -enddate | cut -d= -f2-)
    expiry_epoch=$(date -u -d "$expiry_text" +%s)
    if ! openssl x509 -in "$cert_path" -noout -checkend "$THRESHOLD_SECONDS" >/dev/null; then
        status=failed
        failure="${prefix}_certificate_expires_within_30_days"
    fi
    eval "${prefix}_fp=$fp"
    eval "${prefix}_expiry=$expiry_epoch"
}
inspect_cert "$WEB_CERT" web
inspect_cert "$API_CERT" api
set_sha=$(printf '%s:%s\n' "$web_fp" "$api_fp" | sha256sum | awk '{print $1}')
previous_sha=""
if [ -r "$STATE_FILE" ]; then previous_sha=$(cat "$STATE_FILE"); fi
changed=false
reload_performed=false
if [ -n "$previous_sha" ] && [ "$previous_sha" != "$set_sha" ]; then
    changed=true
    if nginx -t >/dev/null 2>&1; then
        systemctl reload nginx
        reload_performed=true
    else
        status=failed
        failure=nginx_config_test_failed_after_certificate_change
    fi
fi
if [ "$status" = passed ]; then
    printf '%s\n' "$set_sha" > "$STATE_FILE.tmp"
    chmod 600 "$STATE_FILE.tmp"
    mv -f "$STATE_FILE.tmp" "$STATE_FILE"
fi
cat > "$STATUS_FILE.tmp" <<EOF
{
  "schema": "costflow.tls_monitor_status.v1",
  "checked_at": "$now_iso",
  "checked_at_epoch": $now_epoch,
  "status": "$status",
  "threshold_seconds": $THRESHOLD_SECONDS,
  "certificate_set_sha256": "$set_sha",
  "previous_certificate_set_sha256": "$previous_sha",
  "certificate_changed": $changed,
  "nginx_reload_performed": $reload_performed,
  "web_not_after_epoch": $web_expiry,
  "api_not_after_epoch": $api_expiry,
  "failure": "$failure"
}
EOF
chmod 600 "$STATUS_FILE.tmp"
mv -f "$STATUS_FILE.tmp" "$STATUS_FILE"
if [ "$status" != passed ]; then exit 2; fi
