#!/usr/bin/env bash
# CostFlow 异地备份上传 (硬化 D · off-site) — 每天把本机备份镜像到 OneDrive。
#
# 配合 backup.sh(本机每小时 pg_dump): 本脚本每天把 /opt/costflow/backups 上传到 OneDrive,
# 防服务器/腾讯账号整个丢。用 `copy`(只增不删, 安全)+ 按龄清理(只删旧的, 不用 sync 防误删全量)。
#
# === 一次性配置(在服务器, owner 浏览器授权; 已于 2026-06-15 完成) ===
#   sudo apt-get install -y rclone   # 或装最新版(老版 OneDrive client_id 可能失效)
#   rclone config                     # n→onedrive→storage=onedrive→client_id/secret 留空→
#                                     # region 默认 global→advanced n→「用浏览器自动授权?」n(headless)
#   # 向导打印 `rclone authorize "onedrive"` → 在有浏览器的机器(owner Windows, 同版本 rclone)跑该命令
#   # → 登录 OneDrive 同意 → 把令牌 JSON 贴回服务器 config_token>(令牌=OneDrive 临时钥匙, 勿外传)
#   # → config_type=1(OneDrive Personal)→ 选 drive「OneDrive (personal)」→ y → q
#   # ⚠ 大陆服务器拉 rclone 慢: owner 用浏览器下载 zip 再上传到服务器装; OneDrive 查 drive 偶发
#   #   500 generalException(微软临时), 重试即过。
#
# === 安装定时(已完成) ===
#   sudo install -m 755 onedrive-upload.sh /opt/costflow/onedrive-upload.sh
#   # /etc/cron.d/costflow-onedrive:
#   #   30 1 * * * ubuntu /opt/costflow/onedrive-upload.sh >> /home/ubuntu/onedrive-upload.log 2>&1
#
# ⚠ 二人保管(owner 决策#5): 让第二位同事也留一份该 OneDrive 的登录方式, 防 owner 不在时取不回备份。
set -euo pipefail

CFG="${RCLONE_CONFIG:-/home/ubuntu/.config/rclone/rclone.conf}"
REMOTE="${COSTFLOW_ONEDRIVE_REMOTE:-onedrive:CostFlowBackups}"

rclone --config "$CFG" copy /opt/costflow/backups "$REMOTE" --stats-one-line
# 远端按龄清理(只删旧的, 安全; 不用 sync 防本地异常时误删整个异地备份)。
rclone --config "$CFG" delete "$REMOTE/hourly" --min-age 30d 2>/dev/null || true
rclone --config "$CFG" delete "$REMOTE/daily"  --min-age 180d 2>/dev/null || true
echo "$(date '+%F %T') onedrive upload done"
