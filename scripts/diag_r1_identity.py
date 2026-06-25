"""R1 流程身份迁移 —— 真库验证(只跑活库**副本**, 绝不碰活库)。

证明在 owner 真实数据上:
  ① 新代码 (identity_rows_for_source / record_ids_with_user_data) 读真库 schema 不报错;
  ② 影响面: 有多少"无单号(指纹键) + 有用户手改"的流程 —— 这正是 R1 在重导时保护的对象;
  ③ 模拟一次迁移: 金额守恒(split_amount 总额前后字节级不变 —— 钱只改挂、不增不减)。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from costflow.db import CellStateDAO, SplitRowDAO, open_db  # noqa: E402
from costflow.schema import record_id_for_key  # noqa: E402
from costflow.services.flow_identity import (  # noqa: E402
    align_identities,
    migrate_identities,
    record_ids_with_user_data,
)

LIVE = os.path.join(os.environ["USERPROFILE"], "AppData", "Roaming", "CostFlow", "costflow.db")


def _split_amount_total(db) -> int:
    """全部 split_rows 的 split_amount 之和(分; 金额守恒判据)。NULL/空算 0。"""
    rows = db.fetchall("SELECT split_amount FROM split_rows")
    total = 0
    for r in rows:
        try:
            total += round(float(str(r["split_amount"]).replace(",", "") or 0) * 100)
        except (TypeError, ValueError):
            pass
    return total


def main():
    tmp = tempfile.mkdtemp(prefix="diag_r1_")
    work = os.path.join(tmp, "costflow.db")
    print(f"复制活库 → 副本 ({os.path.getsize(LIVE)/1e6:.0f} MB) …")
    shutil.copy2(LIVE, work)
    db = open_db(work)

    # ① 分类: 指纹键 vs 单号键
    flows = db.fetchall("SELECT record_key, source_key, payee, payer, desc_project, "
                        "desc_reason, desc_details, amount FROM flow_transactions")
    fp = [f for f in flows if ":fingerprint:" in str(f["record_key"] or "")]
    req = [f for f in flows if ":request:" in str(f["record_key"] or "")]
    print(f"\n=== ① 流程身份分类 (共 {len(flows):,}) ===")
    print(f"  指纹键(无单号, 改金额/详情会换身份 → R1 保护对象): {len(fp):,}")
    print(f"  单号键(有 request 单号, 身份稳定不动):            {len(req):,}")

    # ② 影响面: 有用户手改 ∩ 指纹键
    ids_user = record_ids_with_user_data(db)
    fp_rids = {record_id_for_key(str(f["record_key"])) for f in fp}
    surface = ids_user & fp_rids
    print(f"\n=== ② R1 实际影响面 ===")
    print(f"  有用户手改的 record_id 总数:        {len(ids_user):,}")
    print(f"  其中**指纹键**(=重导换身份会丢手改): {len(surface):,}  ← R1 重导时自动迁移这些")
    print(f"  (单号键的手改本就靠稳定 record_id 保留, 不需迁移)")

    # ③ 金额守恒: 取一条真实指纹键流程, 没手改就给它造一格, 模拟"金额变→新身份", 迁移后总额不变
    before = _split_amount_total(db)
    sample = fp[0] if fp else None
    if sample is None:
        print("\n=== ③ 跳过(库内无指纹键流程) ===")
        db.close(); shutil.rmtree(tmp, ignore_errors=True); return
    old_key = str(sample["record_key"])
    old_rid = record_id_for_key(old_key)
    # 确保它有用户手改(没有就造一格, 不动任何金额列)
    if old_rid not in ids_user:
        CellStateDAO(db).upsert(old_rid, "sw_cost_code", "03-99-9999", source="user")
    n_cell_before = len(db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (old_rid,)))
    n_usplit_before = len(db.fetchall(
        "SELECT 1 FROM split_rows WHERE record_id=? AND is_user_modified=1", (old_rid,)))

    # 模拟新身份 = 同一笔金额翻倍(指纹必变), record_key 换 digest
    new_key = old_key.rsplit(":", 1)[0] + ":NEWDIGEST_R1DIAG"
    new = dict(sample); new["record_key"] = new_key
    try:
        new["amount"] = float(str(sample["amount"]).replace(",", "") or 0) * 2
    except (TypeError, ValueError):
        new["amount"] = sample["amount"]
    new_rid = record_id_for_key(new_key)

    plan = align_identities([dict(sample)], [new], record_ids_with_user_data(db))
    migrated = migrate_identities(db, plan)
    after = _split_amount_total(db)
    n_cell_after_new = len(db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (new_rid,)))
    n_cell_left_old = len(db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (old_rid,)))

    print(f"\n=== ③ 金额守恒 + 手改随身份迁移(单条模拟) ===")
    print(f"  样本旧流程 record_id={old_rid} 手改: cell={n_cell_before} 手改拆分行={n_usplit_before}")
    print(f"  align 高把握配对数: {len(plan.migrations)} (期望 1: 同一笔金额翻倍)")
    print(f"  migrate 迁移对数:   {migrated}")
    print(f"  迁移后: 新 id cell_state={n_cell_after_new}, 旧 id 残留={n_cell_left_old} (期望 旧=0)")
    print(f"  split_amount 总额(分): 前 {before:,}  后 {after:,}  → "
          f"{'✅ 字节级守恒(钱没动, 只改挂)' if before == after else '❌ 金额变了! 红线破!'}")

    db.close()
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n副本已删。活库全程只读复制, 未改动。")


if __name__ == "__main__":
    main()
