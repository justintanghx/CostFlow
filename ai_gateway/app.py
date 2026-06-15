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


async def _charge(user_id: str, task: str, units: int) -> None:
    """计入今日用量(原子);超限抛 429。缓存命中的请求不会走到这里。"""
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
    """客户端查"今日各任务用了多少 / 上限" → 给用户显示剩余额度。"""
    uid = await _user(authorization)
    return {"today": await store.usage_today(uid), "limits": config.DAILY_LIMIT}
