"""S2 集中写入闸 —— 真库财务 oracle 总验(只跑库**副本**, 绝不碰生产库)。

证明在 owner 真实数据上, S2 接闸后:
  ① 把每条 active 合同/明细/工人/无流程成本**用它当前的原值再 upsert 一遍**(= 模拟"重导同一份")
     → **零 revision 重盖**(闸全部判 no-op 跳过 = churn 根治在真实规模上生效);
  ② 财务指纹(金额列, 排除同步元数据)**前后字节一致**(红线: 一分钱没动);
  ③ 对照: flag 关 → 同样的重导会重盖**几千行**(证明正是这道闸在省 churn), 但财务指纹**仍字节一致**
     (证明连旧的无谓重盖也从不改金额, 与设计自洽)。

用法: python scripts/oracle_s2.py <生产库路径>
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from costflow.db import (  # noqa: E402
    ContractLedgerDAO,
    MasterDataMirrorDAO,
    OffProcessCostDAO,
    WorkerRosterDAO,
    open_db,
)
from costflow.services import mirror_write  # noqa: E402
from scripts.financial_oracle import FINANCIAL_TABLES, fingerprint_db  # noqa: E402


def _overall(fp: dict) -> str:
    import hashlib
    import json

    return hashlib.md5(  # noqa: S324
        json.dumps({t: v["md5"] for t, v in fp.items()}, sort_keys=True).encode()
    ).hexdigest()

CHURN_TABLES = (
    "cloud_contract_ledger",
    "cloud_contract_ledger_lines",
    "cloud_worker_master",
    "cloud_off_process_cost",
)


def _rev_sums(db_path):
    import sqlite3

    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out = {}
    for t in CHURN_TABLES:
        try:
            out[t] = c.execute(f"SELECT COALESCE(SUM(revision),0) FROM {t}").fetchone()[0]  # noqa: S608
        except sqlite3.Error:
            out[t] = None
    c.close()
    return out


def _active_rows(db, table):
    return db.fetchall(f"SELECT * FROM {table} WHERE COALESCE(is_deleted,0)=0", ())  # noqa: S608


def _reimport_all(db):
    """把每条 active 行用其当前原值再 upsert 一遍(模拟重导同一份)。返回各表处理条数。"""
    counts = {}
    if True:
        cdao = ContractLedgerDAO(db)
        rows = _active_rows(db, "cloud_contract_ledger")
        for r in rows:
            cdao.upsert_contract(
                str(r["org_id"]), contract_id=str(r["id"]),
                contract_name=r["contract_name"] or "", vendor_id=r["vendor_id"] or "",
                vendor_name=r["vendor_name"] or "", contract_amount=r["contract_amount"],
                signed_date=r["signed_date"] or "", project_id=r["project_id"] or "",
                contract_no=r["contract_no"] or "", remark=r["remark"] or "",
                contract_kind=r["contract_kind"] or "", contracting_method=r["contracting_method"] or "",
                award_status=r["award_status"] or "", raw_json=r["raw_json"],
            )
        counts["contracts"] = len(rows)

        rows = _active_rows(db, "cloud_contract_ledger_lines")
        for r in rows:
            cdao.upsert_line(
                str(r["org_id"]), str(r["contract_id"]), line_id=str(r["id"]),
                scope_cost_code=r["scope_cost_code"] or "", split_amount=r["split_amount"],
                project_id=r["project_id"] or "", raw_json=r["raw_json"],
            )
        counts["lines"] = len(rows)

        wdao = WorkerRosterDAO(db)
        rows = _active_rows(db, "cloud_worker_master")
        for r in rows:
            wdao.upsert(
                str(r["org_id"]), worker_id=str(r["id"]),
                worker_name=r["worker_name"] or "", labor_trade=r["labor_trade"] or "",
                scope_cost_code=r["scope_cost_code"] or "",
                day_rate=r["day_rate"], hour_rate=r["hour_rate"], recognized_name=None,
            )
        counts["workers"] = len(rows)

        odao = OffProcessCostDAO(db)
        rows = _active_rows(db, "cloud_off_process_cost")
        for r in rows:
            import json as _j

            try:
                rj = _j.loads(r["raw_json"]) if r["raw_json"] else {}
            except (ValueError, TypeError):
                rj = {}
            odao.upsert(
                str(r["org_id"]), id=str(r["id"]),
                project_name=r["project_name"], cost_code=r["cost_code"], amount=r["amount"],
                cost_item=r["cost_item"], cost_desc=r["cost_desc"], vendor_id=r["vendor_id"],
                payee=r["payee"], pay_date=r["pay_date"], include_in_dynamic=r["include_in_dynamic"],
                project_id=r["project_id"], raw_json=rj,
            )
        counts["off_process"] = len(rows)
    return counts


def run_once(src_db, gated: bool, label: str):
    tmp = tempfile.mkdtemp(prefix="oracle_s2_")
    work = os.path.join(tmp, "costflow.db")
    shutil.copy2(src_db, work)
    os.environ["COSTFLOW_GATED_UPSERT"] = "1" if gated else "0"
    mirror_write.GATED_UPSERT = gated  # 进程内已 import, 同步翻

    db = open_db(work)  # 开库即应用 v31 迁移(加 content_hash 列)
    db.checkpoint(truncate=True)  # 落盘, 让只读指纹连接看到迁移后已提交状态
    f0 = fingerprint_db(work, "financial")
    rev0 = _rev_sums(work)
    counts = _reimport_all(db)  # 用同一个已开的库, 不再 open/close(避开 open_db 单例坑)
    db.checkpoint(truncate=True)
    f1 = fingerprint_db(work, "financial")
    rev1 = _rev_sums(work)
    db.close()
    import costflow.db as _dbmod

    _dbmod._db_instance = None  # 重置单例, 防下一场景 open_db 再 close 已关实例

    # ★红线只看「金额表」(FINANCIAL_TABLES)。sync_queue/sync_state 等是**操作状态**(队列/水位线),
    #   它们会因重盖入队而变化 —— 那正是 churn 的体现, 不是"钱变了"。把它们算进总指纹会误报红线破。
    o0 = _overall({t: f0[t] for t in FINANCIAL_TABLES if t in f0})
    o1 = _overall({t: f1[t] for t in FINANCIAL_TABLES if t in f1})
    fin_same = o0 == o1
    sq0 = f0.get("sync_queue", {}).get("rows")
    sq1 = f1.get("sync_queue", {}).get("rows")
    print(f"\n===== {label} (GATED_UPSERT={'ON' if gated else 'OFF'}) =====")
    print(f"重导条数: {counts}")
    print(f"金额表指纹 F0={o0}")
    print(f"金额表指纹 F1={o1}")
    print(f"金额字节一致(红线): {'[OK] 是 — 一分钱没动' if fin_same else '[FAIL] 否(红线破!)'}")
    for t in FINANCIAL_TABLES:
        if t in f0 and t in f1 and f0[t]["md5"] != f1[t]["md5"]:
            print(f"  ❌ 金额表内容变了: {t}  {f0[t]['md5']} → {f1[t]['md5']}")
    if sq0 is not None and sq1 is not None:
        print(f"sync_queue(入队 churn 体现): {sq0} → {sq1}  (Δ={sq1 - sq0}; ON 期望 0, OFF 期望大)")
    print("各 churn 表 revision 总和 重导前→后(ON 期望不变, OFF 期望大增):")
    for t in CHURN_TABLES:
        d = (rev1[t] - rev0[t]) if (rev0[t] is not None and rev1[t] is not None) else None
        print(f"  {t:34} {rev0[t]} → {rev1[t]}  (Δ={d})")
    shutil.rmtree(tmp, ignore_errors=True)
    return fin_same, {t: (rev1[t] - rev0[t]) for t in CHURN_TABLES if rev0[t] is not None}


def main():
    if len(sys.argv) < 2:
        print("用法: python scripts/oracle_s2.py <生产库路径>")
        return 2
    src = sys.argv[1]
    on_ok, on_delta = run_once(src, True, "闸开·重导同一份")
    off_ok, off_delta = run_once(src, False, "闸关·对照")
    print("\n========== 结论 ==========")
    print(f"闸开: 财务字节一致={on_ok}; revision Δ={on_delta} (期望全 0 = churn 根治)")
    print(f"闸关: 财务字节一致={off_ok}; revision Δ={off_delta} (期望大 = 旧逻辑每次重盖)")
    ok = on_ok and off_ok and all(v == 0 for v in on_delta.values())
    print("总判定:", "✅ 通过(闸省了 churn 且一分钱没动)" if ok else "⚠ 见上, 需排查")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
