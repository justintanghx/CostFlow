"""同步根治 第3层 多机 OCC 演练 —— 云端权威显示 + 本地草稿留底。

当前策略: 云端当前版本为显示权威, 旧本地写不自动覆盖云端; 本地草稿留在冲突箱。显式选择
「用我的覆盖云端」才会提交 revision+1。本演练用一个**在 Python 里复刻服务器 OCC**(拒 NEW.revision
≤ 库存 revision)的假服务器 + 两台机(两个独立本地库共享同一服务器状态), 离线各改同一行后联网:
- A 先推成功(服务器=A 的值);
- B(还在旧版本)推被拒 → 客户端采用 A 的云端值显示, B 的本地草稿进 conflict_log;
- 用户显式覆盖后, B 的草稿才作为新 revision 推到服务器。
- 顺序场景(B 先拉到 A 的值再编辑)→ 干净收敛、无冲突。
- 内容相同只是版本落后 → adopt 对齐版本号, 不误记冲突。
"""

from __future__ import annotations

import pytest

from costflow.db import ConflictLogDAO, Database
from costflow.services.conflict_resolution import force_local_over_cloud
from costflow.services.sync_engine import SyncEngine

pytestmark = pytest.mark.slow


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


def test_concurrent_edit_cloud_wins_until_explicit_overwrite(tmp_path):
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

    # B(还在 rev1)改 → rev2 → 推被拒 → 云端版本显示为准, B 的本地草稿进冲突箱。
    _edit_worker(dbB, "B-edit")
    _drain_push(engB)

    assert _server_name(server) == "A-edit", "旧本地写不能自动覆盖云端新版本"
    assert server.tables["cloud_worker_master"][("w1",)]["revision"] == 2
    assert (
        dbB.fetchone("SELECT worker_name FROM cloud_worker_master WHERE id='w1'")["worker_name"]
        == "A-edit"
    )

    # B 的本地草稿留在冲突箱, 不静默丢。
    conflicts = ConflictLogDAO(dbB).unresolved()
    assert len(conflicts) == 1, conflicts
    c = conflicts[0]
    assert c["entity_type"] == "worker_master" and c["entity_key"] == "w1"
    blob = c.get("payload_json") or ""
    assert "B-edit" in blob and "A-edit" in blob, "本地草稿和云端行都应可查"

    assert force_local_over_cloud(dbB, c, resolved_by="tester") is True
    _drain_push(engB)
    assert _server_name(server) == "B-edit", "只有显式覆盖动作才可把本地草稿写回云端"
    assert server.tables["cloud_worker_master"][("w1",)]["revision"] == 3

    # A 此后再拉, 看到 B 的显式覆盖值, 收敛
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


def test_occ_val_eq_numeric_aware():
    """REAL#6 + 复审 REAL#1/#4/#5: 真数值 int/float 同值算相等(消假冲突), 但**数值型文本**精确比,
    绝不被 float() 强转误判等(否则真编辑被静默 adopt 丢掉)。"""
    eq = SyncEngine._val_eq
    # 真数值类型: int 40000 == float 40000.0(REAL#6 仍修)
    assert eq(40000, 40000.0)
    # 数值型文本: 精确比, 绝不强转判等(复审 REAL#1/#4/#5 防静默丢)
    assert not eq("00", "0")
    assert not eq("5.0", "5")
    assert not eq("1e3", "1000")
    assert not eq("6200.00", "6200")
    assert not eq(True, 1)  # bool 不与数字混判
    # 文本/None 常规
    assert eq("40000", "40000") and eq("abc", "abc") and eq(None, None)
    assert not eq(None, "") and not eq("abc", "abd") and not eq(1, 2)


def test_occ_unreachable_handshake_eventually_dead_not_infinite(tmp_path):
    """评审 REAL#2/#4 回归: 握手始终完不成(服务器拒写+缺行)→ attempts 累计终将 dead 报警,
    而非每轮重排 attempts=0 永远静默 pending 死循环。"""

    class _StuckCloud:
        is_configured = True
        is_logged_in = True

        def push_rows(self, table, rows):
            raise RuntimeError("stale write (occ): stuck")

        def fetch_one(self, table, **eq):
            return None  # 握手拉不到服务器行 → _handle_occ_reject 返回 False

        def pull_remote_changes(self, progress=None):
            return (0, [])

        def push_local_changes(self, progress=None):
            return 0

    db = _machine(tmp_path, "stuck.db")
    db.execute(
        "INSERT INTO cloud_worker_master(id, org_id, worker_name, updated_at, revision, is_deleted) "
        "VALUES('w1','local','x','9.0',2,0)"
    )
    eng = SyncEngine(_StuckCloud(), db)
    for _ in range(10):
        eng.push()
    dead = db.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='dead'")["c"]
    pending = db.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='pending'")["c"]
    assert dead >= 1 and pending == 0, f"卡死 OCC 行应终将 dead, got dead={dead} pending={pending}"
    db.close()


def test_occ_stale_write_is_retired_after_cloud_adopt(tmp_path):
    """陈旧写被拒后销账并采用云端, 不再自动提版重推旧本地值。"""
    server = _OccCloud({"cloud_worker_master": ("id",)})
    _seed_server(server)
    dbB = _machine(tmp_path, "Bx.db")
    engB = SyncEngine(server, dbB)
    engB.pull()  # B 拿到 rev1

    # 别机 A 先把服务器推到 rev2 'A1'
    server.tables["cloud_worker_master"][("w1",)] = {
        "id": "w1",
        "org_id": "local",
        "worker_name": "A1",
        "updated_at": "2.0",
        "revision": 2,
        "is_deleted": 0,
    }
    # B 改 'B1' → 推被拒 → 本地显示采用 A1, B1 留作冲突草稿, 队列销账。
    _edit_worker(dbB, "B1")
    engB.push()
    # 又一台 C 把服务器推到 rev3; B 已没有自动重推入口, 不会覆盖 C。
    server.tables["cloud_worker_master"][("w1",)] = {
        "id": "w1",
        "org_id": "local",
        "worker_name": "C1",
        "updated_at": "3.0",
        "revision": 3,
        "is_deleted": 0,
    }
    for _ in range(4):
        engB.push()

    conflicts = ConflictLogDAO(dbB).unresolved()
    assert len(conflicts) == 1, f"旧 pending 应被退休, got {len(conflicts)}"
    blob = " ".join((c.get("payload_json") or "") for c in conflicts)
    assert "A1" in blob and "B1" in blob, "云端行与本地草稿都应可查"
    assert _server_name(server) == "C1", "B 的旧草稿不应自动覆盖后续云端版本"
    assert dbB.fetchone("SELECT COUNT(*) c FROM sync_queue WHERE status='pending'")["c"] == 0
    dbB.close()


def test_occ_numeric_text_difference_is_conflict_not_silently_adopted(tmp_path):
    """数值型文本差异('00' vs '0')必须进冲突草稿, 不能被误判相同而丢失。"""
    server = _OccCloud({"cloud_worker_master": ("id",)})
    _seed_server(server)
    dbB = _machine(tmp_path, "Bnum.db")
    engB = SyncEngine(server, dbB)
    engB.pull()
    server.tables["cloud_worker_master"][("w1",)] = {
        "id": "w1",
        "org_id": "local",
        "worker_name": "0",
        "updated_at": "2.0",
        "revision": 2,
        "is_deleted": 0,
    }
    _edit_worker(dbB, "00")  # 与服务器 '0' 数值相等、文本不同
    _drain_push(engB)
    assert ConflictLogDAO(dbB).unresolved_count() == 1, "数值型文本差异应冲突留底, 不该静默 adopt"
    assert _server_name(server) == "0", "旧本地文本不能自动覆盖云端"
    c = ConflictLogDAO(dbB).unresolved()[0]
    assert force_local_over_cloud(dbB, c, resolved_by="tester") is True
    _drain_push(engB)
    assert _server_name(server) == "00", "显式覆盖后才提交本地草稿"
    dbB.close()


def test_occ_conflict_write_throw_does_not_orphan(tmp_path, monkeypatch):
    """应用云端行中途抛错(模拟 'database is locked')→ qid 仍 pending 待重试, 不先销账留孤儿。"""
    server = _OccCloud({"cloud_worker_master": ("id",)})
    _seed_server(server)
    dbB = _machine(tmp_path, "Bthrow.db")
    engB = SyncEngine(server, dbB)
    engB.pull()
    server.tables["cloud_worker_master"][("w1",)] = {
        "id": "w1",
        "org_id": "local",
        "worker_name": "A1",
        "updated_at": "2.0",
        "revision": 2,
        "is_deleted": 0,
    }
    _edit_worker(dbB, "B1")

    def _boom(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(engB, "_write_remote", _boom)
    engB.push()

    pend = dbB.fetchone(
        "SELECT COUNT(*) c FROM sync_queue WHERE entity_key='w1' AND status='pending'"
    )["c"]
    done = dbB.fetchone(
        "SELECT COUNT(*) c FROM sync_queue WHERE entity_key='w1' AND status='done'"
    )["c"]
    assert pend == 1 and done == 0, f"抛错不该销账留孤儿: pending={pend} done={done}"
    assert (
        dbB.fetchone("SELECT worker_name FROM cloud_worker_master WHERE id='w1'")["worker_name"]
        == "B1"
    ), "本地后改内容不该丢"
    dbB.close()
