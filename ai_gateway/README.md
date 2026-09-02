# CostFlow AI 网关

服务器端组件:给桌面客户端提供 **单元格翻译 / 小票视觉识别 / AI 对话**,内部多供应商(智谱 GLM-4V、阿里 Qwen-VL、腾讯翻译君、DeepSeek)**自动故障切换 + 缓存 + 按用户每日限额**。所有 AI key 只在服务器环境变量,**永不进客户端**。与桌面 app 完全解耦。

> 铁律:模型只"看图读字 / 组织语言";**金额求和=总额、配 Cost Code 等算术在客户端代码做**(网关不算钱)。

## 接口契约
所有请求带 `Authorization: Bearer <supabase access_token>`;token 失效 → **401**,超配额 → **429**,供应商全挂 → **502**。

| 方法 路径 | 请求体 | 返回 |
|---|---|---|
| `POST /ai/translate` | `{text, target:"zh"\|"en", source?}` | `{translated, provider, cached}` |
| `POST /ai/vision` | `{image_base64, task:"receipt"}`（**纯 base64,客户端先把 PDF 栅格化成 PNG/JPG**) | `{result:{vendor,total,line_items[],by_trade,note}, providers_used[], agreement, cached}` |
| `POST /ai/chat` | `{messages:[...], scope?}` | `{reply, provider}` |
| `GET  /ai/usage` | — | `{today:{task:{calls,units}}, limits}` |
| `GET  /ai/health` | —（无需鉴权) | `{ok:true}` |

## 鉴权(零主密钥)
网关带用户 token 调 `GOTRUE_URL/user`(headers 加 `apikey: <anon_key>`)→ 拿 `id` 即 `user_id`(=JWT `sub`),**不碰 JWT_SECRET、不碰 service_role**。按 token 内存缓存 5 分钟。

## 存储(Postgres,受限角色 `ai_gw`,schema `ai_gateway`)
首启 `store.init()` 幂等自建两张表(你已 `CREATE SCHEMA ai_gateway AUTHORIZATION ai_gw`,故本角色可自建):
- `usage_daily(user_id, usage_date, task, calls, units, ...)` —— 每用户每日用量,`INSERT ON CONFLICT DO UPDATE` 原子累加。配额按 **Asia/Shanghai**(`TZ_OFFSET_HOURS=8`)跨天。
- `result_cache(cache_key, task, result jsonb, provider, hits, ...)` —— 翻译/视觉结果缓存,命中不调供应商、不计配额。

> 配额=**实际打供应商的次数**(缓存命中免费);采用乐观计数,失败/超限会少量多计,≤10 人规模可忽略。

## 部署（统一受控流程）

生产机不接收源码、不构建镜像，也不接受窗口或 shell 手工 apply。先在离线构建环境产生内容寻址的
镜像，再按 [`admin_service/ai_gateway_deploy.md`](../admin_service/ai_gateway_deploy.md) 通过统一存储、
备份、回滚与镜像身份门禁部署。

**1) 环境变量**（provision 时注入，**别写进镜像/compose 明文**，用 root-only env_file 或 secrets）:
```
# AI 供应商 key
ZHIPU_API_KEY=        DASHSCOPE_API_KEY=     DEEPSEEK_API_KEY=
TENCENT_SECRET_ID=    TENCENT_SECRET_KEY=    TENCENT_TMT_REGION=ap-guangzhou
# Supabase 验证
GOTRUE_URL=http://kong:8000/auth/v1   SUPABASE_ANON_KEY=
# 数据库(受限角色)
AI_GW_DSN=postgresql://ai_gw:***@db:5432/postgres?options=-c%20search_path%3Dai_gateway
# 可选:每日限额 / 供应商顺序 / 视觉两家对答案
LIMIT_TRANSLATE=50000  LIMIT_VISION=100  LIMIT_CHAT=200
VISION_PROVIDERS=glm,qwen   CHAT_PROVIDERS=deepseek,glm   TRANSLATE_PROVIDERS=tencent,glm
VISION_CROSS_CHECK=0
```
**2) compose 片段**（只展示所需服务形状；实际值由受控部署交易注入）:
```yaml
  ai-gateway:
    image: ${COSTFLOW_AI_GATEWAY_IMAGE:?immutable image digest is required}
    container_name: ai-gateway
    restart: unless-stopped
    env_file: /etc/costflow/ai-gateway.env
    networks: [default]
    expose: ["8080"]
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
```
`image` 必须是已预加载、校验过的不可变 digest；生产重启只允许 `--no-build --pull never`，
并回读运行容器的精确镜像 ID。

**3) Kong 路由**（作为同一受控部署交易的输入，不单独手工修改）:
```yaml
  - name: ai-gateway
    url: http://ai-gateway:8080
    routes:
      - name: ai-gateway-route
        paths: ["/ai"]
```
客户端即用 `https://<server>:8443/ai/{translate|vision|chat}`(复用现有 TLS,不开新端口)。

## 待对接(timing)
- **TLS 先于真 token**:`/ai/` 承载 token + 小票图,上线前先支起 8443 自签 TLS,客户端 httpx 信任同一张证书。
- **测试**:GoTrue 已在跑 → 建 1 个测试用户发 access_token,即可先验 `/auth/v1/user` 链路 + 两张表,不必干等 Phase 1。
