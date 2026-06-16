"""AI 网关入口(FastAPI) —— /ai/translate · /ai/vision · /ai/chat + 鉴权 + 每日限额 + 缓存。

每个请求带 ``Authorization: Bearer <supabase access_token>``:
  · token 失效 → 401(客户端刷新会话重试)
  · 超每日配额 → 429
缓存命中 → 直接返回, 不调供应商、不计配额。key 全在服务器 env, 绝不外泄。
铁律: 模型只读字/组织语言; 求和=总额、配 Cost Code 等算术在客户端做。
"""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel

from . import auth, config, providers, store


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await store.init()  # 首启幂等自建两张表 + 开连接池
    yield
    await store.close()


app = FastAPI(title="CostFlow AI Gateway", lifespan=lifespan)


async def _user(authorization: str) -> str:
    """Bearer token → user_id;无效 401。"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        return await auth.verify(authorization.split(" ", 1)[1])
    except auth.AuthError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e


async def _admin(authorization: str) -> str:
    """Bearer token → **超级管理员** user_id;非超管 403、token 无效 401。给 /ai/admin/* 用。"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        return await auth.verify_admin(authorization.split(" ", 1)[1])
    except auth.AuthError as e:
        msg = str(e)
        code = 403 if "super admin" in msg else 401
        raise HTTPException(status_code=code, detail=msg) from e


async def _enforce_user_quota(user_id: str) -> None:
    """owner 2026-06-16: 每用户「云端 AI 调用」**日/月总次数**闸(扣费**前**判, 超→429)。

    只算 ``config.QUOTA_TASKS``(默认 vision+chat 这些花钱的); 单元格翻译走本地模型、不经网关、不计。
    上限 = 该用户单独设的(``user_quota`` 表) > 全员默认(``config.USER_*_CALL_LIMIT``); 0 = 不限。"""
    d_lim, m_lim = await store.get_user_quota(user_id)
    if d_lim is None:
        d_lim = config.USER_DAILY_CALL_LIMIT
    if m_lim is None:
        m_lim = config.USER_MONTHLY_CALL_LIMIT
    if not d_lim and not m_lim:
        return  # 日月都 0 = 不限, 不必查用量
    day, month = await store.quota_calls(user_id, config.QUOTA_TASKS)
    if d_lim and day >= d_lim:
        raise HTTPException(status_code=429, detail=f"AI 今日额度已用完（{day}/{d_lim} 次）")
    if m_lim and month >= m_lim:
        raise HTTPException(status_code=429, detail=f"AI 本月额度已用完（{month}/{m_lim} 次）")


async def _charge(user_id: str, task: str, units: int) -> None:
    """计入今日用量(原子);超限抛 429。缓存命中的请求不会走到这里(不计费/不占额度)。"""
    # 每用户 日/月 总次数闸(仅云端计费任务); 在「按任务安全网」之上多一层 owner 主控。
    if task in config.QUOTA_TASKS:
        await _enforce_user_quota(user_id)
    limit = config.DAILY_LIMIT.get(task, 0)
    used = await store.bump(user_id, task, units)
    if limit and used > limit:
        raise HTTPException(status_code=429, detail=f"daily {task} quota exceeded ({used}/{limit})")


@app.get("/ai/health")
async def health() -> dict:
    return {"ok": True}


@app.post("/ai/translate")
async def translate(req: Request, authorization: str = Header(default="")) -> dict:
    uid = await _user(authorization)
    body = await req.json()
    text = str(body.get("text") or "").strip()
    target = str(body.get("target") or "zh")
    if not text:
        raise HTTPException(status_code=400, detail="empty text")
    key = store.cache_key("translate", target, text)
    cached = await store.cache_get(key)
    if cached:
        return {**cached, "cached": True}
    await _charge(uid, "translate", len(text))
    try:
        out = await providers.route_translate(text, target)
    except providers.ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    await store.cache_put(key, "translate", out, str(out.get("provider", "")))
    return {**out, "cached": False}


@app.post("/ai/vision")
async def vision(req: Request, authorization: str = Header(default="")) -> dict:
    uid = await _user(authorization)
    body = await req.json()
    img = str(
        body.get("image_base64") or ""
    )  # 客户端传**纯 base64**(无 data: 前缀), 已栅格化的 PNG/JPG
    if not img:
        raise HTTPException(status_code=400, detail="missing image_base64")
    key = store.cache_key("vision", hashlib.sha256(img.encode("utf-8")).hexdigest())
    cached = await store.cache_get(key)
    if cached:
        return {**cached, "cached": True}
    await _charge(uid, "vision", 1)
    try:
        out = await providers.route_vision(img)
    except providers.ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    await store.cache_put(key, "vision", out, ",".join(out.get("providers_used", [])))
    return {**out, "cached": False}


@app.post("/ai/chat")
async def chat(req: Request, authorization: str = Header(default="")) -> dict:
    uid = await _user(authorization)
    body = await req.json()
    messages = body.get("messages") or []
    if not messages:
        raise HTTPException(status_code=400, detail="empty messages")
    await _charge(uid, "chat", 1)
    try:
        return await providers.route_chat(messages)
    except providers.ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.get("/ai/usage")
async def usage(authorization: str = Header(default="")) -> dict:
    """客户端查"今日各任务用了多少 / 上限" + **每用户 日/月 总额度** → 给用户显示剩余。"""
    uid = await _user(authorization)
    d_lim, m_lim = await store.get_user_quota(uid)
    day, month = await store.quota_calls(uid, config.QUOTA_TASKS)
    return {
        "today": await store.usage_today(uid),
        "limits": config.DAILY_LIMIT,
        "quota": {
            "daily_used": day,
            "daily_limit": config.USER_DAILY_CALL_LIMIT if d_lim is None else d_lim,
            "monthly_used": month,
            "monthly_limit": config.USER_MONTHLY_CALL_LIMIT if m_lim is None else m_lim,
            "tasks": list(config.QUOTA_TASKS),
        },
    }


# --------------------------------------------------------------------------- #
# 超级管理员端点(/ai/admin/*) —— owner 2026-06-16: 软件里设额度 / 换模型 / 存 key。
# 全部经 _admin 闸(仅 super_admin); 配额/配置/key 都在受限 ai_gateway schema, 客户端只经此读写,
# 经 PostgREST 根本够不着; key 只存不回明文(查只回打码)。
# --------------------------------------------------------------------------- #
class QuotaBody(BaseModel):
    daily_limit: int | None = None  # NULL=用默认 / 0=不限 / >0=上限
    monthly_limit: int | None = None


class ConfigBody(BaseModel):
    key: str
    value: str


class KeyBody(BaseModel):
    provider: str
    api_key: str


@app.get("/ai/admin/quota")
async def admin_list_quota(authorization: str = Header(default="")) -> dict:
    await _admin(authorization)
    return {
        "users": await store.list_user_quota(),
        "defaults": {
            "daily": config.USER_DAILY_CALL_LIMIT,
            "monthly": config.USER_MONTHLY_CALL_LIMIT,
            "tasks": list(config.QUOTA_TASKS),
        },
    }


@app.get("/ai/admin/quota/{user_id}")
async def admin_get_quota(user_id: str, authorization: str = Header(default="")) -> dict:
    await _admin(authorization)
    d, m = await store.get_user_quota(user_id)
    day, month = await store.quota_calls(user_id, config.QUOTA_TASKS)
    return {
        "user_id": user_id,
        "daily_limit": d,
        "monthly_limit": m,
        "daily_used": day,
        "monthly_used": month,
        "default_daily": config.USER_DAILY_CALL_LIMIT,
        "default_monthly": config.USER_MONTHLY_CALL_LIMIT,
    }


@app.post("/ai/admin/quota/{user_id}")
async def admin_set_quota(
    user_id: str, body: QuotaBody, authorization: str = Header(default="")
) -> dict:
    admin_uid = await _admin(authorization)
    await store.set_user_quota(user_id, body.daily_limit, body.monthly_limit, admin_uid)
    return {"ok": True}


@app.get("/ai/admin/config")
async def admin_get_config(authorization: str = Header(default="")) -> dict:
    await _admin(authorization)
    return {
        "config": await store.get_runtime_config(),
        "env_defaults": {
            "vision_providers": config.VISION_PROVIDERS,
            "chat_providers": config.CHAT_PROVIDERS,
            "translate_providers": config.TRANSLATE_PROVIDERS,
        },
    }


@app.post("/ai/admin/config")
async def admin_set_config(body: ConfigBody, authorization: str = Header(default="")) -> dict:
    admin_uid = await _admin(authorization)
    key = (body.key or "").strip()
    if not key or len(key) > 64:
        raise HTTPException(status_code=400, detail="bad config key")
    await store.set_runtime_config(key, body.value or "", admin_uid)
    return {"ok": True}


@app.get("/ai/admin/keys")
async def admin_key_status(authorization: str = Header(default="")) -> dict:
    """各供应商 key 是否已设 + 打码尾号(**绝不含明文**)。"""
    await _admin(authorization)
    return {"providers": await store.provider_key_status()}


@app.post("/ai/admin/key")
async def admin_set_key(body: KeyBody, authorization: str = Header(default="")) -> dict:
    admin_uid = await _admin(authorization)
    provider = (body.provider or "").strip()
    api_key = (body.api_key or "").strip()
    if not provider or len(provider) > 32 or not api_key:
        raise HTTPException(status_code=400, detail="bad provider or empty key")
    await store.set_provider_key(provider, api_key, admin_uid)
    return {"ok": True}  # 不回 key


@app.get("/ai/admin/usage/{user_id}")
async def admin_usage(user_id: str, authorization: str = Header(default="")) -> dict:
    await _admin(authorization)
    day, month = await store.quota_calls(user_id, config.QUOTA_TASKS)
    return {
        "user_id": user_id,
        "today": await store.usage_today(user_id),
        "daily_used": day,
        "monthly_used": month,
    }
