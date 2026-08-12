"""Shared bounded async PostgreSQL connection pool with lease metrics."""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AsyncPostgresPoolMetrics:
    acquire_count: int
    acquire_failure_count: int
    pool_wait_seconds_total: float
    pool_wait_seconds_max: float
    in_use: int
    in_use_max: int
    min_size: int
    max_size: int
    timeout_seconds: float


class _AcquiredConnection:
    def __init__(self, context: Any, connection: Any) -> None:
        self._context = context
        self._connection = connection

    async def __aenter__(self) -> Any:
        return self._connection

    async def __aexit__(self, exc_type, exc, traceback) -> Any:
        return await self._context.__aexit__(exc_type, exc, traceback)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


class AsyncPostgresPool:
    """Own one bounded pool and expose observable, reusable async leases."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 8,
        timeout_seconds: float = 5,
        pool: Any | None = None,
        name: str = "costflow-business-async",
    ) -> None:
        self._dsn = str(dsn or "").strip()
        self._min_size = max(1, int(min_size))
        self._max_size = max(self._min_size, int(max_size))
        self._timeout_seconds = max(0.1, float(timeout_seconds))
        self._pool = pool
        self._name = str(name or "costflow-business-async")
        self._open_lock: asyncio.Lock | None = None
        self._metrics_lock = threading.Lock()
        self._acquire_count = 0
        self._acquire_failure_count = 0
        self._pool_wait_seconds_total = 0.0
        self._pool_wait_seconds_max = 0.0
        self._in_use = 0
        self._in_use_max = 0

    async def _connection_pool(self) -> Any:
        if self._pool is not None:
            return self._pool
        if self._open_lock is None:
            self._open_lock = asyncio.Lock()
        async with self._open_lock:
            if self._pool is None:
                from psycopg.rows import dict_row
                from psycopg_pool import AsyncConnectionPool

                pool = AsyncConnectionPool(
                    conninfo=self._dsn,
                    min_size=self._min_size,
                    max_size=self._max_size,
                    timeout=self._timeout_seconds,
                    kwargs={"row_factory": dict_row},
                    open=False,
                    name=self._name,
                )
                await pool.open(wait=True, timeout=self._timeout_seconds)
                self._pool = pool
        return self._pool

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        started = time.perf_counter()
        acquired = False
        try:
            pool = await self._connection_pool()
            async with pool.connection(timeout=self._timeout_seconds) as connection:
                waited = time.perf_counter() - started
                acquired = True
                self._record_acquire(waited)
                try:
                    yield connection
                finally:
                    self._record_release()
        except Exception:
            if not acquired:
                self._record_acquire_failure(time.perf_counter() - started)
            raise

    @asynccontextmanager
    async def dedicated_connection(self) -> AsyncIterator[Any]:
        """Open one scoped connection for a long-lived PostgreSQL wait."""

        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        connection = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with connection:
            yield connection

    async def acquire(self) -> _AcquiredConnection:
        context = self.connection()
        connection = await context.__aenter__()
        return _AcquiredConnection(context, connection)

    def metrics_snapshot(self) -> AsyncPostgresPoolMetrics:
        with self._metrics_lock:
            return AsyncPostgresPoolMetrics(
                acquire_count=self._acquire_count,
                acquire_failure_count=self._acquire_failure_count,
                pool_wait_seconds_total=self._pool_wait_seconds_total,
                pool_wait_seconds_max=self._pool_wait_seconds_max,
                in_use=self._in_use,
                in_use_max=self._in_use_max,
                min_size=self._min_size,
                max_size=self._max_size,
                timeout_seconds=self._timeout_seconds,
            )

    async def close(self) -> None:
        pool = self._pool
        self._pool = None
        if pool is None:
            return
        result = pool.close()
        if inspect.isawaitable(result):
            await result

    def _record_acquire(self, waited: float) -> None:
        with self._metrics_lock:
            self._acquire_count += 1
            self._pool_wait_seconds_total += waited
            self._pool_wait_seconds_max = max(self._pool_wait_seconds_max, waited)
            self._in_use += 1
            self._in_use_max = max(self._in_use_max, self._in_use)

    def _record_acquire_failure(self, waited: float) -> None:
        with self._metrics_lock:
            self._acquire_failure_count += 1
            self._pool_wait_seconds_total += waited
            self._pool_wait_seconds_max = max(self._pool_wait_seconds_max, waited)

    def _record_release(self) -> None:
        with self._metrics_lock:
            self._in_use = max(0, self._in_use - 1)
