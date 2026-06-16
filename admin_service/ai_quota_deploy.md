# AI 额度 + 软件内调模型/输入 Key —— 网关重部署 runbook（owner 在 OrcaTerm 执行）

本批给 AI 网关加了三样（都在网关里，配套客户端见软件「账户▾→AI 设置」「用户管理→AI 额度」）：
- **每用户 AI 额度**：每人云端 AI（视觉+对话）的 日/月 调用上限（超管在「用户管理→AI 额度」设）；
- **软件里换模型 / 输入各家 Key**：超管在「账户▾→AI 设置」选供应商/模型、输入 key（只存服务器、打码）；
- **加任何 OpenAI 兼容的新模型**：「AI 设置」里「＋添加供应商」填 代号+接口地址+key 即可。

**部署 = 把网关的 5 个改过的代码文件更新到服务器 + 重建网关容器。** 新增的 3 张表
（`ai_gateway.user_quota / runtime_config / provider_secrets`）在网关重启时**自动建好**，不用单独跑 SQL。
你服务器上的 `.env`（含 key）**不会被动**（更新只覆盖代码文件，保留 .env）。

> 安全不变：key 仍只在服务器 env / 新 `provider_secrets` 表（受限 `ai_gateway` schema，PostgREST 不暴露，
> 客户端够不着）；软件里查 key 只回打码。网关仍零主密钥（只用 anon key 验 token）。

---

## 步骤 1（必做）：更新网关代码 + 重建（一次粘贴搞定）
打开桌面/仓库里的文件 **`ai_quota_gateway_update.txt`**（在 `…/worktrees/ai-quota-config/` 目录下），
把里面**整段**复制，**粘到 OrcaTerm 一次回车**即可。它会：
1. 把更新后的 `app.py / auth.py / config.py / providers.py / store.py` 解压进 `~/supabase/docker/ai_gateway/`
   （覆盖旧代码、**保留 .env**）；
2. `sudo docker compose up -d --build ai-gateway` 重建并重启网关。

**成功标志**：刷出 `(1/2) 网关代码已更新` + 5 个文件名，然后 `(2/2) 网关已重建并重启完成`，没有红色报错。

## 步骤 2（必做，验证）：确认网关活着 + 超管接口通
```bash
curl -k https://124.223.205.189:8443/ai/health
```
期望 `{"ok":true}`。再带你的登录 token 验超管接口（TOKEN = 你登录后的 access_token）：
```bash
curl -k https://124.223.205.189:8443/ai/admin/quota -H "Authorization: Bearer <TOKEN>"
```
- 返回 `{"users":[],"defaults":{"daily":50,"monthly":500,...}}`（200）→ **完全成功**，你的账号被认成超级管理员。
- 返回 `403 / super admin required` → 你的账号还没被认成超管。两个办法之一：①确认你的角色是 super_admin
  （你之前设过 justin=super_admin，一般 OK）；②在 `.env` 里加一行 `ADMIN_USER_IDS=<你的user_id>` 再
  `sudo docker compose up -d ai-gateway` 重启。

## 步骤 3（可选）：改全员默认额度
不改也行（默认每人 **每天 50 次 / 每月 500 次**，只算视觉+对话；翻译走本地不计）。想改默认值，在
`~/supabase/docker/ai_gateway/.env` 加：
```dotenv
USER_DAILY_CALLS=50
USER_MONTHLY_CALLS=500
QUOTA_TASKS=vision,chat
```
改完 `cd ~/supabase/docker && sudo docker compose up -d ai-gateway` 重启生效。**单独给某人调额度**不用动这里
——在软件「用户管理 → AI 额度」里点。

---

## 跑完之后在软件里怎么用
- **超管换模型 / 输入 key**：右上角「账户 ▾ → AI 设置…」（仅超管可见）。
- **给某人设额度**：「账户 ▾ → 用户管理…」选中某人 →「AI 额度…」。
- **加别家模型**：「AI 设置」里「＋ 添加供应商」→ 填 代号（如 `kimi`）+ 接口地址 + key → 把代号填进对应
  任务的「供应商顺序」。

## 备注
- TLS：仍走现有 8443 自签证书（和同步同一套，客户端已信任）；输 key 走这条加密链路，自己信任的网络可用，
  正式证书等域名备案后换。
- 这批没动本地数据库 schema（仍 v25 逻辑），只动了服务器网关；与刚合并的审计批（v26）互不冲突。
