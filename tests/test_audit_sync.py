"""审计重做 Step2: 审计账上云(追加型, 按 uid 去重, 绝不 LWW 覆盖, 仅传播「已恢复」标记)。

一人改 → 推云 → 别机拉到去重追加 → 各机汇总全员的改动 + 单元格历史。
"""

from __future__ import annotations

import pytest

from costflow.db import AuditLogDAO, ChangeLogDAO, Database
from costflow.services.audit_sync import AUDIT_TABLE, AuditSyncService

pytestmark = pytest.mark.sync


class FakeServer:
    """共享「服务器」: 表 → {(org_id, uid): row}; 写入时盖单调递增 updated_at(仿 A2 服务器时间)。"""

    def __init__(self):
        self.tables: dict = {}
        self.clock = 1000.0

    def upsert(self, table, row):
        self.clock += 1.0
        row = dict(row)
        row["updated_at"] = str(self.clock)
        self.tables.setdefault(table, {})[(row.get("org_id"), row.get("uid"))] = row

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
        return [dict(r) for r in self.server.rows_since(table, since)]

    def fetch_one(self, table, **eq):
        for r in self.server.tables.get(table, {}).values():
            if all(str(r.get(k)) == str(v) for k, v in eq.items()):
                return dict(r)
        return None

    def push_local_changes(self, progress=None):
        return 0

    def pull_remote_changes(self, progress=None):
        return (0, [])


def _cell_uid(db, entity_key, field):
    r = db.fetchone(
        "SELECT uid FROM audit_log WHERE entity_key=? AND field_key=?", (entity_key, field)
    )
    return r["uid"] if r else None


def test_push_marks_synced_and_skips_resend(tmp_path):
    db = Database(str(tmp_path / "a.db"))
    ChangeLogDAO(db).log_modify(
        entity_type="cell", entity_key="7", field_key="payee", old_value="A", new_value="B"
    )
    cloud = FakeCloud(FakeServer())
    svc = AuditSyncService(cloud, db)
    assert svc.push()["pushed"] == 1
    # 推过即 synced=1; 再 push 无新行。
    assert db.fetchone("SELECT synced FROM audit_log WHERE entity_key='7'")["synced"] == 1
    assert svc.push()["pushed"] == 0
    db.close()


def test_roundtrip_other_machine_dedups_by_uid(tmp_path):
    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    b = Database(str(tmp_path / "b.db"))
    ChangeLogDAO(a).log_modify(
        entity_type="cell",
        entity_key="7",
        field_key="payee",
        old_value="A",
        new_value="B",
        created_by="alice",
    )
    AuditSyncService(FakeCloud(server), a).push()
    bsvc = AuditSyncService(FakeCloud(server), b)
    # B 第一次拉 → 追加 1 条; 再拉 → 去重(0 条)。
    assert bsvc.pull()["inserted"] == 1
    assert bsvc.pull()["inserted"] == 0
    row = b.fetchone("SELECT * FROM audit_log WHERE entity_key='7'")
    assert (row["old_value"], row["new_value"], row["created_by"]) == ("A", "B", "alice")
    assert row["synced"] == 1  # 拉来的不回推
    a.close()
    b.close()


def test_pull_is_append_only_never_overwrites_values(tmp_path):
    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    b = Database(str(tmp_path / "b.db"))
    ChangeLogDAO(a).log_modify(
        entity_type="cell", entity_key="7", field_key="payee", old_value="A", new_value="B"
    )
    AuditSyncService(FakeCloud(server), a).push()
    uid = _cell_uid(a, "7", "payee")
    bsvc = AuditSyncService(FakeCloud(server), b)
    bsvc.pull()
    # 模拟云端该 uid 的值被改(异常场景) + 时间戳变新 → B 再拉绝不覆盖本地原值。
    server.tables[AUDIT_TABLE][("local", uid)]["new_value"] = "TAMPERED"
    server.clock += 5
    server.tables[AUDIT_TABLE][("local", uid)]["updated_at"] = str(server.clock)
    bsvc.pull()
    assert b.fetchone("SELECT new_value FROM audit_log WHERE entity_key='7'")["new_value"] == "B"
    a.close()
    b.close()


def test_restore_flag_propagates_cross_machine(tmp_path):
    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    b = Database(str(tmp_path / "b.db"))
    alog = ChangeLogDAO(a)
    del_id = alog.log_delete(
        entity_type="vendor", entity_key="V1", payload={"label": "Acme"}, created_by="alice"
    )
    AuditSyncService(FakeCloud(server), a).push()
    bsvc = AuditSyncService(FakeCloud(server), b)
    bsvc.pull()
    bdel = b.fetchone(
        "SELECT id, restored_at FROM audit_log WHERE entity_key='V1' AND action='delete'"
    )
    assert bdel is not None and bdel["restored_at"] is None  # B 先看到「可恢复」

    # A 恢复了它 → 删除记录补 restored_at(+ synced=0 再推) + 追加一条 restore 事件。
    alog.log_restore(del_id, restored_by="bob")
    AuditSyncService(FakeCloud(server), a).push()
    res = bsvc.pull()
    assert res["restored"] == 1  # B 的删除记录被补上「已恢复」
    assert res["inserted"] == 1  # restore 事件作为新行追加
    assert (
        b.fetchone("SELECT restored_at FROM audit_log WHERE entity_key='V1' AND action='delete'")[
            "restored_at"
        ]
        is not None
    )
    a.close()
    b.close()


def test_sync_engine_wires_audit_push_and_pull(tmp_path):
    from costflow.services.sync_engine import SyncEngine

    server = FakeServer()
    a = Database(str(tmp_path / "a.db"))
    b = Database(str(tmp_path / "b.db"))
    AuditLogDAO(a).append(
        entity_type="cell",
        entity_key="9",
        action="modify",
        field_key="amount",
        old_value="1",
        new_value="2",
    )
    pushed = SyncEngine(FakeCloud(server), a).push()
    assert pushed["audit_pushed"] == 1
    pulled = SyncEngine(FakeCloud(server), b).pull()
    assert pulled["audit_inserted"] == 1
    a.close()
    b.close()


def test_pull_offline_when_table_missing(tmp_path):
    db = Database(str(tmp_path / "b.db"))

    class Missing(FakeCloud):
        def pull_rows(self, table, since=0.0):
            raise RuntimeError("relation cloud_audit_log does not exist")

    res = AuditSyncService(Missing(FakeServer()), db).pull()
    assert res == {"inserted": 0, "restored": 0}  # 服务器未建表 → 静默空转
    db.close()
