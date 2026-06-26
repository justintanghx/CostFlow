"""审计 H2(2026-06-26): cell_state.updated_at 全局单调钳制 —— 本机钟回拨也不丢上推。

cell_state 走 Lane A 时间戳差量推(cloud.py push_local_changes `WHERE updated_at > last_push`)。本机系统钟
回拨后 time.time() 可能 < 已推水位线 → 真实编辑永远选不到、永不上推、别机收不到(数据遗漏)。修=用户写的
updated_at 至少比 cell_state 现有最大值大一点(严格递增), 与本机钟解耦。锁住: 钟回拨仍 > 水位线; 连续写严格递增。
"""

from __future__ import annotations

from costflow.db import CellStateDAO, open_db


def test_clock_rollback_edit_still_above_watermark(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = CellStateDAO(db)
    # 模拟「已推水位线很高」: 直接塞一条 updated_at 在未来的行(等价于本机钟现在落后于它=回拨态)。
    future = 9_999_999_999.0  # 远大于真实 time.time()(~1.7e9)
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified) "
        "VALUES(1, 'c1', 'old', 'user', ?, 1)",
        (future,),
    )
    last_push = future  # push 水位线已推到这里
    # 钟回拨期间的真实用户编辑(time.time() << future)
    dao.upsert(2, "c2", "new", source="user")
    row = db.fetchone("SELECT updated_at FROM cell_state WHERE record_id=2 AND column='c2'")
    assert float(row["updated_at"]) > last_push, (
        "钟回拨后的真编辑必须 > 水位线, 否则 push 永选不到=永不上推"
    )
    db.close()


def test_consecutive_user_edits_strictly_increase(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = CellStateDAO(db)
    dao.upsert(1, "a", "x", source="user")
    dao.upsert(1, "b", "y", source="user")
    dao.upsert(1, "c", "z", source="user")
    ts = [
        float(r["updated_at"])
        for r in db.fetchall("SELECT updated_at FROM cell_state ORDER BY updated_at")
    ]
    assert ts[0] < ts[1] < ts[2], "连续用户编辑 updated_at 严格递增(防同一时间戳致水位线跳过)"
    db.close()


def test_normal_clock_uses_walltime_not_inflated(tmp_path):
    """钟正常时不被钳制夸大: 单条用户写的 updated_at ≈ 真实墙钟(在合理范围内)。"""
    import time

    db = open_db(str(tmp_path / "t.db"))
    before = time.time()
    CellStateDAO(db).upsert(1, "a", "x", source="user")
    after = time.time()
    row = db.fetchone("SELECT updated_at FROM cell_state WHERE record_id=1 AND column='a'")
    ts = float(row["updated_at"])
    assert before - 1 <= ts <= after + 1, "钟正常时 updated_at 应≈墙钟, 不被钳制夸大"
    db.close()
