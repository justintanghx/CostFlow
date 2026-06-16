"""存储 —— Postgres(受限角色 ai_gw, 只 ai_gateway schema 两张表)。

· 每用户每日用量: INSERT ... ON CONFLICT DO UPDATE 原子累加(并发安全)。
· 结果缓存: 键=输入指纹, 命中直接返回不调供应商(抗并发 + 省额度)。
首启幂等自建表(登录窗口已 CREATE SCHEMA ai_gateway AUTHORIZATION ai_gw, 故本角色可自建)。
"""

from __future__ import annotations

import hashlib
import time

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from . import config

_pool: AsyncConnectionPool | None = None

_DDL = """
CREATE TABLE IF NOT EXISTS ai_gateway.usage_daily (
    user_id     uuid        NOT NULL,
    usage_date  date        NOT NULL,
    task        text        NOT NULL,
    calls       integer     NOT NULL DEFAULT 0,
    units       bigint      NOT NULL DEFAULT 0,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, usage_date, task)
);
CREATE TABLE IF NOT EXISTS ai_gateway.result_cache (
    cache_key   text        PRIMARY KEY,
    task        text        NOT NULL,
    result      jsonb       NOT NULL,
    provider    text,
    hits        integer     NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    last_hit_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS result_cache_last_hit_idx ON ai_gateway.result_cache (last_hit_at);

-- 每用户额度(owner 2026-06-16): 云端 AI 调用的日/月**总次数**上限, 覆盖全员默认。
-- limit 语义: NULL = 用全员默认(config.USER_*_CALL_LIMIT); 0 = 不限; >0 = 该周期上限。
CREATE TABLE IF NOT EXISTS ai_gateway.user_quota (
    user_id       uuid        PRIMARY KEY,
    daily_limit   integer,
    monthly_limit integer,
    updated_by    text,
    updated_at    timestamptz NOT NULL DEFAULT now()
);
-- 运行时配置(超管软件里改, 网关读它覆盖 env): 供应商优先级 / 各任务模型名 / 视觉对答案开关。
CREATE TABLE IF NOT EXISTS ai_gateway.runtime_config (
    key        text        PRIMARY KEY,
    value      text        NOT NULL,
    updated_by text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- 供应商 API key(超管软件里输, 走 HTTPS 只存这里): **绝不经 PostgREST 暴露(ai_gateway schema
-- 不在 PostgREST 暴露列表)**, 只有网关自身(ai_gw 角色)读得到; 客户端只经网关 super-admin 端点
-- 设/查(查只回打码)。明文存(与 env 同级), 限于受限 schema + 单组织信任模型, 可后续加密。
CREATE TABLE IF NOT EXISTS ai_gateway.provider_secrets (
    provider text        PRIMARY KEY,
    api_key  text        NOT NULL,
    set_by   text,
    set_at   timestamptz NOT NULL DEFAULT now()
);
"""


# 多 worker(uvicorn --workers 2)并发首启会同时跑 _DDL —— Postgres 的 CREATE TABLE IF NOT EXISTS
# 并发建同名表/索引时可能撞("tuple concurrently updated"/duplicate)。用一个固定的事务级 advisory
# 锁串行化: 第一个 worker 建表, 其余等锁后跑到的是幂等 no-op。修掉登录/服务器窗口报的"首启小竞态"。
_DDL_LOCK_KEY = 0x41475744  # 任意固定键("AGWD")


async def init() -> None:
    global _pool
    _pool = AsyncConnectionPool(config.AI_GW_DSN, min_size=1, max_size=8, open=False)
    await _pool.open()
    async with _pool.connection() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(%s)", (_DDL_LOCK_KEY,))
        await con.execute(_DDL)


async def close() -> None:
    if _pool is not None:
        await _pool.close()


def _today() -> str:
    """配额跨天用的当天(Asia/Shanghai = UTC+8, 见 config.TZ_OFFSET_HOURS)。"""
    t = time.gmtime(time.time() + config.TZ_OFFSET_HOURS * 3600)
    return time.strftime("%Y-%m-%d", t)


def cache_key(task: str, *parts: str) -> str:
    """task + 参数/输入 → 指纹。图片传 sha256(bytes), 文本传原文。"""
    h = hashlib.sha256(("|".join([task, *map(str, parts)])).encode("utf-8")).hexdigest()
    return f"{task}:{h}"


async def cache_get(key: str) -> dict | None:
    async with _pool.connection() as con:
        row = await (
            await con.execute(
                "SELECT result FROM ai_gateway.result_cache WHERE cache_key=%s", (key,)
            )
        ).fetchone()
        if row is None:
            return None
        await con.execute(
            "UPDATE ai_gateway.result_cache SET hits=hits+1, last_hit_at=now() WHERE cache_key=%s",
            (key,),
        )
        return row[0]  # jsonb → dict


async def cache_put(key: str, task: str, result: dict, provider: str) -> None:
    async with _pool.connection() as con:
        await con.execute(
            """INSERT INTO ai_gateway.result_cache (cache_key, task, result, provider)
               VALUES (%s, %s, %s, %s) ON CONFLICT (cache_key) DO NOTHING""",
            (key, task, Jsonb(result), provider),
        )


async def bump(user_id: str, task: str, units: int) -> int:
    """今日该任务用量原子 +1次/+units, 返回累加后的 units 合计。"""
    async with _pool.connection() as con:
        row = await (
            await con.execute(
                """INSERT INTO ai_gateway.usage_daily (user_id, usage_date, task, calls, units)
                   VALUES (%s, %s, %s, 1, %s)
                   ON CONFLICT (user_id, usage_date, task)
                   DO UPDATE SET calls = usage_daily.calls + 1,
                                 units = usage_daily.units + EXCLUDED.units,
                                 updated_at = now()
                   RETURNING units""",
                (user_id, _today(), task, int(units)),
            )
        ).fetchone()
        return int(row[0])


async def usage_today(user_id: str) -> dict:
    """某用户今日各任务用量(给客户端"今日还剩多少"显示用)。"""
    async with _pool.connection() as con:
        rows = await (
            await con.execute(
                "SELECT task, calls, units FROM ai_gateway.usage_daily "
                "WHERE user_id=%s AND usage_date=%s",
                (user_id, _today()),
            )
        ).fetchall()
        return {t: {"calls": c, "units": u} for t, c, u in rows}


# ---------------------------------------------------------------------------
# 每用户额度(日/月总次数) —— owner 2026-06-16
# ---------------------------------------------------------------------------


def _month_start() -> str:
    """本月第一天(同样按 TZ_OFFSET_HOURS 跨月), 给"本月累计调用"用。"""
    t = time.gmtime(time.time() + config.TZ_OFFSET_HOURS * 3600)
    return time.strftime("%Y-%m-01", t)


async def quota_calls(user_id: str, tasks: tuple[str, ...]) -> tuple[int, int]:
    """该用户在 ``tasks`` 上的 (今日, 本月) **调用次数**合计 —— 给日/月总额度判定用。
    ``tasks`` 为空 → (0,0)(无可计任务)。"""
    if not tasks:
        return 0, 0
    placeholders = ",".join(["%s"] * len(tasks))
    async with _pool.connection() as con:
        day = await (
            await con.execute(
                f"SELECT COALESCE(SUM(calls),0) FROM ai_gateway.usage_daily "  # noqa: S608 — tasks 来自 config 白名单
                f"WHERE user_id=%s AND usage_date=%s AND task IN ({placeholders})",
                (user_id, _today(), *tasks),
            )
        ).fetchone()
        month = await (
            await con.execute(
                f"SELECT COALESCE(SUM(calls),0) FROM ai_gateway.usage_daily "  # noqa: S608 — 同上
                f"WHERE user_id=%s AND usage_date>=%s AND task IN ({placeholders})",
                (user_id, _month_start(), *tasks),
            )
        ).fetchone()
        return int(day[0]), int(month[0])


async def get_user_quota(user_id: str) -> tuple[int | None, int | None]:
    """该用户的 (日上限, 月上限); 没单独设过 → (None, None)(调用方回退全员默认)。"""
    async with _pool.connection() as con:
        row = await (
            await con.execute(
                "SELECT daily_limit, monthly_limit FROM ai_gateway.user_quota WHERE user_id=%s",
                (user_id,),
            )
        ).fetchone()
        return (None, None) if row is None else (row[0], row[1])


async def set_user_quota(
    user_id: str, daily_limit: int | None, monthly_limit: int | None, updated_by: str
) -> None:
    """超管设某用户的日/月上限(NULL=用默认, 0=不限, >0=上限)。"""
    async with _pool.connection() as con:
        await con.execute(
            """INSERT INTO ai_gateway.user_quota (user_id, daily_limit, monthly_limit, updated_by, updated_at)
               VALUES (%s, %s, %s, %s, now())
               ON CONFLICT (user_id) DO UPDATE
                 SET daily_limit=EXCLUDED.daily_limit, monthly_limit=EXCLUDED.monthly_limit,
                     updated_by=EXCLUDED.updated_by, updated_at=now()""",
            (user_id, daily_limit, monthly_limit, updated_by),
        )


async def list_user_quota() -> list[dict]:
    """所有设过额度的用户(给管理界面列出来)。"""
    async with _pool.connection() as con:
        rows = await (
            await con.execute(
                "SELECT user_id, daily_limit, monthly_limit, updated_by, updated_at "
                "FROM ai_gateway.user_quota"
            )
        ).fetchall()
        return [
            {
                "user_id": str(r[0]),
                "daily_limit": r[1],
                "monthly_limit": r[2],
                "updated_by": r[3],
                "updated_at": r[4].isoformat() if r[4] else "",
            }
            for r in rows
        ]


# ---------------------------------------------------------------------------
# 运行时配置(供应商/模型) + 供应商 key —— 超管软件里改, 网关读
# ---------------------------------------------------------------------------


async def get_runtime_config() -> dict[str, str]:
    """全部运行时配置覆盖项(key→value); 网关据此覆盖 env 的供应商/模型选择。"""
    async with _pool.connection() as con:
        rows = await (
            await con.execute("SELECT key, value FROM ai_gateway.runtime_config")
        ).fetchall()
        return {k: v for k, v in rows}


async def set_runtime_config(key: str, value: str, updated_by: str) -> None:
    async with _pool.connection() as con:
        await con.execute(
            """INSERT INTO ai_gateway.runtime_config (key, value, updated_by, updated_at)
               VALUES (%s, %s, %s, now())
               ON CONFLICT (key) DO UPDATE
                 SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
            (key, value, updated_by),
        )


async def get_provider_key(provider: str) -> str | None:
    """取某供应商的 API key(网关调模型时用); 没设过 → None(回退 env)。**绝不外传**。"""
    async with _pool.connection() as con:
        row = await (
            await con.execute(
                "SELECT api_key FROM ai_gateway.provider_secrets WHERE provider=%s", (provider,)
            )
        ).fetchone()
        return None if row is None else str(row[0])


async def set_provider_key(provider: str, api_key: str, set_by: str) -> None:
    """超管在软件里输入的 key → 只存这里(受限 schema, 不经 PostgREST 暴露)。"""
    async with _pool.connection() as con:
        await con.execute(
            """INSERT INTO ai_gateway.provider_secrets (provider, api_key, set_by, set_at)
               VALUES (%s, %s, %s, now())
               ON CONFLICT (provider) DO UPDATE
                 SET api_key=EXCLUDED.api_key, set_by=EXCLUDED.set_by, set_at=now()""",
            (provider, api_key, set_by),
        )


def _mask(key: str) -> str:
    """打码: 只露后 4 位(给界面显示"已设置 ****1234", 绝不回传明文)。"""
    k = key or ""
    return ("****" + k[-4:]) if len(k) >= 4 else "****"


async def provider_key_status() -> dict[str, str]:
    """各供应商 key 是否已设 + 打码尾号(给界面显示, **不含明文**)。"""
    async with _pool.connection() as con:
        rows = await (
            await con.execute("SELECT provider, api_key FROM ai_gateway.provider_secrets")
        ).fetchall()
        return {p: _mask(k) for p, k in rows}
