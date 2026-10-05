"""同步根治 第1层 性能守卫 —— 证明触发器/抑制/折叠不让电脑更卡(owner 专门追问)。

owner 关切: 别只顾同步、把电脑搞卡。本仓已有卡顿源(单连接 + 单 RLock, 后台写库长事务卡主线程,
db.py 已埋 [perf] db.lock_wait 仪表)。本测试用「测得出」的方式守住:
- 抑制热路径(模拟 4 万自动行重算): 大量写镜像表 → sync_queue **零增长**, 且单行均摊耗时极低。
- 武装常路径: 不同键各写一条; 折叠让同一键无论改多少次都只留 1 条 pending(队列有界)。
- 单行写开销: 「写+触发器入队」相对「纯写(未武装)」的多出耗时远低于宽松阈值。
- 锁回归哨兵: 一段写突发里不出现 [perf] db.lock_wait 超阈打印(触发器不显著延长锁持有)。

阈值故意宽松(留 CI 慢机余量); 真正的把关是**结构性**断言(队列零增长 / 折叠恒 1 / 无 lock_wait)。
"""

from __future__ import annotations

import json
import time

import pytest

from costflow.db import open_db

_N = 2000  # 批量规模(模拟重算/批写; 远小于真实 4 万但足以暴露每行额外开销)


def _armed(tmp_path, name="t.db"):
    db = open_db(str(tmp_path / name))
    db.set_outbox_enabled(True)
    return db


def test_suppressed_bulk_writes_add_zero_queue_rows(tmp_path):
    """抑制热路径(= split 自动行重算路径): 大量写镜像表, 队列零增长, 均摊耗时极低。"""
    db = _armed(tmp_path)
    t0 = time.perf_counter()
    # 分批事务(模拟 store_all: 每批一个抑制事务, 批间释放锁)
    BATCH = 200
    for start in range(0, _N, BATCH):
        with db.transaction(suppress_outbox=True) as conn:
            for i in range(start, min(start + BATCH, _N)):
                conn.execute(
                    "INSERT INTO cloud_off_process_cost(id, org_id, payee, updated_at, "
                    "revision, is_deleted) VALUES(?,?,?,?,1,0)",
                    (f"w{i}", "local", "x", "100.0"),
                )
    elapsed = time.perf_counter() - t0
    pending = db.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='pending'")["c"]
    assert pending == 0, f"抑制热路径不该入队, 却有 {pending} 条"
    # 宽松上界: 2000 行抑制写在任何机器上都应远快于 5s(真要害是上面的零增长断言)。
    assert elapsed < 5.0, f"抑制批写过慢: {elapsed:.2f}s / {_N} 行"
    db.close()


def test_armed_distinct_keys_bounded_and_coalesced(tmp_path):
    """武装常路径: 不同键各一条 pending; 同一键改 N 次折叠成 1 条(队列有界、不卡)。"""
    db = _armed(tmp_path)
    # 不同键 → 各一条
    for i in range(500):
        db.execute(
            "INSERT INTO cloud_off_process_cost(id, org_id, payee, updated_at, revision, "
            "is_deleted) VALUES(?,?,?,?,1,0)",
            (f"d{i}", "local", "x", "100.0"),
        )
    assert db.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='pending'")["c"] == 500

    # 同一键狂改 → 仍 1 条(折叠)
    for _ in range(500):
        db.execute(
            "UPDATE cloud_off_process_cost SET payee=payee||'x', revision=revision+1 "
            "WHERE id='d0'"
        )
    same = db.fetchone(
        "SELECT COUNT(*) c FROM sync_queue WHERE entity_type='off_process_cost' "
        "AND entity_key='d0' AND status='pending'"
    )["c"]
    assert same == 1, f"同键改 500 次应折叠成 1 条, 却有 {same}"
    db.close()


# Keep the wall-clock target; competing xdist workers are not trigger overhead.
@pytest.mark.gate_b
def test_per_write_trigger_overhead_is_small(tmp_path, request):
    """单行写开销: 武装(写+触发器入队) vs 未武装(纯写) 的多出耗时远低于宽松阈值。"""
    db = open_db(str(tmp_path / "ovh.db"))
    rounds = 1000

    try:
        # 未武装基线(触发器空转 = 一次主键查即短路)
        db.set_outbox_enabled(False)
        cpu0, t0 = time.process_time(), time.perf_counter()
        for i in range(rounds):
            db.execute(
                "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
                "VALUES('local',?,?,1,0)",
                (f"b{i}", "100.0"),
            )
        base = time.perf_counter() - t0
        base_cpu = time.process_time() - cpu0
        base_pending = db.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='pending'")["c"]

        # 武装(每写一条都额外折叠 upsert 进 sync_queue)
        db.set_outbox_enabled(True)
        cpu1, t1 = time.process_time(), time.perf_counter()
        for i in range(rounds):
            db.execute(
                "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
                "VALUES('local',?,?,1,0)",
                (f"a{i}", "100.0"),
            )
        armed = time.perf_counter() - t1
        armed_cpu = time.process_time() - cpu1
        armed_pending = db.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='pending'")["c"]
        stored = db.fetchone("SELECT COUNT(*) c FROM cloud_vendor_master")["c"]

        extra_per_write_ms = max(0.0, (armed - base)) / rounds * 1000.0
        # CPU is diagnostic only. Wall time, autocommit, 1000 writes and <2ms stay authoritative.
        profile = {"base_wall_seconds": base, "armed_wall_seconds": armed,
                   "base_process_cpu_seconds": base_cpu, "armed_process_cpu_seconds": armed_cpu,
                   "writes_per_phase": rounds, "stored_rows": stored,
                   "base_pending": base_pending, "armed_pending": armed_pending,
                   "extra_per_write_ms": extra_per_write_ms, "goal_extra_ms": 2.0,
                   # Connection-local PRAGMAs must describe the measured writer,
                   # not fetchone's separate read-only connection.
                   "journal_mode": db.execute("PRAGMA journal_mode").fetchone()["journal_mode"],
                   "synchronous": db.execute("PRAGMA synchronous").fetchone()["synchronous"],
                   "wal_autocheckpoint": db.execute("PRAGMA wal_autocheckpoint").fetchone()["wal_autocheckpoint"]}
        request.node.user_properties.append(("trigger_overhead_profile", json.dumps(profile, sort_keys=True)))
        assert base_pending == 0 and armed_pending == rounds and stored == 2 * rounds, profile
        # 触发器入队 = 一条带索引的 upsert, 亚毫秒。宽松阈值 2ms/写(慢 CI 留足余量)。
        assert extra_per_write_ms < 2.0, (
            f"单行触发器入队多出 {extra_per_write_ms:.3f}ms/写 "
            f"(base={base:.3f}s armed={armed:.3f}s profile={profile})"
        )
    finally:
        db.close()


def test_no_lock_wait_warning_under_write_burst(tmp_path, capsys):
    """锁回归哨兵: 一段武装写突发里不应出现 [perf] db.lock_wait 超阈打印。

    触发器只在每条小事务里多一条带索引的 INSERT, 不显著延长锁持有 → 单线程突发无锁等待告警。
    (db._LOCK_WAIT_WARN_MS 默认 100ms; 见 db.py。)"""
    db = _armed(tmp_path)
    for i in range(_N):
        db.execute(
            "INSERT INTO cloud_off_process_cost(id, org_id, payee, updated_at, revision, "
            "is_deleted) VALUES(?,?,?,?,1,0)",
            (f"k{i}", "local", "x", "100.0"),
        )
    out = capsys.readouterr().out
    assert "db.lock_wait" not in out, f"写突发里出现锁等待告警:\n{out}"
    db.close()
