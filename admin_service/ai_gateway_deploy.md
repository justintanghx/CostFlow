# AI 网关 —— 服务器部署 runbook（由「登录/服务器」窗口准备，owner 在 OrcaTerm 执行）

网关应用代码 = `ai_gateway/`（在 clever-hermann 窗口该分支；其 `README.md` 有完整接口契约）。
本文件是**服务器侧部署步骤**：受限 DB 角色 → 环境变量 → 容器 → Kong 路由 → 验证。

> 安全审已过：网关零主密钥（只用 anon key 调 GoTrue `/user`，不碰 JWT_SECRET / service_role）；
> AI key 只在服务器 env；DB 用受限角色 `ai_gw`，碰不到 public 财务表。

owner 的安排（2026-06-16 更新）：**单元格翻译改走本地 Hy-MT2 模型（另一窗口/客户端做），不经网关**，
所以网关**不再需要腾讯**。网关只管两样：**读小票=智谱 GLM-4V**；**AI 对话=DeepSeek 主·智谱兜底**。
owner 现有 key：**智谱 GLM、DeepSeek**（阿里没有；翻译本地化后腾讯也去掉）。

---

## 前置：先备份（动 compose / kong 前必做）
```bash
sudo cp -a /opt/<你的supabase目录> /opt/supabase.bak.$(date +%F_%H%M%S)   # 路径按实际
# 或至少备份将要改的两个文件: docker-compose.yml 和 kong 声明式配置(kong.yml/.yaml)
```

## 步骤 1 — 建受限 DB 角色 + schema
先把 `admin_service/ai_gateway_role.sql` 里的 `CHANGE_ME_STRONG_PASSWORD` 改成一个**强密码**（记下，步骤 2 要用同一个），然后：
```bash
sudo docker exec -i supabase-db psql -U postgres -d postgres -f - < ai_gateway_role.sql
```
应看到 `OK 已建角色 ai_gw`。验证（两个都应为 `f`）：
```bash
sudo docker exec -i supabase-db psql -U postgres -d postgres -c \
 "select has_schema_privilege('ai_gw','public','CREATE'), has_table_privilege('ai_gw','public.cloud_project_master','SELECT');"
```

## 步骤 2 — 写 env_file（含密钥，**绝不进镜像/git/明文聊天**）
在服务器上 `ai_gateway/.env`（与网关同目录），内容（尖括号换成真值）：
```dotenv
# Supabase 验证(零主密钥)
GOTRUE_URL=http://kong:8000/auth/v1
SUPABASE_ANON_KEY=<服务器现有 anon key，与客户端同一把>

# 受限数据库(密码 = 步骤1里设的同一个强密码)
AI_GW_DSN=postgresql://ai_gw:<同一个强密码>@db:5432/postgres?options=-c%20search_path%3Dai_gateway

# AI 供应商 key(网关只用智谱+deepseek; 翻译走本地 Hy-MT2 不经网关, 故无腾讯/阿里)
ZHIPU_API_KEY=<智谱 key>
DEEPSEEK_API_KEY=<deepseek key>

# 供应商路由
TRANSLATE_PROVIDERS=glm           # 翻译已本地化(Hy-MT2)不经网关; 留 glm 仅作兜底, 一般不触发
VISION_PROVIDERS=glm              # 读小票: 智谱 GLM-4V
CHAT_PROVIDERS=deepseek,glm       # 对话: deepseek主、智谱兜底
VISION_CROSS_CHECK=0

# 每用户每日限额(0=不限)
LIMIT_TRANSLATE=50000
LIMIT_VISION=100
LIMIT_CHAT=200
TZ_OFFSET_HOURS=8
```
```bash
chmod 600 ai_gateway/.env    # 只 root 可读
```

## 步骤 3 — 把网关代码放到服务器（base64 包，跟当初部署 admin_service 同一路子）
服务器 Supabase 在 `~/supabase/docker/`；网关代码要落到 `~/supabase/docker/ai_gateway/`（与
`docker-compose.yml` 同级，供 `build: ./ai_gateway`）。打开桌面文件
**`ai_gateway_step3_上传到服务器.txt`**，把里面【整段】复制，**粘到 OrcaTerm 一次**即可（它内含
base64 打包的网关代码，自动解压）。粘完应看到「解压完成」+ 列出 app.py / providers.py 等 9 个文件。

## 步骤 4 — compose 加一个服务（追加，不动现有服务）
在 Supabase 的 `docker-compose.yml` 的 `services:` 下追加：
```yaml
  ai-gateway:
    build: ./ai_gateway
    container_name: ai-gateway
    restart: unless-stopped
    env_file: ./ai_gateway/.env
    networks: [default]          # 与 db/kong 同网络，才能解析 db:5432 / kong:8000
    expose: ["8080"]
```
> 若你的 compose 里 Supabase 服务在某个具名 network（不是 default），把 `networks: [default]` 换成那个名字。

## 步骤 5 — Kong 加一条路由 `/ai`
在 Kong 声明式配置（kong.yml/.yaml）的 `services:` 下追加（改前已备份）：
```yaml
  - name: ai-gateway
    url: http://ai-gateway:8080
    routes:
      - name: ai-gateway-route
        strip_path: false      # ★必须 false: 网关路由本就是 /ai/* 前缀; Kong 默认 strip_path=true
        paths: ["/ai"]         #   会把 /ai 砍掉只转 /health → 网关 404。false=原样转 /ai/health。
```

## 步骤 6 — 起服务 + 验证
```bash
sudo docker compose up -d --build ai-gateway        # 只起/重建网关，不动别的
sudo docker compose restart kong                    # 让 kong 重载声明式路由(按你的 kong 加载方式)
curl -k https://124.223.205.189:8443/ai/health      # 期望 {"ok":true}
```
带 token 验配额链路（TOKEN = 任一登录用户的 access_token）：
```bash
curl -k https://124.223.205.189:8443/ai/usage -H "Authorization: Bearer <TOKEN>"
```
首次起会自建 `ai_gateway.usage_daily` + `result_cache` 两表，可在 db 里 `\dt ai_gateway.*` 看到。

## TLS
`/ai/` 承载 token + 小票图，走的是现有 8443 自签 TLS（和你同步用的同一套，客户端 httpx 已信任）。
真证书等域名备案后再换，与本部署解耦。

## 客户端接入（另一窗口/后续）
桌面端调 `https://124.223.205.189:8443/ai/{translate|vision|chat}`，带 `Authorization: Bearer <supabase token>`。
客户端代码在 clever-hermann 窗口对接；本窗口只负责服务器把网关跑起来。
