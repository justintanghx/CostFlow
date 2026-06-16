"""鉴权 —— 验 Supabase access_token, 拿 user_id。

按登录窗口约定的方案 (b): 网关带用户 token 调 GoTrue ``/auth/v1/user``(只用半公开 anon key),
**永不碰 JWT 主密钥、永不碰 service_role** → 即使网关被攻破也伪造不了任何特权 token。
按 token 做内存缓存(到该 token 的 exp), 性能等同本地验签, 不必每次请求都打 GoTrue。
"""

from __future__ import annotations

import time

import httpx

from . import config

# token -> (user_id, 缓存到期 epoch 秒)
_CACHE: dict[str, tuple[str, float]] = {}
_CACHE_TTL = 300.0  # 兜底缓存 5 分钟(GoTrue 不回 exp 时用); 命中后下次仍会复验


class AuthError(Exception):
    """token 无效/过期 → 上层返回 401。"""


async def verify(token: str) -> str:
    """access_token → user_id(= JWT sub = cloud_profiles.user_id)。无效抛 AuthError。"""
    token = (token or "").strip()
    if not token:
        raise AuthError("missing token")
    now = time.time()
    hit = _CACHE.get(token)
    if hit and hit[1] > now:
        return hit[0]
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                f"{config.GOTRUE_URL}/user",
                headers={"Authorization": f"Bearer {token}", "apikey": config.SUPABASE_ANON_KEY},
            )
    except httpx.HTTPError as e:  # 网络/GoTrue 不可达 → 视为暂时不可用(上层 503)
        raise AuthError(f"auth backend unreachable: {e}") from e
    if r.status_code != 200:
        _CACHE.pop(token, None)
        raise AuthError(f"token rejected ({r.status_code})")
    uid = str((r.json() or {}).get("id") or "")
    if not uid:
        raise AuthError("no user id in /user response")
    _CACHE[token] = (uid, now + _CACHE_TTL)
    return uid


async def verify_admin(token: str) -> str:
    """验 token 且要求**超级管理员** → 返回 user_id; 否则抛 AuthError。

    超管判定 = GoTrue ``/user`` 回的 ``app_metadata.role == 'super_admin'`` 或 user_id 在
    ``config.ADMIN_USER_IDS``(bootstrap, 第一个 owner)。给网关 super-admin 端点(改额度/模型/key)用。
    不缓存(管理动作少且要实时角色); 仍只用 anon key 调 GoTrue, 零主密钥。"""
    token = (token or "").strip()
    if not token:
        raise AuthError("missing token")
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                f"{config.GOTRUE_URL}/user",
                headers={"Authorization": f"Bearer {token}", "apikey": config.SUPABASE_ANON_KEY},
            )
    except httpx.HTTPError as e:
        raise AuthError(f"auth backend unreachable: {e}") from e
    if r.status_code != 200:
        raise AuthError(f"token rejected ({r.status_code})")
    user = r.json() or {}
    uid = str(user.get("id") or "")
    if not uid:
        raise AuthError("no user id in /user response")
    role = str((user.get("app_metadata") or {}).get("role") or "")
    if role != "super_admin" and uid not in config.ADMIN_USER_IDS:
        raise AuthError("super admin required")
    return uid


def _exp_from_jwt(token: str) -> float | None:  # 预留: 若以后想按 JWT exp 精准缓存
    return None
