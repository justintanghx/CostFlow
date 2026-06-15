#!/usr/bin/env bash
# CostFlow 服务器自动备份 (硬化 D).
#
# 每 15 分钟 pg_dump 整个 postgres 库(含 public 业务镜像表 + auth 用户/密码)→ 本机目录,
# hourly 目录保留 14 天(= 保留半个月, 约 1344 份), daily(每天首份)保留 60 天。原子写入
# (写完才改名, 防半截文件)。15 分钟粒度 = owner 选的「WAL 秒级」的安全替代(不改 PG 配置/不重启,
# 无 WAL 归档撑爆磁盘风险; 恢复精度 ~15 分钟, 且各机本地也存数据可补)。
#
# 安装(在服务器, 一次性):
#   sudo install -m 755 backup.sh /opt/costflow/backup.sh
#   sudo mkdir -p /opt/costflow/backups
#   # /etc/cron.d/costflow-backup:  */15 * * * * root /opt/costflow/backup.sh >> /opt/costflow/backup.log 2>&1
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
