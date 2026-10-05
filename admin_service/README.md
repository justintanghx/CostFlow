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

## 非生产镜像构建的依赖源

Dockerfile 的 build-time `PIP_INDEX_URL` 默认是官方
`https://pypi.org/simple`，不再把所有服务器固定到区域镜像。四个直接依赖的
版本和 `requirements.txt` 字节保持不变。构建机必须先有获批的网络策略、
代理和 CA 配置；声明默认地址不代表当前任务已获准访问或允许重试已拒绝的请求。

确需另一已批准的**无凭据**索引时，通过
`docker build --build-arg PIP_INDEX_URL=<approved-public-index> admin_service`
传入。不要把账号、密码、token 放进 URL、ARG、ENV、Dockerfile 或日志；Docker
build args 可能进入 history/provenance。需要认证的源另用已批准 builder 的
secret mount，不能把凭据塞进此参数。这个参数不写入运行容器的 ENV。

已有获批离线包集合可使用 pip 的 `--no-index --find-links=<existing-local-directory>`，
但必须先在构建容器内提供完整、哈希验证且平台匹配的包集合。当前没有选定或验证
Admin/Python3.12 的这种缓存，不宣称存在可立即替代的离线镜像构建路径。不要加
自动镜像切换、extra-index、trusted-host 或跳过 TLS 验证来处理403。

构建和启动、生产部署继续受既有门禁约束。本轮只做静态/离线验证，没有通过
新配置访问 PyPI/Tsinghua、构建镜像或启动 Admin。基础镜像 tag 和传递依赖尚未
完全固定；这次源参数化不改变该资格边界。

官方依据：[pip 索引和离线选项](https://pip.pypa.io/en/stable/cli/pip_install/)、
[Docker build args](https://docs.docker.com/build/building/variables/)、
[build secrets](https://docs.docker.com/build/building/secrets/)。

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

   > 顺便确认 `.env` 里已有 `SERVICE_ROLE_KEY=...`（自建 Supabase 默认就有）。

3. **建注册申请表**（一次性）：打开 Supabase Studio → SQL Editor，把
   `admin_service/schema.sql` 全部内容粘进去 run 一次（建 `cloud_account_requests`
   表，已开 RLS 锁死、只有管理助手能读写）。没装 Studio 也可在服务器上跑：
   ```bash
   docker compose exec -T db psql -U postgres -d postgres < admin_service/schema.sql
   ```

4. **把服务加进 docker-compose.yml**：照 `docker-compose.snippet.yml` 里的
   `admin_service:` 块，粘到 Supabase `docker-compose.yml` 的 `services:` 下。

5. **把路由加进 Kong**：照 `kong-route.snippet.yml`，粘到 `volumes/api/kong.yml`
   的 `services:` 下（让客户端通过现有的 8443 TLS 访问，不用开新端口/新证书）。

6. **从运维机通过受控入口起服务，再重载 Kong**：先在非生产环境构建、
   测试并把不可变镜像预载到服务器，然后按
   `docs/STORAGE_LIFECYCLE_RUNBOOK.md` 准备门禁证据并运行：
   ```bash
   python scripts/phase9_admin_service_hardening.py --apply ...
   docker compose restart kong
   ```

7. **自测**（在服务器上）：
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
