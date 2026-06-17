"""全量上云 Part 2 (2026-06-17): 用户**手动改过的**拆分行(is_user_modified=1)上云同步。

要点(契约): ① split_rows 注册进 MIRROR_ENTITIES, 键=row_id; ② 手动行 push 完整行; ③ 软删 tombstone
(is_deleted=1)随同步走; ④ pull 落地手动行且报 split_applied, 落地行 is_user_modified=1 → 扛过重算冻结;
⑤ hydrate/读取排除 tombstone; ⑥ insert_child 新行 row_id 用 uuid 后缀(跨机唯一); ⑦ 写入器总带
org_id='local'+is_deleted=0; ⑧ 只手动行入队(自动行不入队)。
"""

from __future__ import annotations

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import SplitRowDAO, SyncQueueDAO, open_db
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.services.sync_engine import MIRROR_ENTITIES, SyncEngine
from costflow.split_engine import SplitEngine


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


def _manual_row(db, row_id="42-L3-aa11", record_id=42, is_deleted=0):
    SplitRowDAO(db).upsert_one(
        {
            "row_id": row_id,
            "record_id": record_id,
            "level": 3,
            "sort_order": 0,
            "cost_code": "06-11-0010",
            "split_amount": 123.0,
            "is_user_modified": 1,
        }
    )
    if is_deleted:
        db.execute("UPDATE split_rows SET is_deleted=1 WHERE row_id=?", (row_id,))


def test_split_row_registered():
    m = MIRROR_ENTITIES.get("split_row")
    assert m is not None and m.table == "split_rows" and m.key_cols == ("row_id",)


def test_writers_stamp_org_and_not_deleted(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _manual_row(db)
    r = db.fetchone("SELECT org_id, is_deleted FROM split_rows WHERE row_id='42-L3-aa11'")
    assert r["org_id"] == "local" and r["is_deleted"] == 0
    db.close()


def test_manual_row_pushes_full_row(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _manual_row(db)
    SyncQueueDAO(db).enqueue(
        entity_type="split_row",
        entity_key="42-L3-aa11",
        action="upsert",
        payload={"org_id": "local", "row_id": "42-L3-aa11"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1 and res["failed"] == 0
    table, rows = cloud.pushed[0]
    assert table == "split_rows"
    assert rows[0]["row_id"] == "42-L3-aa11" and rows[0]["split_amount"] == 123.0
    assert rows[0]["is_user_modified"] == 1
    db.close()


def test_soft_delete_tombstone_travels(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _manual_row(db, is_deleted=1)
    SyncQueueDAO(db).enqueue(
        entity_type="split_row",
        entity_key="42-L3-aa11",
        action="upsert",  # 软删走同一 upsert 通道
        payload={"org_id": "local", "row_id": "42-L3-aa11"},
    )
    cloud = _FakeCloud()
    SyncEngine(cloud, db).push()
    _table, rows = cloud.pushed[0]
    assert rows[0]["is_deleted"] == 1  # tombstone 推上去, 别机据此删
    db.close()


def test_pull_lands_manual_row_and_reports_split_applied(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    remote = {
        "split_rows": [
            {
                "org_id": "local",
                "row_id": "99-L3-bb22",
                "record_id": 99,
                "level": 3,
                "sort_order": 0,
                "cost_code": "06-11-0010",
                "split_amount": 555.0,
                "is_user_modified": 1,
                "updated_at": "50.0",
                "is_deleted": 0,
            }
        ]
    }
    res = SyncEngine(_FakeCloud(remote), db).pull()
    assert res.get("split_applied") == 1
    row = db.fetchone(
        "SELECT split_amount, is_user_modified FROM split_rows WHERE row_id='99-L3-bb22'"
    )
    assert row is not None and row["split_amount"] == 555.0
    # 落地行 is_user_modified=1 → 重算时整 record 冻结, 不被当自动行删(扛过重拆)。
    assert row["is_user_modified"] == 1
    db.close()


def test_hydrate_excludes_tombstone(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _manual_row(db, row_id="42-L3-live")
    _manual_row(db, row_id="42-L3-dead", is_deleted=1)
    ids = {str(r["row_id"]) for r in SplitRowDAO(db).all_rows()}
    assert "42-L3-live" in ids and "42-L3-dead" not in ids
    ids2 = {str(r["row_id"]) for r in SplitRowDAO(db).for_record(42)}
    assert "42-L3-live" in ids2 and "42-L3-dead" not in ids2
    db.close()


def _engine():
    proj = ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])
    idx = CostCodeIndex([CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工")])
    return SplitEngine(proj, idx)


def _rec(rid=42):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": "100",
        "flow_type": "Speed Lark",
        "status": "Approved",
        "sw_cost_code": "06-11-0010",
    }
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


def test_insert_child_rowid_is_uuid_and_unique():
    eng = _engine()
    rec = _rec()
    eng.auto_split(rec)
    parent_id = next(iter(eng.rows_by_record[rec.record_id])).row_id
    a = eng.insert_child(parent_id)
    b = eng.insert_child(parent_id)
    assert a is not None and b is not None
    # 不再是本机递增的 "-L3-0"/"-L3-1"; 两次插入 row_id 不同(uuid 后缀 → 跨机唯一)。
    assert a.row_id != b.row_id
    assert a.row_id.startswith(f"{rec.record_id}-L3-") and not a.row_id.endswith("-L3-0")
    assert a.is_user_modified and b.is_user_modified


def test_enqueue_only_manual_rows(tmp_path):
    from costflow.app.controllers.persistence import PersistenceMixin

    db = open_db(str(tmp_path / "t.db"))
    # 一条手动行 + 一条自动行, 同一 record。
    _manual_row(db, row_id="42-L3-man", record_id=42)
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "42-L1",
            "record_id": 42,
            "level": 1,
            "sort_order": 0,
            "cost_code": "06",
            "split_amount": 100.0,
            "is_user_modified": 0,
        }
    )

    class _Stub(PersistenceMixin):
        def __init__(self, db):
            self._costflow_db = db
            self.calls = []

        def _v2_enqueue_sync(self, etype, key, payload):
            self.calls.append((etype, key, payload))

    stub = _Stub(db)
    stub._v2_enqueue_split_rows([42])
    keys = {k for _e, k, _p in stub.calls}
    assert keys == {"42-L3-man"}  # 只手动行入队, 自动行 42-L1 不入队
    assert all(e == "split_row" for e, _k, _p in stub.calls)
    db.close()
