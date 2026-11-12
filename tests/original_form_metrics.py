"""Isolated-test instrumentation, not a production permission or execution path."""
import asyncio
import json
import time
from contextlib import asynccontextmanager


class SourceReadMetrics:
    def __init__(self):
        self.values = {"raw_rows": 0, "raw_bytes": 0, "raw_rows_fenced": 0,
            "max_raw_batch": 0, "compact_proof_scans": 0, "compact_proof_rows": 0,
            "compact_proof_bytes": 0, "compact_proof_scans_fenced": 0,
            "fence_seconds_total": 0.0, "fence_seconds_max": 0.0, "event_loop_lag_max": 0.0}
        self.fences = {}

    def install(self, pool, monkeypatch):
        real_connection = pool.connection
        owner = self

        class Cursor:
            def __init__(self, cur):
                self.cur, self.kind = cur, None
            def __getattr__(self, name):
                return getattr(self.cur, name)
            async def __aenter__(self):
                await self.cur.__aenter__()
                return self
            async def __aexit__(self, *args):
                return await self.cur.__aexit__(*args)
            async def execute(self, sql, params=(), *args, **kwargs):
                result = await self.cur.execute(sql, params, *args, **kwargs)
                text = str(sql).lower()
                if "pg_advisory_xact_lock" in text and params and params[0] == "costflow-dependency:local:gate":
                    owner.fences.setdefault(id(self.cur.connection), time.perf_counter())
                self.kind = None
                if text.lstrip().startswith("select") and "from source_transactions" in text:
                    projection = text.split("from source_transactions", 1)[0]
                    if "fingerprint_input_version::text as input_version" in projection:
                        self.kind = "compact_proof"
                    elif "raw_json" in projection or projection.strip() == "select *":
                        self.kind = "raw"
                return result
            async def fetchall(self):
                rows = await self.cur.fetchall()
                if self.kind is not None:
                    amount = await asyncio.to_thread(lambda: len(json.dumps(rows, ensure_ascii=False, default=str).encode()))
                    fenced = id(self.cur.connection) in owner.fences
                    if self.kind == "raw":
                        owner.values["raw_rows"] += len(rows)
                        owner.values["raw_bytes"] += amount
                        owner.values["raw_rows_fenced"] += len(rows) if fenced else 0
                        owner.values["max_raw_batch"] = max(owner.values["max_raw_batch"], len(rows))
                    else:
                        owner.values["compact_proof_scans"] += 1
                        owner.values["compact_proof_rows"] += len(rows)
                        owner.values["compact_proof_bytes"] += amount
                        owner.values["compact_proof_scans_fenced"] += int(fenced)
                return rows

        class Connection:
            def __init__(self, conn):
                self.conn = conn
            def __getattr__(self, name):
                return getattr(self.conn, name)
            def cursor(self, *args, **kwargs):
                return Cursor(self.conn.cursor(*args, **kwargs))

        @asynccontextmanager
        async def measured_connection():
            conn = None
            try:
                async with real_connection() as conn:
                    yield Connection(conn)
            finally:
                started = owner.fences.pop(id(conn), None)
                if started is not None:
                    duration = time.perf_counter() - started
                    owner.values["fence_seconds_total"] += duration
                    owner.values["fence_seconds_max"] = max(owner.values["fence_seconds_max"], duration)
        monkeypatch.setattr(pool, "connection", measured_connection)

    async def watch(self):
        while True:
            started = time.perf_counter()
            await asyncio.sleep(.01)
            self.values["event_loop_lag_max"] = max(self.values["event_loop_lag_max"],
                                                    time.perf_counter() - started - .01)
