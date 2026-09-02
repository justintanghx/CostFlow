# CostFlow 管理助手（server-side admin helper）

一个**只在服务器上跑**的小服务。它替管理员做两件需要"总钥匙"的事：

- **建号**（给团队成员开账号）
- **重置别人的密码** / 改角色 / 停用账号
- **审批注册申请**（外人在登录页「注册」提交申请 → 管理员通过即开通）

为什么单独做：建号和重置别人密码需要 Supabase 的总钥匙（`service_role`）。
这把钥匙**绝不能放进桌面软件**（谁都能从 exe 里抠出来），所以放在这个跑在
我们自己服务器上的小服务里，用环境变量保管。

## 它怎么保证安全

- 总钥匙只从环境变量 `SERVICE_ROLE_KEY` 读，永不返回给客户端。
- 每个请求必须带**调用者自己的登录令牌**（`Authorization: Bearer <token>`）。
  服务先拿令牌去 GoTrue 验明身份，只有角色是 `admin` / `super_admin` 的人才放行。
  角色存在 GoTrue 的 `app_metadata.role`（只有总钥匙能写，用户**无法自己提权**）。
  第一个管理员用启动名单 `ADMIN_USER_IDS` 兜底（角色还没写之前也能用）。
- 不碰任何业务数据、不连数据库、不动 `cloud_*` 表 —— 只管账号。

## 生产部署（唯一受支持入口）

生产服务器不接收源码、不构建镜像，也不接受手工修改 `.env`、Compose、Kong、SQL
或直接重启作为正式部署。镜像必须在隔离环境完成构建与验证，并通过另一个明确批准的
离线导入事务预加载。若 `admin_service/schema.sql` 尚未由受控迁移事务执行，本次部署
必须停止；不能用本页命令临时补跑。

正式入口只有 `scripts/phase9_admin_service_hardening.py --apply`。它在首次远端 mutation
之前验证：调用方批准的 storage-gate 文件 SHA-256、双云与恢复门禁、告警回执 signer、
current/rollback 镜像集合和 admin 完整镜像 ID。随后候选配置必须解析到批准镜像；两文件
替换由 `costflow.admin_config_transaction.v2` 持久事务日志保护。日志同时绑定原文件哈希与
原运行容器的 Compose 项目、服务及完整镜像 ID；进程中断后先恢复并回读原运行态，或在
候选态已经完成哈希验证时只完成事务提交。只有候选或原状态形成终态标记后，才精确移除
本事务的备份文件和日志。失败时使用 `--no-deps --no-build --pull never` 恢复并回读
原 Compose 项目和精确镜像 ID。

```bash
python scripts/phase9_admin_service_hardening.py --apply \
  --expected-admin-image-id "$PHASE9_EXPECTED_ADMIN_IMAGE_ID" \
  --production-storage-evidence production-storage-gate.json \
  --expected-production-storage-evidence-sha256 "$PHASE9_EXPECTED_PRODUCTION_STORAGE_EVIDENCE_SHA256" \
  --restore-trust-policy restore-trust-policy.json \
  --expected-cloud-authority-evidence-sha256 "$PHASE9_EXPECTED_CLOUD_AUTHORITY_EVIDENCE_SHA256" \
  --expected-gpg-recipient-fingerprint "$PHASE9_EXPECTED_GPG_RECIPIENT_FINGERPRINT" \
  --expected-cloud-authority-signer-fingerprint "$PHASE9_EXPECTED_CLOUD_AUTHORITY_SIGNER_FINGERPRINT" \
  --expected-alert-receipt-signer-fingerprint "$PHASE9_EXPECTED_ALERT_RECEIPT_SIGNER_FINGERPRINT" \
  --expected-current-image-id "sha256:<each-approved-current-image-id>" \
  --expected-rollback-image-id "sha256:<each-approved-rollback-image-id>" \
  --json-out admin-service-hardening.json
```

任何参数、门禁、候选镜像、运行态、探针或回滚读回失败都必须视为 RED；不要改用手工
Compose 命令绕过。成功后再从桌面软件「账户 ▾ → 用户管理…」验证实际业务入口。

## 客户端怎么找到它

桌面软件内置地址 `https://<服务器>:8443/admin-api`（与 Supabase 同一 TLS 口）。
若以后换域名，改客户端 `costflow/services/cloud.py` 的 `DEFAULT_ADMIN_API_URL` 即可。

## 本地试跑（可选，开发用）

```bash
pip install -r requirements.txt
SUPABASE_URL=http://localhost:8000 SERVICE_ROLE_KEY=<key> \
  ADMIN_USER_IDS=<id> uvicorn app:app --port 8080
```
