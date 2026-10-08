#!/usr/bin/env bash
# CostFlow 服务器自动备份 (硬化 D).
#
# 每小时 pg_dump 整个 postgres 库(含 public 业务镜像表 + auth 用户/密码)→ 本机目录,
# hourly 保留 14 天(= 保留半个月, ~336 份 ~118MB), daily(每天首份)保留 60 天。原子写入
# (写完才改名, 防半截文件)。
# Historical hourly database export only: this does not capture globals,
# _supabase/pooler metadata, files, attachments or complete service identities.
# Cloud clients are not recovery authority. See docs/RESTORE_PORTABILITY_PREPARATION.md.
#
# 安装(在服务器, 一次性):
#   sudo install -m 755 backup.sh /opt/costflow/backup.sh
#   sudo mkdir -p /opt/costflow/backups
#   # /etc/cron.d/costflow-backup:  0 * * * * root /opt/costflow/backup.sh >> /opt/costflow/backup.log 2>&1
#
# 恢复(灾难时):
#   gunzip 不需要(-Fc 已是压缩自定义格式); 进容器:
#   cat costflow-YYYYMMDD-HHMMSS.dump | sudo docker exec -i supabase-db \
#       pg_restore -U postgres -d postgres --clean --if-exists --no-owner
#
# 异地副本(2026-06-26 起本脚本自动做): 用 rclone 把 daily 备份 **copy**(只增不删 —— 本机出 bug 也绝
#   不会抹掉异地副本)到 OneDrive(**非腾讯**, 防腾讯账号丢/机房故障)。远程默认 onedrive:costflow-backups,
#   可用 COSTFLOW_RCLONE_REMOTE 覆盖; rclone 没装/没配则**跳过不报错**(只本机副本)。OneDrive 会累积历史
#   (~7MB/天), 满了 owner 手动清旧即可。
set -euo pipefail

# Explicit owner-selected existing destination only. This separate mode never
# calls Docker, discovers credentials, creates keys/remotes, schedules work or
# deletes backups. The legacy cron path below is unchanged and remains partial
# coverage; its plaintext OneDrive copy is not accepted full-recovery evidence.
encrypted_copy() {
  if [ "$#" -ne 6 ]; then
    echo "encrypted_copy_requires_bundle_hash_recipients_config_destination_private_directory" >&2
    return 2
  fi
  local bundle="$1" expected="$2" recipients="$3" config="$4" destination="$5" output_dir="$6"
  local actual size available ciphertext partial ciphertext_hash ciphertext_bytes remote_hash stat_rc
  local variable recipient recipient_count=0
  umask 077
  for variable in ${!RCLONE_@}; do
    echo "inherited_rclone_overrides_forbidden" >&2; return 2
  done
  [[ "$expected" =~ ^[0-9a-f]{64}$ ]] || { echo "bundle_hash_invalid" >&2; return 2; }
  [[ "$destination" =~ ^[a-zA-Z0-9_-]+:[a-zA-Z0-9_./-]+\.age$ ]] \
    && [[ "$destination" != *".."* ]] || { echo "existing_destination_invalid" >&2; return 2; }
  for file in "$bundle" "$recipients" "$config"; do
    [ -f "$file" ] && [ ! -L "$file" ] || { echo "private_input_invalid" >&2; return 2; }
  done
  # Existing native X25519 public recipients only; do not activate plugins,
  # key generation, passphrase prompts or credential-store discovery.
  while IFS= read -r recipient || [ -n "$recipient" ]; do
    case "$recipient" in
      ''|'#'*) continue ;;
    esac
    [[ "$recipient" =~ ^age1[0-9a-z]{58}$ ]] \
      || { echo "existing_native_recipients_required" >&2; return 2; }
    recipient_count=$((recipient_count + 1))
  done < "$recipients"
  [ "$recipient_count" -gt 0 ] || { echo "existing_native_recipients_required" >&2; return 2; }
  [ -d "$output_dir" ] && [ ! -L "$output_dir" ] \
    && [ "$(stat -c '%a' "$output_dir")" = "700" ] \
    || { echo "private_output_directory_requires_existing_mode_700" >&2; return 2; }
  case "$(stat -c '%a' "$config")" in
    400|600) ;;
    *) echo "private_transfer_config_permissions_invalid" >&2; return 2 ;;
  esac
  size="$(stat -c '%s' "$bundle")"
  [ "$size" -gt 0 ] && [ "$size" -le 1073741824 ] \
    || { echo "bundle_exceeds_one_gib_budget" >&2; return 2; }
  actual="$(sha256sum -- "$bundle")"; actual="${actual%% *}"
  [ "$actual" = "$expected" ] || { echo "bundle_hash_mismatch" >&2; return 2; }
  for executable in age rclone timeout; do
    command -v "$executable" >/dev/null || { echo "existing_transfer_tool_missing" >&2; return 2; }
  done
  available="$(df -B1 --output=avail -- "$output_dir" | tail -n 1 | tr -d ' ')"
  [ "$available" -ge $((size + 3221225472)) ] \
    || { echo "private_transfer_disk_budget_unavailable" >&2; return 2; }
  ciphertext="$output_dir/bundle-$expected.tar.age"
  partial="$ciphertext.partial"
  [ ! -e "$ciphertext" ] && [ ! -L "$ciphertext" ] \
    || { echo "ciphertext_output_exists" >&2; return 2; }
  # noclobber keeps an earlier attempt intact; no automatic cleanup on failure.
  if ! (set -C; timeout --signal=TERM --kill-after=10s 600s age --encrypt \
      --recipients-file "$recipients" "$bundle" > "$partial" 2>/dev/null); then
    echo "bundle_encryption_failed" >&2; return 2
  fi
  # Verify source bytes again before publishing encrypted output.
  actual="$(sha256sum -- "$bundle")"; actual="${actual%% *}"
  [ "$actual" = "$expected" ] || { echo "bundle_changed_during_encryption" >&2; return 2; }
  [ "$(head -c 22 -- "$partial")" = 'age-encryption.org/v1' ] \
    || { echo "encrypted_output_format_invalid" >&2; return 2; }
  # Hard-link publication is atomic and fails if another attempt won the name.
  ln -- "$partial" "$ciphertext" || { echo "ciphertext_publication_failed" >&2; return 2; }
  ciphertext_hash="$(sha256sum -- "$ciphertext")"; ciphertext_hash="${ciphertext_hash%% *}"
  ciphertext_bytes="$(stat -c '%s' "$ciphertext")"
  # copyto --immutable alone did overwrite with the retained rclone version.
  # Reject any existing object; only its documented missing-path exit 3 permits
  # the copy. Single-flight operation is an owner prerequisite, not an atomic
  # cloud object-lock claim. ignore-existing can skip a raced-in object and exit
  # zero; error-on-no-transfer must reject that outcome even if its bytes match.
  if timeout --signal=TERM --kill-after=10s 60s rclone --config "$config" \
      lsjson "$destination" --stat --retries 1 --low-level-retries 1 \
      --contimeout 15s --timeout 30s >/dev/null 2>&1; then
    echo "encrypted_private_destination_exists" >&2; return 2
  else
    stat_rc=$?
    [ "$stat_rc" -eq 3 ] || { echo "encrypted_private_destination_unverified" >&2; return 2; }
  fi
  if ! timeout --signal=TERM --kill-after=10s 600s rclone --config "$config" \
      copyto "$ciphertext" "$destination" --immutable --ignore-existing --error-on-no-transfer --no-traverse \
      --checksum --transfers 1 --checkers 1 --retries 1 --low-level-retries 1 \
      --contimeout 15s --timeout 60s >/dev/null 2>&1; then
    echo "encrypted_private_transfer_failed" >&2; return 2
  fi
  if ! remote_hash="$(timeout --signal=TERM --kill-after=10s 600s rclone --config "$config" \
      cat "$destination" --head "$((ciphertext_bytes + 1))" --retries 1 --low-level-retries 1 \
      --contimeout 15s --timeout 60s 2>/dev/null | sha256sum)"; then
    echo "encrypted_private_readback_failed" >&2; return 2
  fi
  remote_hash="${remote_hash%% *}"
  [ "$remote_hash" = "$ciphertext_hash" ] \
    || { echo "encrypted_private_readback_mismatch" >&2; return 2; }
  printf '{"ciphertext_sha256":"%s","ciphertext_bytes":%s,"readback_verified":true,"retention_verified":false}\n' \
    "$ciphertext_hash" "$ciphertext_bytes"
}

if [ "${1:-}" = "--encrypted-copy" ]; then
  shift
  encrypted_copy "$@"
  exit $?
fi
if [ "$#" -ne 0 ]; then
  echo "unknown_backup_operation" >&2
  exit 2
fi

BACKUP_DIR="${COSTFLOW_BACKUP_DIR:-/opt/costflow/backups}"
DB_CONTAINER="${COSTFLOW_DB_CONTAINER:-supabase-db}"
RCLONE_REMOTE="${COSTFLOW_RCLONE_REMOTE:-onedrive:costflow-backups}"
# ★cron 以 root 跑, root 的 ~/.config/rclone/rclone.conf 没有 onedrive 远程(远程是 owner
# 用自己的登录用户配的)。COSTFLOW_RCLONE_CONFIG 指向那份真正含 onedrive 的配置文件
# (用 `rclone config file` 查路径), 下面会以 `--config` 传给 rclone。空 = 用 rclone 默认查找。
RCLONE_CONFIG_FILE="${COSTFLOW_RCLONE_CONFIG:-}"
HOURLY_DIR="$BACKUP_DIR/hourly"
DAILY_DIR="$BACKUP_DIR/daily"
mkdir -p "$HOURLY_DIR" "$DAILY_DIR"

TS="$(date +%Y%m%d-%H%M%S)"
FILE="$HOURLY_DIR/costflow-$TS.dump"

# -Fc 自定义压缩格式; -d postgres = 整库(public 业务表 + auth 用户)。写到 .tmp 再原子改名。
docker exec "$DB_CONTAINER" pg_dump -U postgres -Fc -d postgres > "$FILE.tmp"
mv "$FILE.tmp" "$FILE"

# 每天首份(00 点那个小时)额外留一份到 daily/。
if [ "$(date +%H)" = "00" ]; then
  cp -f "$FILE" "$DAILY_DIR/costflow-$(date +%Y%m%d).dump"
fi

# 保留窗口: hourly 14 天, daily 60 天。
find "$HOURLY_DIR" -name 'costflow-*.dump' -mtime +14 -delete
find "$DAILY_DIR"  -name 'costflow-*.dump' -mtime +60 -delete

# 异地副本 → OneDrive(rclone copy = 只增不删, 本机出 bug 也不抹异地)。rclone 没装/没配则跳过不报错。
# 含 onedrive 远程的配置在 owner 登录用户家目录, 而 cron 以 root 跑 → 须用 --config 指过去。
if command -v rclone >/dev/null 2>&1; then
  RCLONE_CFG_ARGS=()
  if [ -n "$RCLONE_CONFIG_FILE" ]; then
    RCLONE_CFG_ARGS=(--config "$RCLONE_CONFIG_FILE")
  fi
  if rclone "${RCLONE_CFG_ARGS[@]}" copy "$DAILY_DIR" "$RCLONE_REMOTE/daily" 2>/dev/null; then
    echo "$(date '+%F %T') onedrive 异地副本 ok: $RCLONE_REMOTE/daily"
  else
    echo "$(date '+%F %T') ⚠ onedrive 异地副本失败(查 rclone 配置/网络/OneDrive 授权; root 跑须设 COSTFLOW_RCLONE_CONFIG 指向含 onedrive 的配置文件)"
  fi
else
  echo "$(date '+%F %T') ⚠ rclone 未安装, 跳过异地副本(只有本机备份)"
fi

echo "$(date '+%F %T') backup ok: $FILE ($(du -h "$FILE" | cut -f1))"
