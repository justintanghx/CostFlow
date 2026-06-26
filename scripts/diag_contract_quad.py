"""只读: 实库合同台账里「同(项目,合同名,供应商,金额)四元组」有几组、contract_no 填充率如何，
评估 #10「同四元组合并」在 owner 数据上的真实暴露面 + 改 stable_id 的迁移影响。"""

import os
import sqlite3
from pathlib import Path

p = Path(os.path.expanduser("~/AppData/Roaming/CostFlow/costflow.db"))
print("db exists:", p.exists())
uri = p.as_uri() + "?mode=ro&immutable=1"
try:
    con = sqlite3.connect(uri, uri=True, timeout=2)
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    # 表存在性 + 列
    # 本地权威合同表 = cloud_contract_ledger(镜像表即本地真相)。
    table = "cloud_contract_ledger"
    cols = [r["name"] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()]
    print(f"{table} cols:", cols)
    n = cur.execute(
        f"SELECT COUNT(*) AS n FROM {table} WHERE COALESCE(is_deleted,0)=0"
    ).fetchone()["n"]
    print("active contracts:", n)
    # contract_no / signed_date 填充率
    for c in ("contract_no", "signed_date"):
        if c in cols:
            filled = cur.execute(
                f"SELECT COUNT(*) AS n FROM {table} "
                f"WHERE COALESCE(is_deleted,0)=0 AND COALESCE(TRIM({c}),'')<>''"
            ).fetchone()["n"]
            print(f"  {c} non-empty: {filled}/{n}")
    # 同四元组分组(项目+合同名+供应商+金额) 有 >1 行的组
    rows = cur.execute(
        f"SELECT project_id, LOWER(TRIM(contract_name)) AS nm, LOWER(TRIM(COALESCE(vendor_name,''))) AS vn, "
        f"  CAST(ROUND(COALESCE(contract_amount,0),2) AS TEXT) AS amt, "
        f"  COUNT(*) AS cnt, COUNT(DISTINCT COALESCE(NULLIF(TRIM(contract_no),''),id)) AS distinct_no "
        f"FROM {table} WHERE COALESCE(is_deleted,0)=0 "
        f"GROUP BY project_id, nm, vn, amt HAVING cnt > 1 ORDER BY cnt DESC"
    ).fetchall()
    print(f"\nsame-quad (proj+name+vendor+amount) groups with >1 row: {len(rows)}")
    for r in rows[:15]:
        print(
            f"  proj={r['project_id']} nm={r['nm'][:24]!r} vn={r['vn'][:16]!r} "
            f"amt={r['amt']} rows={r['cnt']} distinct_no/id={r['distinct_no']}"
        )
    con.close()
except Exception as e:  # noqa: BLE001
    print("read failed (maybe live-locked):", type(e).__name__, e)
