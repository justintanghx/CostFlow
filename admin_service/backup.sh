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
# ⚠ 异地副本(owner 负责, 需第二人留一份凭证): 用 rclone/网盘客户端把 /opt/costflow/backups
#   同步到**非腾讯**云盘(防腾讯账号丢/机房故障), 凭证由两人分别保管。本脚本只产本机副本。
set -euo pipefail

BACKUP_DIR="${COSTFLOW_BACKUP_DIR:-/opt/costflow/backups}"
DB_CONTAINER="${COSTFLOW_DB_CONTAINER:-supabase-db}"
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

echo "$(date '+%F %T') backup ok: $FILE ($(du -h "$FILE" | cut -f1))"
