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
