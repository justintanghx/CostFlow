"""只读统计实库里"指纹键"流程数量，确认 R1 在 owner 当前数据上是否会触发。"""

import os
import sqlite3
from pathlib import Path

p = Path(os.path.expanduser("~/AppData/Roaming/CostFlow/costflow.db"))
print("db exists:", p.exists())
uri = p.as_uri() + "?mode=ro&immutable=1"
try:
    con = sqlite3.connect(uri, uri=True, timeout=2)
    cur = con.cursor()
    tot = cur.execute("SELECT COUNT(*) FROM flow_transactions").fetchone()[0]
    fp = cur.execute(
        "SELECT COUNT(*) FROM flow_transactions WHERE record_key LIKE '%:fingerprint:%'"
    ).fetchone()[0]
    req = cur.execute(
        "SELECT COUNT(*) FROM flow_transactions WHERE record_key LIKE '%:request:%'"
    ).fetchone()[0]
    cs = cur.execute("SELECT COUNT(*) FROM cell_state WHERE is_user_modified=1").fetchone()[0]
    sr = cur.execute("SELECT COUNT(*) FROM split_rows WHERE is_user_modified=1").fetchone()[0]
    print("flow_transactions total=%d  fingerprint=%d  request=%d" % (tot, fp, req))
    print("user-modified cell_state=%d  split_rows=%d" % (cs, sr))
    con.close()
except Exception as e:  # noqa: BLE001
    print("read failed (maybe live-locked):", type(e).__name__, e)
