"""只读: 在一份 DB 副本上跑 content_hash 体检守卫(repair=False), 看各镜像表 content_hash 与权威重算的偏差。

用法: python scripts/diag_hash_healthcheck.py [db_path]   (默认实库; 自动复制到临时只读副本, 绝不动原库)
现状(2026-06-26): 写时存 H1 best-effort 哈希, 与权威 content_hash_for_db_row 口径不同 → 首次会全表"过期",
属归一(非 bug)。本脚本用于观察 + 验证体检守卫不崩(errors=0)。
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path


def main() -> None:
    src = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(os.path.expanduser("~/AppData/Roaming/CostFlow/costflow.db"))
    )
    print("source db:", src, "exists:", src.exists())
    if not src.exists():
        return
    dst = os.path.join(tempfile.mkdtemp(), "hc_copy.db")
    shutil.copy(src, dst)
    from costflow.db import open_db
    from costflow.services import mirror_write as mw

    db = open_db(dst)
    res = mw.verify_content_hash(db, repair=False)
    print("verify(repair=False):", res)
    # 收敛验证(在副本上真修一次再查): 应 mismatched=0。
    r1 = mw.verify_content_hash(db, repair=True)
    r2 = mw.verify_content_hash(db, repair=False)
    print("after repair(1st):", r1)
    print("re-verify  (2nd):", r2, "<- 应 mismatched=0(幂等收敛)")
    db.close()


if __name__ == "__main__":
    main()
