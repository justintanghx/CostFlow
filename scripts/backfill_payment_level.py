"""一次性回填：把现有 payment_lark 行的 flow_type 从粗类「Payment Lark」改成
4 个 Payment 细分（按 Request No. 从源表 M 列「Level」读取）。

⑤ 修复的配套脚本。冻结的 transformer 丢掉了源表 Level 列，导致 2476 条 payment
流程都被压成 "Payment Lark"，筛选/展示无法区分。本脚本按 Request No. 还原细分，
让 owner 不必重导即可看到正确的 6 类。

安全性：
* 只更新 source_key='payment_lark' 行的 ``flow_type`` 一列。
* 不改 record_key/record_id（payment 的 record_key 是 ``payment_lark:request:<no>``，
  不含 flow_type；已在 plan 阶段对真实库核对）。
* 默认 --dry-run，只打印将要做的改动；加 --apply 才真正写库。

用法::

    python scripts/backfill_payment_level.py            # 预览(dry-run)
    python scripts/backfill_payment_level.py --apply    # 真正回填
    python scripts/backfill_payment_level.py --db <path> --artifact <xlsx>
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections import Counter

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from costflow.constants import SOURCE_PAYMENT_LARK  # noqa: E402
from costflow.integrations.source_ingestion import load_payment_level_map  # noqa: E402
from costflow.paths import db_path  # noqa: E402


def _payment_artifacts(con: sqlite3.Connection) -> list[str]:
    cur = con.execute(
        "SELECT DISTINCT source_artifact_path FROM flow_transactions "
        "WHERE source_key=? AND source_artifact_path IS NOT NULL AND TRIM(source_artifact_path)!=''",
        (SOURCE_PAYMENT_LARK,),
    )
    return [r[0] for r in cur.fetchall()]


def _current_distribution(con: sqlite3.Connection) -> Counter:
    cur = con.execute(
        "SELECT flow_type, COUNT(*) FROM flow_transactions WHERE source_key=? GROUP BY flow_type",
        (SOURCE_PAYMENT_LARK,),
    )
    return Counter({row[0]: row[1] for row in cur.fetchall()})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=db_path(REPO_ROOT), help="costflow.db 路径")
    parser.add_argument(
        "--artifact",
        action="append",
        default=None,
        help="payment 源表 xlsx（可多次）。默认用库里记录的 source_artifact_path。",
    )
    parser.add_argument("--apply", action="store_true", help="真正写库（否则仅预览）")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"找不到数据库: {args.db}")
        return 1

    con = sqlite3.connect(args.db)
    try:
        before = _current_distribution(con)
        print("回填前 payment_lark flow_type 分布:")
        for k, v in sorted(before.items()):
            print(f"  {k!r}: {v}")

        artifacts = args.artifact or _payment_artifacts(con)
        if not artifacts:
            print("未找到 payment 源表路径，无法回填。请用 --artifact 指定。")
            return 1

        level_map: dict[str, str] = {}
        for art in artifacts:
            if not os.path.exists(art):
                print(f"  ! 源文件不存在，跳过: {art}")
                continue
            m = load_payment_level_map(art)
            print(f"  读取 {os.path.basename(art)} -> {len(m)} 条 Level 映射")
            level_map.update(m)

        if not level_map:
            print("Level 映射为空，无可回填项。")
            return 1

        # 找出真正需要改的行（当前 flow_type 与目标不同）。
        cur = con.execute(
            "SELECT request_no, flow_type FROM flow_transactions WHERE source_key=?",
            (SOURCE_PAYMENT_LARK,),
        )
        updates: list[tuple[str, str]] = []  # (new_flow_type, request_no)
        for request_no, flow_type in cur.fetchall():
            target = level_map.get((request_no or "").strip())
            if target and target != flow_type:
                updates.append((target, (request_no or "").strip()))

        print(f"\n将更新 {len(updates)} 行（目标分布预览）:")
        preview = Counter(t for t, _ in updates)
        for k, v in sorted(preview.items()):
            print(f"  -> {k!r}: {v}")

        if not args.apply:
            print("\n[dry-run] 未写库。确认无误后加 --apply 真正回填。")
            return 0

        con.executemany(
            "UPDATE flow_transactions SET flow_type=? WHERE source_key=? AND request_no=?",
            [(t, SOURCE_PAYMENT_LARK, r) for t, r in updates],
        )
        con.commit()
        after = _current_distribution(con)
        print("\n回填后 payment_lark flow_type 分布:")
        for k, v in sorted(after.items()):
            print(f"  {k!r}: {v}")
        print(f"\n完成：更新 {len(updates)} 行。")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
