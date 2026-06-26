#!/usr/bin/env bash
# CostFlow 服务器自动备份 (硬化 D).
#
# 每小时 pg_dump 整个 postgres 库(含 public 业务镜像表 + auth 用户/密码)→ 本机目录,
# hourly 保留 14 天(= 保留半个月, ~336 份 ~118MB), daily(每天首份)保留 60 天。原子写入
# (写完才改名, 防半截文件)。
# 注: owner 在「真 WAL 秒级 vs 更高频备份」中权衡后选**保持每小时**——服务器数据小+变化慢, 且各机
# 本地都存完整数据(服务器丢 1 小时也能从客户端补回), 故 1 小时足够; 真 WAL 的归档撑爆磁盘运维风险
# 不值得。需要更高频时把下面 cron 的 `0` 改 `*/30`(半小时)或 `*/15` 即可, backup.sh 本身无需改。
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
