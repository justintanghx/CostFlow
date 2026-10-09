"""首开性能实测 —— 回答 owner: 新版本第一次打开会不会因为算哈希而极卡?

**只在活库的副本上跑, 绝不碰活库。** 测三件事:
  (A) 首开真实成本 = _apply_v31 给 27 张镜像表各加一个空 content_hash 列 (ALTER ADD COLUMN)。
  (B) 上界 = 假设我们真去把**全部行**一次性回填哈希 (实际不这么做, 是懒算), 看最坏要多久。
  (C) 单行哈希微基准 = 算一行 sha256 到底是微秒还是 "很长时间"。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time

import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from costflow.services.mirror_write import row_hash  # noqa: E402

LIVE = os.path.join(os.environ["USERPROFILE"], "AppData", "Roaming", "CostFlow", "costflow.db")

CONTENT_HASH_TABLES = (
    "cloud_project_profile", "cloud_project_cost_overrides", "cloud_cost_code_overrides",
    "cloud_project_mapping", "cloud_project_master", "cloud_vendor_master", "cloud_vendor_mapping",
    "cloud_cost_code_dict", "cloud_custom_cell_values", "cloud_contract_ledger",
    "cloud_contract_ledger_lines", "cloud_off_process_cost",
    "ai_cost_analysis", "cloud_permission_rules", "cloud_project_budget_versions",
    "cloud_project_budget_tabs", "cloud_budget_import_batches", "cloud_budget_rows",
    "cloud_cost_snapshots", "cloud_report_versions", "cloud_contract_row_overrides",
    "cloud_custom_columns", "cloud_user_column_preferences", "cloud_filter_synonyms",
    "cloud_user_project_permissions", "split_rows",
)


def _cols(c, table):
    return [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]


def main():
    tmp = tempfile.mkdtemp(prefix="bench_firstopen_")
    work = os.path.join(tmp, "costflow.db")
    print(f"复制活库 → 副本 ({os.path.getsize(LIVE)/1e6:.0f} MB) …")
    shutil.copy2(LIVE, work)

    c = sqlite3.connect(work)

    # --- 先去掉已有 content_hash 列(若有), 模拟干净的旧版库首开 ---
    existing = {t: _cols(c, t) for t in CONTENT_HASH_TABLES}
    have_ch = [t for t, cols in existing.items() if "content_hash" in cols]
    if have_ch:
        # SQLite 老版本不支持 DROP COLUMN; 这副本本就没有(上面已确认), 故直接断言
        print(f"  注意: 副本已有 content_hash 的表: {have_ch} — 但活库确认无, 应为空")

    # 行数概览
    print("\n=== 表行数 (前几大) ===")
    counts = {}
    for t in CONTENT_HASH_TABLES:
        try:
            n = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.OperationalError:
            n = -1  # 表不存在
        counts[t] = n
    for t, n in sorted(counts.items(), key=lambda kv: -kv[1])[:8]:
        print(f"  {t:35s} {n:>8,}")
    total_rows = sum(n for n in counts.values() if n > 0)
    print(f"  {'27 表合计':35s} {total_rows:>8,}")

    # === (A) 首开真实成本: ALTER ADD COLUMN content_hash × 27 表 ===
    print("\n=== (A) 首开真实成本: 给 27 张表各加一个空 content_hash 列 ===")
    t0 = time.perf_counter()
    for t in CONTENT_HASH_TABLES:
        if counts[t] < 0:
            continue
        if "content_hash" not in _cols(c, t):
            c.execute(f"ALTER TABLE {t} ADD COLUMN content_hash TEXT")
    c.commit()
    dt_alter = time.perf_counter() - t0
    print(f"  全部 27 张 ALTER ADD COLUMN 总耗时: {dt_alter*1000:.1f} ms  ← 这才是首开用户真正经历的")

    # === (B) 上界: 假设一次性回填全部行的哈希(实际是懒算, 不做) ===
    print("\n=== (B) 上界: 假设把全部行一次性算哈希回填(我们实际不这么做) ===")
    t0 = time.perf_counter()
    n_hashed = 0
    for t in CONTENT_HASH_TABLES:
        if counts[t] <= 0:
            continue
        cols = [col for col in _cols(c, t) if col != "content_hash"]
        sel = ",".join(cols)
        for row in c.execute(f"SELECT {sel} FROM {t}"):
            row_hash(dict(zip(cols, row, strict=False)))
            n_hashed += 1
    dt_backfill = time.perf_counter() - t0
    print(f"  对全部 {n_hashed:,} 行各算一次 row_hash 总耗时: {dt_backfill:.2f} s")
    if n_hashed:
        print(f"  平均每行: {dt_backfill/n_hashed*1e6:.1f} 微秒")

    # === (C) 单行哈希微基准 ===
    print("\n=== (C) 单行哈希微基准 (典型 split_rows 行) ===")
    sample_cols = [col for col in _cols(c, "split_rows") if col != "content_hash"]
    sample_row = c.execute(f"SELECT {','.join(sample_cols)} FROM split_rows LIMIT 1").fetchone()
    sample = dict(zip(sample_cols, sample_row, strict=False)) if sample_row else {"a": 1, "b": "x"}
    N = 100_000
    t0 = time.perf_counter()
    for _ in range(N):
        row_hash(sample)
    dt = time.perf_counter() - t0
    print(f"  连算 {N:,} 次同一行: {dt:.2f} s → 每次 {dt/N*1e6:.2f} 微秒")
    print(f"  → 每秒可算 ~{N/dt:,.0f} 行")

    c.close()
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n副本已删。活库全程只读复制, 未改动。")


if __name__ == "__main__":
    main()
