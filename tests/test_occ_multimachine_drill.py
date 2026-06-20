"""同步根治 第3层 多机 OCC 演练 —— 证明「先改后改」无静默丢: 后改赢 + 先改值留底。

owner 选定策略「后改的赢, 但留底可查」。本演练用一个**在 Python 里复刻服务器 OCC**(拒 NEW.revision
≤ 库存 revision)的假服务器 + 两台机(两个独立本地库共享同一服务器状态), 离线各改同一行后联网:
- A 先推成功(服务器=A 的值);
- B(还在旧版本)推被拒 → 客户端握手: 重拉看到 A 的值、把它写进 conflict_log 留底、本地提版保留 B 的内容、
  重推成功 → **服务器最终=B 的值(后改赢)**, B 的收件箱有 A 的旧值(无静默丢)。
- 顺序场景(B 先拉到 A 的值再编辑)→ 干净收敛、无冲突。
- 内容相同只是版本落后 → adopt 对齐版本号, 不误记冲突。
"""

from __future__ import annotations

from costflow.db import ConflictLogDAO, Database
from costflow.services.sync_engine import SyncEngine


class _OccCloud:
    """复刻服务器: 按表存行; push 时 NEW.revision 必须 > 库存(否则 raise 'stale write (occ)')。"""

    is_configured = True
    is_logged_in = True

    def __init__(self, key_cols_by_table):
        self.kc = key_cols_by_table  # table -> key cols tuple
        self.tables: dict = {}  # table -> {key_tuple: row}

    def _k(self, table, row):
        return tuple(str(row.get(c)) for c in self.kc[table])

    def push_rows(self, table, rows):
        store = self.tables.setdefault(table, {})
        for r in rows:
            k = self._k(table, r)
            cur = store.get(k)
            if cur is not None and int(r.get("revision") or 0) <= int(cur.get("revision") or 0):
                raise RuntimeError(f"stale write (occ): {table} {k}")
            store[k] = dict(r)
        return len(rows)

    def pull_rows(self, table, since=0.0):
        return [dict(r) for r in self.tables.get(table, {}).values()]

    def fetch_one(self, table, **eq):
        store = self.tables.get(table, {})
        k = tuple(str(eq.get(c)) for c in self.kc[table])
        r = store.get(k)
        return dict(r) if r else None

    def pull_remote_changes(self, progress=None):
        return (0, [])

    def push_local_changes(self, progress=None):
        return 0


def _machine(tmp_path, name):
    db = Database(str(tmp_path / name))
    db.set_outbox_enabled(True)
    return db


def _edit_worker(db, name):
    db.execute(
        "UPDATE cloud_worker_master SET worker_name=?, revision=revision+1, updated_at=? "
        "WHERE id='w1'",
        (name, "9.0"),
    )


def _server_name(server):
    return server.tables["cloud_worker_master"][("w1",)]["worker_name"]


def _seed_server(server):
    server.tables["cloud_worker_master"] = {
        ("w1",): {
            "id": "w1",
            "org_id": "local",
            "worker_name": "orig",
            "updated_at": "1.0",
            "revision": 1,
            "is_deleted": 0,
        }
    }


def _drain_push(engine, rounds=4):
    for _ in range(rounds):
        engine.push()


def test_concurrent_edit_later_writer_wins_with_audit_trail(tmp_path):
    server = _OccCloud({"cloud_worker_master": ("id",)})
    _seed_server(server)

    dbA = _machine(tmp_path, "A.db")
    dbB = _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(server, dbA), SyncEngine(server, dbB)

    # 两台都先拉到 rev1(离线编辑前的共同起点)
    engA.pull()
    engB.pull()
    assert dbA.fetchone("SELECT revision FROM cloud_worker_master WHERE id='w1'")["revision"] == 1
    assert dbB.fetchone("SELECT revision FROM cloud_worker_master WHERE id='w1'")["revision"] == 1

    # A 先改先推 → 服务器 = A 的值(rev2)
    _edit_worker(dbA, "A-edit")
    _drain_push(engA)
    assert _server_name(server) == "A-edit"
    assert server.tables["cloud_worker_master"][("w1",)]["revision"] == 2

    # B(还在 rev1)改 → rev2 → 推被拒 → 握手(留底 + 提版)→ 重推 → 后改赢
    _edit_worker(dbB, "B-edit")
    _drain_push(engB)

    # 后改者 B 为准
    assert _server_name(server) == "B-edit", "后改者应赢"
    assert server.tables["cloud_worker_master"][("w1",)]["revision"] >= 3

    # B 的收件箱留底了被覆盖的先改值(A-edit), 无静默丢
    conflicts = ConflictLogDAO(dbB).unresolved()
    assert len(conflicts) == 1, conflicts
    c = conflicts[0]
    assert c["entity_type"] == "worker_master" and c["entity_key"] == "w1"
    assert "A-edit" in (c.get("payload_json") or ""), "先改值应留底可查"

    # A 此后再拉, 看到 B 的最终值, 收敛
    engA.pull()
    assert (
        dbA.fetchone("SELECT worker_name FROM cloud_worker_master WHERE id='w1'")["worker_name"]
        == "B-edit"
    )
    dbA.close()
    dbB.close()


def test_sequential_edit_after_pull_no_conflict(tmp_path):
    """B 先拉到 A 的值再编辑 → 版本递增、干净收敛、无冲突。"""
    server = _OccCloud({"cloud_worker_master": ("id",)})
    _seed_server(server)
    dbA = _machine(tmp_path, "A2.db")
    dbB = _machine(tmp_path, "B2.db")
    engA, engB = SyncEngine(server, dbA), SyncEngine(server, dbB)

    engA.pull()
    _edit_worker(dbA, "A-edit")
    _drain_push(engA)

    # B 先拉到 A 的值(rev2)再改 → rev3 → 推成功, 无冲突
    engB.pull()
    _edit_worker(dbB, "B-edit")
    _drain_push(engB)
    assert _server_name(server) == "B-edit"
    assert ConflictLogDAO(dbB).unresolved_count() == 0, "顺序编辑不该有冲突"
    dbA.close()
    dbB.close()


def test_occ_adopt_when_content_same(tmp_path):
    """内容相同只是本地版本落后 → 握手只对齐版本号(adopt), 不误记冲突。"""
    server = _OccCloud({"cloud_worker_master": ("id",)})
    _seed_server(server)
    dbA = _machine(tmp_path, "A3.db")
    dbB = _machine(tmp_path, "B3.db")
    engA, engB = SyncEngine(server, dbA), SyncEngine(server, dbB)

    engA.pull()
    engB.pull()
    # A 改成 X 并推上(服务器 rev2 = "same")
    _edit_worker(dbA, "same")
    _drain_push(engA)

    # B 也改成**相同内容** "same"(rev2)→ 推被拒(2<=2)→ 握手发现内容一致 → adopt rev2, 不留冲突
    _edit_worker(dbB, "same")
    _drain_push(engB)
    assert ConflictLogDAO(dbB).unresolved_count() == 0, "内容相同不该记冲突"
    assert dbB.fetchone("SELECT revision FROM cloud_worker_master WHERE id='w1'")["revision"] == 2
    dbA.close()
    dbB.close()
