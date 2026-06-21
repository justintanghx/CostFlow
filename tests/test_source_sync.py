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

    def fetch_one(self, table, **eq):
        for r in self.server.tables.get(table, {}).values():
            if all(str(r.get(k)) == str(v) for k, v in eq.items()):
                return dict(r)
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


def test_sync_engine_wires_source_push_and_pull(tmp_path):
    """SyncEngine.push/pull 把源数据整批通道接上: push 报 source_pushed, pull 报 source_applied。"""
    from costflow.services.sync_engine import SyncEngine

    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    _seed_source(a, "speed_lark", 3)
    push_res = SyncEngine(FakeCloud(server, user_id="alice"), a).push()
    assert push_res["source_pushed"] == 1

    b = Database(str(tmp_path / "b.db"))
    pull_res = SyncEngine(FakeCloud(server, user_id="bob"), b).pull()
    assert pull_res["source_applied"] == ["speed_lark"]
    assert FlowTransactionDAO(b).count() == 3
    db_close(a, b)


def db_close(*dbs):
    for d in dbs:
        d.close()
