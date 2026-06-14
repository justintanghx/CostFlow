# CostFlow 管理助手（server-side admin helper）

一个**只在服务器上跑**的小服务。它替管理员做两件需要"总钥匙"的事：

- **建号**（给团队成员开账号）
- **重置别人的密码** / 改角色 / 停用账号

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

## 部署（一次 OrcaTerm 会话，约 10 分钟）

> 下面命令在服务器上跑（OrcaTerm）。`<...>` 处按提示替换。把 `app.py` 等四个文件
> （本文件夹）上传到服务器 Supabase 项目目录下的 `admin_service/`。

1. **拿到第一个管理员的 user id**（justin）。建账号那次已经打印过；若忘了：
   ```bash
   curl -s "http://localhost:8000/auth/v1/admin/users" \
     -H "apikey: $SERVICE_ROLE_KEY" -H "Authorization: Bearer $SERVICE_ROLE_KEY" \
     | python3 -c "import sys,json;[print(u['id'],u['email']) for u in json.load(sys.stdin)['users']]"
   ```
   找到 `justin@costflow.local` 对应的 id。

2. **把 id 写进 .env**（Supabase 项目根的 `.env`），新增一行：
   ```
   ADMIN_USER_IDS=<justin的user_id>
   ```

3. **把服务加进 docker-compose.yml**：照 `docker-compose.snippet.yml` 里的
   `admin_service:` 块，粘到 Supabase `docker-compose.yml` 的 `services:` 下。

4. **把路由加进 Kong**：照 `kong-route.snippet.yml`，粘到 `volumes/api/kong.yml`
   的 `services:` 下（让客户端通过现有的 8443 TLS 访问，不用开新端口/新证书）。

5. **起服务 + 重载 Kong**：
   ```bash
   docker compose up -d --build admin_service
   docker compose restart kong
   ```

6. **自测**（在服务器上）：
   ```bash
   curl -sk https://localhost:8443/admin-api/health      # → {"ok":true,"configured":true}
   ```

部署完成后，桌面软件「账户 ▾ → 用户管理…」即可建号 / 重置密码 / 改角色。

## 客户端怎么找到它

桌面软件内置地址 `https://<服务器>:8443/admin-api`（与 Supabase 同一 TLS 口）。
若以后换域名，改客户端 `costflow/services/cloud.py` 的 `DEFAULT_ADMIN_API_URL` 即可。

## 本地试跑（可选，开发用）

```bash
pip install -r requirements.txt
SUPABASE_URL=http://localhost:8000 SERVICE_ROLE_KEY=<key> \
  ADMIN_USER_IDS=<id> uvicorn app:app --port 8080
```
