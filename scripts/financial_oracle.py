"""财务/数据 oracle —— 同步重做的字节级安全网。

用法:
    python scripts/financial_oracle.py <db_path> [--mode financial|full] [--json out.json]

对每张表，把"业务列"按主键(或 rowid)排序 → 规范 JSON → 单表 md5，再汇总成一个总指纹。
改造前后各跑一次，**任意财务表指纹变了 = 红线被破，立即回滚**。

- mode=financial(默认): 排除会合法变动的同步元数据列(updated_at/revision/created_at/
  deleted_at/content_hash/imported_at)，只指纹"真实业务内容(含金额)"。证明"数字没动"。
- mode=full: 只排除 content_hash，连 updated_at/revision 都纳入。证明"连时间章都没被无谓重盖"
  (用于验证 gated_upsert: no-op 写入后 full 指纹也必须不变)。

只读打开 DB(mode=ro)，绝不写。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys

# 同步元数据列(financial 模式排除；这些列改造中会合法变动，不代表"数字变了")。
_META_COLS = {
    "updated_at",
    "revision",
    "created_at",
    "deleted_at",
    "content_hash",
    "imported_at",
    "last_pull",
    "synced_at",
}
# full 模式只排除 content_hash(我们新加的列，不该影响任何旧指纹)。
_FULL_EXCLUDE = {"content_hash"}

# 重点财务表(金额/数量)——这些指纹变了就是红线。其余表也指纹，但这些必看。
FINANCIAL_TABLES = (
    "flow_transactions",
    "split_rows",
    "cloud_contract_ledger",
    "cloud_contract_ledger_lines",
    "cloud_off_process_cost",
    "cloud_project_budget_versions",
    "cloud_cost_snapshots",
    "cloud_cost_code_overrides",
    "cloud_project_cost_overrides",
)


def _tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _pk_cols(conn: sqlite3.Connection, table: str) -> list[str]:
    pks = [(r[5], r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall() if r[5]]
    return [name for _, name in sorted(pks)]


def table_fingerprint(conn: sqlite3.Connection, table: str, exclude: set[str]) -> tuple[str, int]:
    cols = _columns(conn, table)
    biz = [c for c in cols if c not in exclude]
    if not biz:
        return ("", 0)
    pk = _pk_cols(conn, table)
    order = pk if pk else ["rowid"]
    select_cols = biz if pk else (["rowid"] + biz)
    col_sql = ", ".join(f'"{c}"' for c in select_cols)
    order_sql = ", ".join(f'"{c}"' for c in order)
    h = hashlib.md5()  # noqa: S324 — 非加密用途, 仅一致性指纹
    n = 0
    try:
        cur = conn.execute(f"SELECT {col_sql} FROM \"{table}\" ORDER BY {order_sql}")  # noqa: S608
    except sqlite3.Error as e:
        return (f"ERR:{e}", -1)
    for row in cur:
        # 规范化: 每行成 (业务列名→值) 的有序 JSON, 数字统一为 repr(避免 int/float 串型差)。
        d = {c: row[i] for i, c in enumerate(select_cols) if c in biz}
        h.update(json.dumps(d, sort_keys=True, separators=(",", ":"), default=str).encode())
        h.update(b"\n")
        n += 1
    return (h.hexdigest(), n)


def fingerprint_db(db_path: str, mode: str) -> dict:
    exclude = _META_COLS if mode == "financial" else _FULL_EXCLUDE
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        out: dict[str, dict] = {}
        for t in _tables(conn):
            fp, n = table_fingerprint(conn, t, exclude)
            out[t] = {"md5": fp, "rows": n}
        return out
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db_path")
    ap.add_argument("--mode", choices=("financial", "full"), default="financial")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    fps = fingerprint_db(args.db_path, args.mode)
    overall = hashlib.md5(  # noqa: S324
        json.dumps({t: v["md5"] for t, v in fps.items()}, sort_keys=True).encode()
    ).hexdigest()

    print(f"# financial_oracle mode={args.mode} db={args.db_path}")
    print(f"# OVERALL = {overall}")
    print("# FINANCIAL TABLES (these must never change):")
    for t in FINANCIAL_TABLES:
        v = fps.get(t)
        if v:
            print(f"  {t:38} rows={v['rows']:>7}  md5={v['md5']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"overall": overall, "mode": args.mode, "tables": fps}, fh, indent=2)
        print(f"# wrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
