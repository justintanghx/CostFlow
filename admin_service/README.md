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

构建和启动、生产部署继续受既有门禁约束。源参数化最初只做静态/离线验证；
后续[有界官方源构建与真实 Admin 健康检查](../docs/rehearsal/admin-pypi-diagnosis-20261005/README.md)
已通过。该检查只使用合成配置、无网络运行容器，不资格化完整鉴权或生产部署。
基础镜像 tag 和传递依赖尚未完全固定。

### 已批准云构建中的代理别名诊断

宿主机能解析的本地代理别名，可能不在 Docker bridge 的 DNS/hosts 中。
本次一次只读请求在 `proxy` 的 DNS 阶段返回 `EAI_AGAIN`，尚未到 CONNECT/TLS/HTTP；
pip 的空候选结果不能据此解释为版本不存在或索引403。
只有确认此类普通配置缺口后，才在宿主机用正常解析器解析**既有获批的无凭据代理**，
离线核对 scheme、端口和端点身份，并在本次 build 的代理参数中使用该解析地址。
不改 daemon、DNS/hosts、代理服务或域名授权；已有解析正常时无需此步骤。

基础镜像缺少既有获批 public CA 时，只在私有构建上下文提供该 CA，并用
`PIP_CERT` 保持证书链和主机名验证；不复制私钥。采用零自动重试、有限 timeout 和
verbose 日志，保存脱敏的 DNS/TLS/HTTP 阶段及状态，不输出代理 URL、认证、query
或 token。明确401/403/407或工具/策略拒绝必须停止，不能换源/路由或跳过 TLS。
实际[环境差异 patch](../docs/rehearsal/admin-pypi-diagnosis-20261005/build-environment.patch)
与端点身份摘要可供复核；这不是固定 IP、镜像切换或网络授权操作。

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


## Hash-locked service dependencies

`requirements.txt` is the direct input; `requirements.constraints` retains reviewed
compatible distribution versions; `requirements.lock` is the complete exact closure
with official PyPI distribution SHA256 hashes. `requirements.lock.json` binds both
inputs, the generated lock, generator and intended Linux amd64 / CPython 3.12.15
target. This lock has 21 distributions (20 active on that target), including extras
and conditional platform dependencies. pip itself is not a service dependency.

Regenerate with the existing **uv 0.12.19** from repository root:

```sh
uv --cache-dir /tmp/costflow-service-lock-cache-20261007 pip compile admin_service/requirements.txt --constraint admin_service/requirements.constraints --universal --python-version 3.12.15 --generate-hashes --only-binary :all: --index-url https://pypi.org/simple --no-python-downloads --no-config --output-file admin_service/requirements.lock
```

Review input/constraint changes and refresh this service's manifest hashes explicitly.
The Dockerfile retains its original Python tag, build context and application entry;
installation reads the lock using `--require-hashes --only-binary=:all:`. The existing
ten-service recipe remains responsible for the approved base-image digest adaptation.
Do not add these inputs to the application's exact seven-file `cloud-locks.json`.

Admin's existing 21-distribution inventory (including pip) supplies compatibility
constraints, not hashes. AI's five direct versions match the package names and
Python 3.12.15 in `docs/rehearsal/synthetic-staging-startup-20261005/startup.evidence.json`;
shared transitive constraints are compatible reviewed versions, not a claim that all
AI startup transitive versions were independently recorded. All 29 distinct package/
version hash sets across the locks were checked against official PyPI JSON records.

Generation requested Python 3.12.15, but uv reported that only 3.12.14 was locally
available. Wheel-only metadata resolution performed no dependency source builds.
The target interpreter is still unavailable: target wheel installation and pip check
were **not executed**. Existing Python 3.13.7 was used only for the bounded tests.
No Docker pull/build, full product gate, Business dependency qualification or native
ten-service execution was performed.

The frozen `deployment/server-reference/runtime.reference.json` intentionally remains
unchanged. Both changed Dockerfiles now fail its exact artifact binding with
`artifact_changed`; an older source may already fail other artifacts first. Historical
reference/startup/native receipts and `SDK_UNUSED_SOURCE` are not refreshed or inherited.

Verification: 16 service binding/negative/extras/recipe/reference contracts; 54 existing
Admin security and historical recipe cases. The first combined test attempt completed
the 16 lock cases but stalled at the first Admin TestClient under denied sockets and
was terminated (exit143). The remaining 54 cases passed with only command-scoped
network access (pytest exit0, 1.86 seconds). The locks then received a separate bounded
completion/JUnit check. No application or security implementation changed.
