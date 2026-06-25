"""R2 重导冲突分诊 —— 真库验证(只跑活库**副本**, 绝不碰活库)。

证明在 owner 真实数据上: 一笔**真实有手改拆分行**的流程, 重导时金额变(事实列) → diagnose 检出、
record 正确写 conflict_log; 去重生效(重复跑不膨胀); 金额不变重导 → 零冲突(不误报)。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from costflow.db import ConflictLogDAO, open_db  # noqa: E402
from costflow.schema import record_id_for_key  # noqa: E402
from costflow.services.flow_identity import record_ids_with_user_data  # noqa: E402
from costflow.services.reimport_conflicts import diagnose_conflicts, record_conflicts  # noqa: E402

LIVE = os.path.join(os.environ["USERPROFILE"], "AppData", "Roaming", "CostFlow", "costflow.db")
COLS = ("record_key", "amount", "status", "sw_cost_code", "desc_cost_code",
        "sw_project_addr", "desc_project_addr")


def main():
    tmp = tempfile.mkdtemp(prefix="diag_r2_")
    work = os.path.join(tmp, "costflow.db")
    print(f"复制活库 → 副本 ({os.path.getsize(LIVE)/1e6:.0f} MB) …")
    shutil.copy2(LIVE, work)
    db = open_db(work)

    user_ids = record_ids_with_user_data(db)
    rows = db.fetchall(f"SELECT {','.join(COLS)} FROM flow_transactions")
    target = next(
        (dict(r) for r in rows if record_id_for_key(str(r["record_key"])) in user_ids), None
    )
    if target is None:
        print("库内无手改流程, 跳过"); db.close(); shutil.rmtree(tmp, True); return

    rk = target["record_key"]
    print(f"\n取一笔真实手改流程: {rk}\n  当前金额={target['amount']} 状态={target['status']} 成本码={target['sw_cost_code']}")

    new = dict(target)
    try:
        new["amount"] = float(str(target["amount"]).replace(",", "") or 0) * 2
    except (TypeError, ValueError):
        new["amount"] = target["amount"]

    has = lambda rid: rid in user_ids  # noqa: E731
    before = ConflictLogDAO(db).unresolved_count()
    conflicts = diagnose_conflicts([target], [new], has)
    n = record_conflicts(db, conflicts)
    after = ConflictLogDAO(db).unresolved_count()
    print(f"\n=== 金额翻倍重导(事实列变) ===")
    print(f"  diagnose 检出: {len(conflicts)} 条  kind={conflicts[0].kind if conflicts else '-'}")
    print(f"  record 写入 conflict_log: {n} 条  (未处理 {before}→{after})")

    n2 = record_conflicts(db, conflicts)
    print(f"  去重: 重复跑第二次写入 {n2} 条 (期望 0) -> {'OK' if n2 == 0 else 'FAIL'}")

    c0 = diagnose_conflicts([target], [dict(target)], has)
    print(f"\n=== 金额不变重导(对照) ===\n  冲突 {len(c0)} 条 (期望 0) -> {'OK 不误报' if not c0 else 'FAIL'}")

    db.close()
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n副本已删, 活库全程只读复制未改动。")


if __name__ == "__main__":
    main()
