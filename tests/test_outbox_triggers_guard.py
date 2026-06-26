"""同步根治 第1层 守卫测试 —— 让「将来漏入队」结构上变红。

这是 owner 要求的「完工铁证」之一: 不是我说「覆盖了」, 而是有自动检查证明
**任何**写镜像表(含裸 SQL)都会入队, 且加新镜像表却忘了触发器会让本测试**变红**。

覆盖:
- A: 遍历 MIRROR_ENTITIES 每张表, 武装后裸 INSERT → 恰好一条 sync_queue(entity_type/payload 对);
     裸 UPDATE 改内容 → upsert; 裸 UPDATE is_deleted=1 → delete。**加新表没触发器 → 此项红。**
- B: sqlite_master 里每张镜像表(除 OUTBOX_SKIP_ENTITIES)都装了 ins+upd 触发器; 跳过表无触发器。
- C: 未武装(默认)→ 触发器空转不入队; 武装后才入队(等价旧 is_configured 闸)。
- D: suppress_outbox() 区间内裸写**不**入队; pull 落地(SyncEngine.pull)本地更新但队列空(防乒乓)。
- E: 并发——抑制区间里另一线程的正常镜像写**阻塞**到区间退出后才入队(证明隔离靠的是**锁**、不是标志)。
- F: 崩在抑制态(suppress_outbox 卡 '1')重开库 → 自动重置 '0' 且入队恢复(崩溃自愈)。
"""

from __future__ import annotations

import threading
import time

from costflow.db import SyncQueueDAO, open_db
from costflow.services.outbox_triggers import OUTBOX_SKIP_ENTITIES, trigger_names
from costflow.services.sync_engine import MIRROR_ENTITIES


# ---- helpers -------------------------------------------------------------
def _armed_db(tmp_path, name="t.db"):
    db = open_db(str(tmp_path / name))
    db.set_outbox_enabled(True)
    return db


def _synced_entities():
    """有触发器的镜像实体(排除 split_row 等跳过项)。"""
    return [(e, m) for e, m in MIRROR_ENTITIES.items() if e not in OUTBOX_SKIP_ENTITIES]


def _minimal_row(db, table, key_vals: dict):
    """按表真实列构造一条最小可插入行: org_id/主键/updated_at/revision/is_deleted + 兜底必填列。"""
    info = db.fetchall(f"PRAGMA table_info({table})")
    preset = {"org_id": "local", "updated_at": "100.0", "revision": 1, "is_deleted": 0}
    if table == "split_rows":
        preset["is_user_modified"] = 1  # 触发器只对手改行开火; 自动行(=0)另有专测 split_row_auto
    preset.update(key_vals)  # key_vals 可覆盖(如专测把 is_user_modified 改 0)
    cols, params = [], []
    for c in info:
        name = c["name"]
        if name in preset:
            cols.append(name)
            params.append(preset[name])
        elif int(c["notnull"]) == 1 and c["dflt_value"] is None:
            # 我们没显式给值的必填且无默认列 → 填类型兜底值, 保证 INSERT 不因约束失败。
            cols.append(name)
            params.append(0 if "INT" in str(c["type"] or "").upper() else "")
    placeholders = ",".join("?" for _ in cols)
    return f"INSERT INTO {table}({', '.join(cols)}) VALUES({placeholders})", params


def _key_vals(mirror, suffix="K"):
    return {c: f"{c}_{suffix}" for c in mirror.key_cols}


def _where(mirror, kv):
    return " AND ".join(f"{c}=?" for c in mirror.key_cols), [kv[c] for c in mirror.key_cols]


def _pending(db, entity_type):
    return db.fetchall(
        "SELECT entity_key, action, payload_json FROM sync_queue "
        "WHERE entity_type=? AND status='pending'",
        (entity_type,),
    )


# ---- A: every mirror table enqueues on raw write -------------------------
def test_A_every_mirror_table_enqueues_on_raw_write(tmp_path):
    db = _armed_db(tmp_path)
    failures = []
    for etype, mirror in _synced_entities():
        kv = _key_vals(mirror, etype[:6])
        sql, params = _minimal_row(db, mirror.table, kv)
        db.execute(sql, params)
        rows = _pending(db, etype)
        if len(rows) != 1:
            failures.append(f"{etype}: expected 1 pending after INSERT, got {len(rows)}")
            continue
        # payload 必带 org_id + 每个主键列
        import json

        payload = json.loads(rows[0]["payload_json"])
        miss = [c for c in ("org_id", *mirror.key_cols) if c not in payload]
        if miss:
            failures.append(f"{etype}: payload missing {miss}")
        if rows[0]["action"] != "upsert":
            failures.append(f"{etype}: INSERT action {rows[0]['action']} != upsert")

        # 裸 UPDATE 改内容 → 仍是 upsert(折叠后 1 条)
        wsql, wparams = _where(mirror, kv)
        db.execute(
            f"UPDATE {mirror.table} SET updated_at='101.0', revision=revision+1 WHERE {wsql}",
            wparams,
        )
        rows2 = _pending(db, etype)
        if len(rows2) != 1 or rows2[0]["action"] != "upsert":
            failures.append(f"{etype}: after content UPDATE expected 1 upsert, got {rows2}")

        # 裸 UPDATE is_deleted=1 → delete
        db.execute(
            f"UPDATE {mirror.table} SET is_deleted=1, revision=revision+1 WHERE {wsql}",
            wparams,
        )
        rows3 = _pending(db, etype)
        if len(rows3) != 1 or rows3[0]["action"] != "delete":
            failures.append(f"{etype}: after soft-delete expected 1 delete, got {rows3}")

        db.execute("DELETE FROM sync_queue")  # 清场给下一张表
    assert not failures, "漏入队/payload 错(加新表却没触发器会到这里):\n" + "\n".join(failures)
    db.close()


# ---- A2: split_row 只对手改行入队(审计 H5 修复: 写库即原子入队, 自动行零 churn) ----
def test_A2_split_row_only_manual_enqueues_atomically(tmp_path):
    db = _armed_db(tmp_path)
    # 自动派生行(is_user_modified=0): WHEN 第一项即短路 → 不入队(避免 4 万自动行 churn)
    sql, params = _minimal_row(db, "split_rows", {"row_id": "auto-L1", "is_user_modified": 0})
    db.execute(sql, params)
    assert _pending(db, "split_row") == [], "自动派生行(is_user_modified=0)不该入队"

    # 手改行(is_user_modified=1): 写库即同事务原子入队 upsert
    sql2, params2 = _minimal_row(db, "split_rows", {"row_id": "man-L2-0", "is_user_modified": 1})
    db.execute(sql2, params2)
    rows = _pending(db, "split_row")
    assert len(rows) == 1 and rows[0]["action"] == "upsert", "手改行写库即入队 upsert"

    # ★关键(审计 H5 核心): 手改行软删 → tombstone 同事务原子入队 delete(不再靠非原子 dual-write)
    db.execute("UPDATE split_rows SET is_deleted=1, updated_at='102.0' WHERE row_id='man-L2-0'")
    rows2 = _pending(db, "split_row")
    assert len(rows2) == 1 and rows2[0]["action"] == "delete", "手改行软删→墓碑原子入队 delete"
    db.close()


# ---- B: triggers installed for every synced table, none for skipped ------
def test_B_triggers_cover_every_synced_table(tmp_path):
    db = open_db(str(tmp_path / "t.db"))  # 触发器在建库时就装好, 不需武装
    all_trg = {
        r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type='trigger'")
    }
    missing = []
    for _etype, mirror in _synced_entities():
        ins, upd = trigger_names(mirror.table)
        for n in (ins, upd):
            if n not in all_trg:
                missing.append(n)
    assert not missing, f"这些镜像表缺触发器(加表没接 outbox): {missing}"

    # 跳过表(split_rows)不该有触发器
    for etype in OUTBOX_SKIP_ENTITIES:
        mirror = MIRROR_ENTITIES.get(etype)
        if mirror is None:
            continue
        ins, upd = trigger_names(mirror.table)
        assert ins not in all_trg and upd not in all_trg, f"{mirror.table} 不该装触发器"
    db.close()


# ---- C: gated by arm flag (no queue when disarmed) -----------------------
def test_C_disarmed_does_not_enqueue(tmp_path):
    db = open_db(str(tmp_path / "t.db"))  # 默认未武装
    assert db.is_outbox_enabled() is False
    db.execute(
        "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
        "VALUES('local','V1','100.0',1,0)"
    )
    assert _pending(db, "vendor_master") == [], "未武装时不该入队(单机/测试零积压)"

    db.set_outbox_enabled(True)
    db.execute(
        "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
        "VALUES('local','V2','100.0',1,0)"
    )
    assert len(_pending(db, "vendor_master")) == 1, "武装后裸写应入队"
    db.close()


# ---- D: suppression blocks enqueue; pull does not ping-pong --------------
def test_D_suppressed_write_and_pull_do_not_enqueue(tmp_path):
    db = _armed_db(tmp_path)
    # suppress_outbox() 区间内裸写 → 不入队
    with db.suppress_outbox() as conn:
        conn.execute(
            "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
            "VALUES('local','SV','100.0',1,0)"
        )
    assert _pending(db, "vendor_master") == [], "抑制区间内不该入队"

    # pull 落地(_write_remote 抑制)→ 本地更新但队列空(防乒乓)
    from costflow.services.sync_engine import SyncEngine

    class _FakeCloud:
        is_configured = True
        is_logged_in = True

        def __init__(self, remote):
            self.remote = remote

        def pull_rows(self, table, since=0.0):
            return [
                dict(r)
                for r in self.remote.get(table, [])
                if float(r.get("updated_at") or 0) >= float(since or 0)
            ]

        def pull_remote_changes(self, progress=None):
            return (0, [])

    remote = {
        "cloud_worker_master": [
            {
                "id": "w1",
                "org_id": "local",
                "worker_name": "张三",
                "updated_at": "500.0",
                "revision": 3,
                "is_deleted": 0,
            }
        ]
    }
    res = SyncEngine(_FakeCloud(remote), db).pull()
    assert res["applied"] == 1
    row = db.fetchone("SELECT worker_name FROM cloud_worker_master WHERE id='w1'")
    assert row["worker_name"] == "张三"  # 落地成功
    assert _pending(db, "worker_master") == [], "pull 落地不该入队(防乒乓回推)"
    db.close()


# ---- E: isolation is the LOCK, not the flag (concurrency) ----------------
def test_E_concurrent_write_blocks_then_enqueues(tmp_path):
    db = _armed_db(tmp_path)
    started = threading.Event()
    done = threading.Event()

    def _other_writer():
        started.set()
        # 这条正常镜像写在主线程的抑制事务持锁期间会阻塞, 直到主线程提交释放锁; 之后(suppress=0)入队。
        db.execute(
            "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
            "VALUES('local','THREADED','100.0',1,0)"
        )
        done.set()

    t = threading.Thread(target=_other_writer)
    with db.transaction(suppress_outbox=True) as conn:
        # 抑制区间内的写(应被抑制)
        conn.execute(
            "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
            "VALUES('local','SUPPRESSED','100.0',1,0)"
        )
        t.start()
        started.wait(2.0)
        time.sleep(0.2)
        # 仍在抑制事务里 → 另一线程被锁挡住, 还没写进去
        assert not done.is_set(), "另一线程不该在抑制事务提交前完成(锁未隔离)"
    t.join(5.0)
    assert done.is_set(), "区间退出后另一线程应完成"

    pend = {r["entity_key"] for r in _pending(db, "vendor_master")}
    assert "THREADED" in pend, "区间外的并发写应正常入队(没被标志误抑制)"
    assert "SUPPRESSED" not in pend, "抑制区间内的写不该入队"
    db.close()


# ---- F: crash self-heal (stuck suppress flag resets on reopen) -----------
def test_F_crash_resets_suppress_flag(tmp_path):
    # 直接用 Database(不走 open_db 的全局缓存)才能在同一文件上「重开」一个新句柄。
    from costflow.db import Database

    path = str(tmp_path / "tf.db")
    db = Database(path)
    db.set_outbox_enabled(True)
    # 模拟崩在抑制区间: 把开关硬卡 '1' 后直接关库(不经正常提交回 0)
    db.execute("UPDATE sync_runtime SET v='1' WHERE k='suppress_outbox'")
    db.close()

    db2 = Database(path)
    db2.set_outbox_enabled(True)
    row = db2.fetchone("SELECT v FROM sync_runtime WHERE k='suppress_outbox'")
    assert row["v"] == "0", "重开库应把抑制开关重置 0(否则入队永久失效)"
    db2.execute(
        "INSERT INTO cloud_vendor_master(org_id, vendor_id, updated_at, revision, is_deleted) "
        "VALUES('local','AFTER','100.0',1,0)"
    )
    assert len(_pending(db2, "vendor_master")) == 1, "崩溃自愈后入队应恢复"
    db2.close()


# ---- coalescing: many edits to same key -> single pending row ------------
def test_queue_coalescing_keeps_one_pending_per_key(tmp_path):
    db = _armed_db(tmp_path)
    dao = SyncQueueDAO(db)
    for _ in range(50):
        dao.enqueue(
            entity_type="vendor_master",
            entity_key="V1",
            action="upsert",
            payload={"org_id": "local", "vendor_id": "V1"},
        )
    assert len(_pending(db, "vendor_master")) == 1, "同键待推应折叠成 1 条(队列有界)"
    db.close()


def test_coalescing_resets_attempts_so_fresh_edit_keeps_full_retry_budget(tmp_path):
    """评审 REAL#1 回归: 一条近 dead 的失败行, 用户再改(折叠)→ attempts 重置 0, 不被一次失败误判 dead。"""
    db = _armed_db(tmp_path)
    dao = SyncQueueDAO(db)
    # DAO 入队路径
    dao.enqueue(
        entity_type="vendor_master",
        entity_key="V1",
        action="upsert",
        payload={"org_id": "local", "vendor_id": "V1"},
    )
    qid = db.fetchone("SELECT id FROM sync_queue WHERE entity_key='V1' AND status='pending'")["id"]
    for _ in range(4):
        dao.mark_failed(int(qid), "transient")
    assert db.fetchone("SELECT attempts FROM sync_queue WHERE id=?", (qid,))["attempts"] == 4
    dao.enqueue(
        entity_type="vendor_master",
        entity_key="V1",
        action="upsert",
        payload={"org_id": "local", "vendor_id": "V1"},
    )
    a = db.fetchone(
        "SELECT attempts, last_error FROM sync_queue WHERE entity_key='V1' AND status='pending'"
    )
    assert a["attempts"] == 0 and a["last_error"] is None, "折叠新改动应重置重试预算"

    # 触发器入队路径同样重置
    now = "100.0"
    db.execute(
        "INSERT INTO cloud_worker_master(id, org_id, worker_name, updated_at, revision, is_deleted) "
        "VALUES('w1','local','a',?,1,0)",
        (now,),
    )
    wqid = db.fetchone("SELECT id FROM sync_queue WHERE entity_key='w1' AND status='pending'")["id"]
    for _ in range(4):
        dao.mark_failed(int(wqid), "transient")
    db.execute("UPDATE cloud_worker_master SET worker_name='b', revision=revision+1 WHERE id='w1'")
    aw = db.fetchone("SELECT attempts FROM sync_queue WHERE entity_key='w1' AND status='pending'")
    assert aw["attempts"] == 0, "触发器折叠路径也应重置 attempts"
    db.close()
