"""微基准: 逐列比对 vs 存哈希列比 —— 真实墙钟测, 不猜。

模拟 S2 集中写入闸的"no-op 重导"热路径(重导同一份内容, 闸要判出"没变"跳过)。
两种判法对每行各跑一遍, 测端到端墙钟:
  - col  : SELECT *(读整行含 payload) → 逐列比对(= S2a 现行做法)
  - hash : SELECT content_hash(只读一列) → sha256(传入业务列) → 比两个 64 字符串

两种行形各测:
  - small: 合同型小行(7 个小字段, 无大 blob)
  - blob : 预算快照型(带 ~40KB JSON payload)—— 关键差异点

WAL 模式(与生产一致)。每种组合重复多轮取中位数。输出 ms。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import statistics
import time


def _hash(biz: dict) -> str:
    raw = json.dumps(biz, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def make_db(path: str, n: int, blob_size: int) -> None:
    if os.path.exists(path):
        os.remove(path)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute(
        "CREATE TABLE t(id TEXT PRIMARY KEY, a TEXT, b TEXT, c REAL, d TEXT, e TEXT, "
        "payload TEXT, created_at TEXT, updated_at TEXT, revision INTEGER, "
        "is_deleted INTEGER, content_hash TEXT)"
    )
    rows = []
    blob = "x" * blob_size
    for i in range(n):
        biz = {
            "a": f"name{i}", "b": f"vendor{i}", "c": float(i * 100),
            "d": "03-30-0000", "e": f"remark{i}", "payload": blob, "is_deleted": 0,
        }
        rows.append(
            (f"id{i}", biz["a"], biz["b"], biz["c"], biz["d"], biz["e"], biz["payload"],
             "1.0", "1.0", 1, 0, _hash(biz))
        )
    c.executemany("INSERT INTO t VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    c.commit()
    c.close()


def incoming(n: int, blob_size: int) -> list[dict]:
    blob = "x" * blob_size
    return [
        {"a": f"name{i}", "b": f"vendor{i}", "c": float(i * 100),
         "d": "03-30-0000", "e": f"remark{i}", "payload": blob, "is_deleted": 0}
        for i in range(n)
    ]


def col_gate(conn, items: list[dict]) -> int:
    """SELECT *(读整行) → 逐列比对(= S2a is_noop)。"""
    skipped = 0
    for i, biz in enumerate(items):
        row = conn.execute("SELECT * FROM t WHERE id=?", (f"id{i}",)).fetchone()
        if row is None:
            continue
        # row: id,a,b,c,d,e,payload,created_at,updated_at,revision,is_deleted,content_hash
        if (row[1] == biz["a"] and row[2] == biz["b"] and float(row[3]) == biz["c"]
                and row[4] == biz["d"] and row[5] == biz["e"] and row[6] == biz["payload"]
                and int(row[10]) == biz["is_deleted"]):
            skipped += 1
    return skipped


def hash_gate(conn, items: list[dict]) -> int:
    """SELECT content_hash(只读一列) → sha256(传入) → 比哈希。"""
    skipped = 0
    for i, biz in enumerate(items):
        row = conn.execute("SELECT content_hash FROM t WHERE id=?", (f"id{i}",)).fetchone()
        if row is None:
            continue
        if row[0] == _hash(biz):
            skipped += 1
    return skipped


def time_gate(conn, fn, items, rounds=7) -> float:
    ts = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        n = fn(conn, items)
        ts.append((time.perf_counter() - t0) * 1000.0)
        assert n == len(items), f"应全部判为 no-op, 实 {n}/{len(items)}"
    return statistics.median(ts)


def run(label: str, n: int, blob_size: int) -> None:
    path = f".bench_{label}.db"
    make_db(path, n, blob_size)
    items = incoming(n, blob_size)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    # 预热(让页进缓存, 公平比 CPU/比较成本而非首读冷盘)。
    col_gate(conn, items)
    hash_gate(conn, items)
    col_ms = time_gate(conn, col_gate, items)
    hash_ms = time_gate(conn, hash_gate, items)
    conn.close()
    per_col = col_ms / n * 1000.0  # 微秒/行
    per_hash = hash_ms / n * 1000.0
    print(
        f"[{label}] n={n} blob={blob_size}B | "
        f"col={col_ms:.2f}ms ({per_col:.1f}us/行)  "
        f"hash={hash_ms:.2f}ms ({per_hash:.1f}us/行)  "
        f"| col/hash={col_ms / hash_ms:.2f}x"
    )
    os.remove(path)
    for ext in ("-wal", "-shm"):
        if os.path.exists(path + ext):
            os.remove(path + ext)


if __name__ == "__main__":
    print("# 逐列比对(col) vs 存哈希列比(hash) —— no-op 重导热路径墙钟, 中位数 of 7 轮(已预热)")
    run("small", 1000, 0)       # 合同型小行 1000 条
    run("small", 5000, 0)       # 更大批量
    run("blob40k", 300, 40_000)  # 预算快照型 40KB blob × 300 条
    run("blob200k", 100, 200_000)  # 更大 blob
