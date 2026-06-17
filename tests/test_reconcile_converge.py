"""同步硬化 第一步 (2026-06-17): 数据对账「一键全量补齐」(reconcile & converge)。

owner: 增量同步只传「改动」, 同步开通前/没接上的**存量**数据永远对不上(对账亮红灯)。本步把对账从
「只量差异」升级成「安全补缺口」: ① 全量 pull 把云端独有的拉下来(LWW 不覆盖本地更新的); ② 只把
「云端仍没有」的本地行上推(纯新增)。**绝不**用可能陈旧的本地行覆盖两边都有的云端行。

契约: ①reset_all_pull_watermarks 清零水位线; ②enqueue_missing_local_rows 只推云端缺的、跳过两边都有的;
③reconcile_and_converge 离线空转; ④端到端: 本地独有→推上去 / 云端独有→拉下来 / 两边都有→不重推。
"""

from __future__ import annotations

from costflow.db import open_db
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.sync_engine import MIRROR_ENTITIES, SyncEngine


class _FakeCloud:
    def __init__(self, remote=None):
        self.is_configured = True
        self.is_logged_in = True
        self.pushed: list = []
        self.remote = remote or {}

    def push_rows(self, table, rows):
        self.pushed.append((table, [dict(r) for r in rows]))
        return len(rows)

    def push_local_changes(self, progress=None):
        return 0

    def pull_rows(self, table, since=0.0):
        return [
            dict(r)
            for r in self.remote.get(table, [])
            if float(r.get("updated_at") or 0) >= float(since or 0)
        ]

    def pull_remote_changes(self, progress=None):
        return (0, [])

    def remote_count(self, table):
        return len(self.remote.get(table, []))


def _add_local_worker(db, wid="w1", name="张三"):
    db.execute(
        "INSERT INTO cloud_worker_master(id, org_id, worker_name, updated_at, revision, is_deleted) "
        "VALUES(?,?,?,?,1,0)",
        (wid, LOCAL_ORG_ID, name, "100.0"),
    )


def _remote_worker(wid="w9", name="李四", ts="200.0"):
    return {
        "id": wid,
        "org_id": LOCAL_ORG_ID,
        "worker_name": name,
        "updated_at": ts,
        "revision": 1,
        "is_deleted": 0,
    }


def test_reset_all_pull_watermarks_zeroes_them(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    eng = SyncEngine(_FakeCloud(), db)
    eng._set_pull_watermark("worker_master", 555.0)
    eng.reset_all_pull_watermarks()
    assert eng._pull_watermark("worker_master") == 0.0
    # 覆盖所有镜像实体, 不只一个。
    for etype in MIRROR_ENTITIES:
        assert eng._pull_watermark(etype) == 0.0
    db.close()


def test_enqueue_missing_pushes_cloud_absent_rows(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_worker(db, "w1")
    eng = SyncEngine(_FakeCloud(), db)  # 云端空 → w1 是云端缺的
    n = eng.enqueue_missing_local_rows()
    assert n == 1
    rows = db.fetchall("SELECT entity_type, entity_key FROM sync_queue")
    assert any(r["entity_type"] == "worker_master" and r["entity_key"] == "w1" for r in rows)
    db.close()


def test_enqueue_missing_skips_rows_present_on_both(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_worker(db, "w1")
    # 云端也有 w1 → 不该入队(避免用可能陈旧的本地覆盖)。
    eng = SyncEngine(_FakeCloud({"cloud_worker_master": [_remote_worker("w1")]}), db)
    n = eng.enqueue_missing_local_rows()
    assert n == 0
    rows = db.fetchall("SELECT COUNT(*) AS c FROM sync_queue WHERE entity_type='worker_master'")
    assert rows[0]["c"] == 0
    db.close()


def test_converge_offline_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    cloud.is_logged_in = False
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "offline"
    db.close()


def test_converge_pushes_local_only_and_pulls_cloud_only(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_worker(db, "w1", "张三")  # 本地独有
    cloud = _FakeCloud({"cloud_worker_master": [_remote_worker("w9", "李四")]})  # 云端独有
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "ok"
    # 本地独有的 w1 被推上去。
    pushed_worker_ids = {
        row["id"] for table, rows in cloud.pushed if table == "cloud_worker_master" for row in rows
    }
    assert "w1" in pushed_worker_ids
    # 云端独有的 w9 被拉下来。
    local_ids = {r["id"] for r in db.fetchall("SELECT id FROM cloud_worker_master")}
    assert "w9" in local_ids and "w1" in local_ids
    db.close()


def test_converge_does_not_repush_rows_on_both_sides(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_worker(db, "w1")
    # 两边都有 w1 → 不该被重推(无陈旧覆盖)。
    cloud = _FakeCloud({"cloud_worker_master": [_remote_worker("w1")]})
    SyncEngine(cloud, db).reconcile_and_converge()
    pushed_worker_ids = {
        row["id"] for table, rows in cloud.pushed if table == "cloud_worker_master" for row in rows
    }
    assert "w1" not in pushed_worker_ids
    db.close()


def test_reconcile_local_count_split_rows_only_manual(tmp_path):
    # 对账只数「该上云的」拆分行(手动 is_user_modified=1); 自动行各机重算不上云, 不算进对账,
    # 否则本机数万自动行 vs 云端永远对不上 = 假红灯。
    from costflow.db import SplitRowDAO
    from costflow.services.reconcile import _local_count

    db = open_db(str(tmp_path / "t.db"))
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "m1",
            "record_id": 1,
            "level": 3,
            "sort_order": 0,
            "cost_code": "x",
            "split_amount": 1.0,
            "is_user_modified": 1,
        }
    )
    for i in range(5):
        SplitRowDAO(db).upsert_one(
            {
                "row_id": f"a{i}",
                "record_id": 1,
                "level": 3,
                "sort_order": i + 1,
                "cost_code": "x",
                "split_amount": 1.0,
                "is_user_modified": 0,
            }
        )
    assert _local_count(db, "split_rows") == 1  # 只数手动行, 5 条自动行不算
    db.close()


def test_enqueue_missing_only_pushes_manual_split_rows(tmp_path):
    # 铁律: split_rows 只同步用户手改行(is_user_modified=1); 自动拆分行各机重算、绝不上云。
    # 补缺口同样只补手动行。
    from costflow.db import SplitRowDAO

    db = open_db(str(tmp_path / "t.db"))
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "r-man",
            "record_id": 1,
            "level": 3,
            "sort_order": 0,
            "cost_code": "06-11-0010",
            "split_amount": 1.0,
            "is_user_modified": 1,
        }
    )
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "r-auto",
            "record_id": 1,
            "level": 3,
            "sort_order": 1,
            "cost_code": "06-11-0010",
            "split_amount": 2.0,
            "is_user_modified": 0,
        }
    )
    SyncEngine(_FakeCloud(), db).enqueue_missing_local_rows()  # 云端空
    keys = {
        r["entity_key"]
        for r in db.fetchall("SELECT entity_key FROM sync_queue WHERE entity_type='split_row'")
    }
    assert keys == {"r-man"}  # 只手动行入队, 自动行 r-auto 不入队
    db.close()


def test_converge_if_needed_offline_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    cloud.is_logged_in = False
    res = SyncEngine(cloud, db).converge_if_needed()
    assert res.get("status") == "offline"
    db.close()


def test_converge_if_needed_aligned_skips_converge(tmp_path):
    # 本机与云端都为空 → 各表行数一致 → 只做普通增量 sync, 不跑补齐(轻量)。
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).converge_if_needed()
    assert res.get("status") == "aligned" and res.get("converged") is False
    # 没有任何镜像行被推(对齐时不补缺)。
    assert all(table != "cloud_worker_master" for table, _rows in cloud.pushed)
    db.close()


def test_converge_if_needed_mismatch_triggers_converge(tmp_path):
    # 本机有 w1、云端没有 → 行数对不上 → 自动跑安全补齐, 把 w1 推上去。
    db = open_db(str(tmp_path / "t.db"))
    _add_local_worker(db, "w1")
    cloud = _FakeCloud()  # 云端空 → worker_master 1 vs 0 对不上
    res = SyncEngine(cloud, db).converge_if_needed()
    assert res.get("status") == "converged" and res.get("converged") is True
    pushed_worker_ids = {
        row["id"] for table, rows in cloud.pushed if table == "cloud_worker_master" for row in rows
    }
    assert "w1" in pushed_worker_ids
    db.close()
