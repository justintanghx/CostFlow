"""M4.3 源数据整批同步: 一人导入 → 推云 → 别机拉取整批替换本地, 含幂等 + 防 ping-pong。"""

from __future__ import annotations

from costflow.db import Database, FlowTransactionDAO
from costflow.services.source_sync import SOURCE_BATCH_TABLE, SourceSyncService


class FakeServer:
    """共享的「服务器」: 表名 → {(org_id, source_key): row}; 写入时盖单调递增的 updated_at(仿 A2)。"""

    def __init__(self):
        self.tables: dict = {}
        self.clock = 1000.0

    def upsert(self, table, row):
        self.clock += 1.0
        row = dict(row)
        row["updated_at"] = str(self.clock)  # 服务器统一盖时间(A2)
        self.tables.setdefault(table, {})[(row.get("org_id"), row.get("source_key"))] = row

    def rows_since(self, table, since):
        return [
            r for r in self.tables.get(table, {}).values() if float(r.get("updated_at", 0)) >= since
        ]


class FakeCloud:
    def __init__(self, server, *, user_id="u1", configured=True, logged_in=True):
        self.server = server
        self._user_id = user_id
        self.is_configured = configured
        self.is_logged_in = logged_in
        self.push_calls = 0

    def push_rows(self, table, rows):
        self.push_calls += 1
        for r in rows:
            self.server.upsert(table, r)

    def pull_rows(self, table, since=0.0):
        return self.server.rows_since(table, since)

    def pull_rows_columns(self, table, since=0.0, columns=("*",), *, page_size=1000, order_by=()):
        rows = self.server.rows_since(table, since)
        if "*" in columns:
            return [dict(r) for r in rows]
        return [{c: r.get(c) for c in columns} for r in rows]

    def fetch_one(self, table, *, columns=("*",), **eq):
        for r in self.server.tables.get(table, {}).values():
            if all(str(r.get(k)) == str(v) for k, v in eq.items()):
                if "*" in columns:
                    return dict(r)
                return {c: r.get(c) for c in columns}
        return None

    # 车道 A(cell_state)桩 —— SyncEngine.push/pull 末尾会调一次, 这里空实现。
    def push_local_changes(self, progress=None):
        return 0

    def pull_remote_changes(self, progress=None):
        return (0, [])


def _seed_source(db, source_key, n, *, base_ts=10.0):
    rows = [
        {
            "record_key": f"{source_key}-{i}",
            "source_key": source_key,
            "amount": str(100 + i),
            "payee": f"Vendor {i}",
            "source_row": i,
            "updated_at": str(base_ts + i),
            "imported_at": str(base_ts),
        }
        for i in range(n)
    ]
    FlowTransactionDAO(db).replace_source(source_key, rows)


def test_push_skips_when_unchanged(tmp_path):
    server = FakeServer()
    db = Database(str(tmp_path / "a.db"))
    _seed_source(db, "speed_lark", 5)
    cloud = FakeCloud(server)
    svc = SourceSyncService(cloud, db)
    r1 = svc.push()
    assert r1["pushed"] == 1
    assert SOURCE_BATCH_TABLE in server.tables
    # 没改 → 第二次 push 跳过, 不重复推。
    r2 = svc.push()
    assert r2 == {"pushed": 0, "skipped": 1}
    assert cloud.push_calls == 1
    db.close()


def test_push_repushes_when_source_changes(tmp_path):
    server = FakeServer()
    db = Database(str(tmp_path / "a.db"))
    _seed_source(db, "speed_lark", 3)
    svc = SourceSyncService(FakeCloud(server), db)
    svc.push()
    # 重新导入(行数/内容变) → 廉价签名变 → 再推。
    _seed_source(db, "speed_lark", 6, base_ts=20.0)
    assert svc.push()["pushed"] == 1
    db.close()


def test_roundtrip_other_machine_pulls_and_replaces(tmp_path):
    server = FakeServer()
    # A 机导入并推。
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "speed_lark", 4)
    SourceSyncService(FakeCloud(server, user_id="alice"), a).push()
    # B 机原本没有这个源。
    b = Database(str(tmp_path / "b.db"))
    assert FlowTransactionDAO(b).count() == 0
    b_svc = SourceSyncService(FakeCloud(server, user_id="bob"), b)
    res = b_svc.pull()
    assert res["applied"] == ["speed_lark"]
    # B 机现在有了 A 机的整批源数据(基础列逐字一致)。
    a_rows = {r["record_key"]: r["amount"] for r in FlowTransactionDAO(a).all_rows()}
    b_rows = {r["record_key"]: r["amount"] for r in FlowTransactionDAO(b).all_rows()}
    assert a_rows == b_rows and len(b_rows) == 4
    # 再拉一次(内容没变)→ 不重复应用。
    assert b_svc.pull()["applied"] == []
    db_close(a, b)


def test_no_pingpong_after_pull(tmp_path):
    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "ramp", 3)
    SourceSyncService(FakeCloud(server, user_id="alice"), a).push()
    b = Database(str(tmp_path / "b.db"))
    b_cloud = FakeCloud(server, user_id="bob")
    b_svc = SourceSyncService(b_cloud, b)
    b_svc.pull()
    # B 应用后再 push: 数据正是刚拉来的 → 不把它又推回去(防 ping-pong)。
    assert b_svc.push() == {"pushed": 0, "skipped": 1}
    db_close(a, b)


def test_pull_offline_when_table_missing(tmp_path):
    server = FakeServer()  # 服务器还没建 cloud_source_batches 表
    db = Database(str(tmp_path / "a.db"))

    class _NoTableCloud(FakeCloud):
        def pull_rows_columns(
            self, table, since=0.0, columns=("*",), *, page_size=1000, order_by=()
        ):
            raise RuntimeError("relation does not exist")

    res = SourceSyncService(_NoTableCloud(server), db).pull()
    assert res == {"applied": [], "skipped": 0}  # 静默空转, 不报错
    db.close()


def test_sync_engine_does_not_auto_publish_source_cache(tmp_path):
    """SyncEngine.push must not scan local flow_transactions and publish source batches."""
    from costflow.services.sync_engine import SyncEngine

    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "speed_lark", 3)
    push_res = SyncEngine(FakeCloud(server, user_id="alice"), a).push()
    assert push_res["source_pushed"] == 0
    assert push_res["source_background_push_disabled"] is True
    assert push_res["push_skipped_reason"] == "background_source_publish_disabled"
    assert SOURCE_BATCH_TABLE not in server.tables

    b = Database(str(tmp_path / "b.db"))
    pull_res = SyncEngine(FakeCloud(server, user_id="bob"), b).pull()
    assert pull_res["source_applied"] == []
    assert FlowTransactionDAO(b).count() == 0
    db_close(a, b)


def test_push_blocked_when_cloud_diverged_stale(tmp_path):
    """#62 陈旧守卫: 慢机用旧源整批盖不掉云端较新源(CAS: 云端现值≠我方上次同步态 → 拒推 + 落冲突)。"""
    from costflow.db import ConflictLogDAO

    server = FakeServer()
    # A 机导入并推「新」源(5 行)。云端 = A 的版本。
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "speed_lark", 5)
    SourceSyncService(FakeCloud(server, user_id="alice"), a).push()
    cloud_hash_before = server.tables[SOURCE_BATCH_TABLE][("local", "speed_lark")]["content_hash"]

    # B 机本地有「旧」源(3 行, 内容不同), 且从未与云端同步过(srcsync_hash 为空)→ 模拟慢机/离线。
    b = Database(str(tmp_path / "b.db"))
    _seed_source(b, "speed_lark", 3, base_ts=1.0)
    b_cloud = FakeCloud(server, user_id="bob")
    res = SourceSyncService(b_cloud, b).push()

    assert res["pushed"] == 0, "云端已被他人推进 → B 不得整批覆盖"
    assert res.get("stale_blocked") == 1
    assert b_cloud.push_calls == 0, "CAS 拦截 → 根本没发 push_rows"
    cloud_hash_after = server.tables[SOURCE_BATCH_TABLE][("local", "speed_lark")]["content_hash"]
    assert cloud_hash_after == cloud_hash_before, "云端仍是 A 的新源, 没被旧源盖掉"
    assert ConflictLogDAO(b).has_unresolved("source_batch", "speed_lark"), (
        "分叉应落冲突告知, 不静默丢"
    )
    db_close(a, b)


def test_stale_block_conflict_deduped(tmp_path):
    """连续多轮被陈旧守卫拦截 → 冲突只记一条(去重), 不每 20s 刷屏。"""
    from costflow.db import ConflictLogDAO

    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "ramp", 4)
    SourceSyncService(FakeCloud(server, user_id="alice"), a).push()
    b = Database(str(tmp_path / "b.db"))
    _seed_source(b, "ramp", 2, base_ts=1.0)
    svc = SourceSyncService(FakeCloud(server, user_id="bob"), b)
    svc.push()
    svc.push()
    svc.push()
    n = b.fetchone(
        "SELECT COUNT(*) AS n FROM conflict_log WHERE entity_type='source_batch' AND entity_key='ramp'"
    )["n"]
    assert n == 1, "同一源的陈旧冲突应去重为一条"
    assert ConflictLogDAO(b).has_unresolved("source_batch", "ramp")
    db_close(a, b)


def test_push_allowed_after_pull_converges(tmp_path):
    """收敛后可正常推进: B 先拉到云端最新, 再本地新导入 → CAS 通过(云端==我方已同步态)→ 推上去。"""
    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "speed_lark", 4)
    SourceSyncService(FakeCloud(server, user_id="alice"), a).push()

    b = Database(str(tmp_path / "b.db"))
    b_cloud = FakeCloud(server, user_id="bob")
    b_svc = SourceSyncService(b_cloud, b)
    b_svc.pull()  # B 先收敛到云端最新(srcsync_hash = 云端现值)
    # B 在云端最新之上做了真实新导入(7 行)→ 应允许推。
    _seed_source(b, "speed_lark", 7, base_ts=50.0)
    res = b_svc.push()
    assert res["pushed"] == 1, "在最新已知云态之上的新导入应允许推进"
    assert (
        b.fetchone("SELECT COUNT(*) AS n FROM conflict_log WHERE entity_type='source_batch'")["n"]
        == 0
    ), "正常推进不应产生冲突"
    db_close(a, b)


def test_push_first_time_not_blocked_when_cloud_empty(tmp_path):
    """云端尚无此源(首推)→ CAS 不拦(cloud_hash=''), 正常推。"""
    server = FakeServer()
    b = Database(str(tmp_path / "b.db"))
    _seed_source(b, "payment", 3)
    res = SourceSyncService(FakeCloud(server, user_id="bob"), b).push()
    assert res["pushed"] == 1 and "stale_blocked" not in res
    db_close(b)


def test_push_skips_when_cloud_hash_unreadable(tmp_path):
    """取不到云端现值(网络/未建表)→ 保守跳过本轮 push(不盲推、不丢), 下轮重试。"""
    server = FakeServer()
    # 先让云端有一个「别人的」版本(否则 cloud_hash='' 会判为首推放行)。
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "ramp", 4)
    SourceSyncService(FakeCloud(server, user_id="alice"), a).push()

    class _FetchFailsCloud(FakeCloud):
        def fetch_one(self, table, *, columns=("*",), **eq):
            raise RuntimeError("network down")

    b = Database(str(tmp_path / "b.db"))
    _seed_source(b, "ramp", 2, base_ts=1.0)
    b_cloud = _FetchFailsCloud(server, user_id="bob")
    res = SourceSyncService(b_cloud, b).push()
    assert res["pushed"] == 0 and res["skipped"] == 1
    assert b_cloud.push_calls == 0, "读不到云端现值时不得盲推(可能盖新)"
    db_close(a, b)


def db_close(*dbs):
    for d in dbs:
        d.close()
