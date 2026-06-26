"""按项目数据恢复·**写回**引擎(末步前向写·§5.5)守卫。

锁住(owner 财务红线):
- change/revive(当前软删)/revive(当前缺→INSERT)/soft_delete 四种写回各自把行改成快照该有的样子。
- **恢复后该项目 == 快照; 别项目逐字节不变**(财务 oracle)。
- 作用域防线: 行 project_id 不匹配 → 跳过不写(碰不到别项目)。
- cell_state(Lane A)→ 跳过且如实计数(不静默丢)。
- 前向写经普通事务 → outbox 自动入队(armed 时)。
- content_hash 写回后 == 权威可重算口径(verify_content_hash 零不一致)。
- 写失败 → 整批回滚(全有或全无)。
"""

from __future__ import annotations

import sqlite3

from costflow.db import ContractLedgerDAO, open_db
from costflow.services import mirror_write
from costflow.services import project_restore as pr
from costflow.services.project_restore import RestoreChange
from costflow.services.project_restore_apply import apply_restore

_TABLE = "cloud_contract_ledger"
_KEY = ("id",)
_TABLES = [(_TABLE, _KEY)]


def _seed(db, cid, project_id, amount, *, name="N", deleted=False):
    ContractLedgerDAO(db).upsert_contract(
        "local",
        cid,
        contract_name=name,
        vendor_name="V",
        contract_amount=amount,
        project_id=project_id,
    )
    if deleted:
        db.execute(f"UPDATE {_TABLE} SET is_deleted=1 WHERE id=?", (cid,))


def _raw(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return c


def _row(conn, cid):
    r = conn.execute(f"SELECT * FROM {_TABLE} WHERE id=?", (cid,)).fetchone()
    return dict(r) if r is not None else None


def _setup(tmp_path, seed_snap, seed_live, *, arm_outbox=True):
    """建快照库(只读)+ 当前库(可写, 默认武装 outbox 并清空队列)。返回 (live_db, snap_conn)。"""
    snap_db = open_db(str(tmp_path / "snap.db"))
    seed_snap(snap_db)
    snap_db.close()
    live_db = open_db(str(tmp_path / "live.db"))
    seed_live(live_db)
    if arm_outbox:
        live_db.set_outbox_enabled(True)
        live_db.execute("DELETE FROM sync_queue")
    live_db._conn.row_factory = sqlite3.Row
    snap_conn = _raw(str(tmp_path / "snap.db"))
    return live_db, snap_conn


def _preview_and_apply(live_db, snap_conn, project="P1", snap_ts=0.0):
    changes = pr.preview_project_restore(live_db._conn, snap_conn, project, snap_ts, tables=_TABLES)
    res = apply_restore(live_db, snap_conn, project, changes)
    return changes, res


def test_change_restores_snapshot_value(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: _seed(d, "C1", "P1", 200.0),  # 当前被改成 200
    )
    try:
        _, res = _preview_and_apply(live_db, snap_conn)
        assert res.applied == 1 and res.by_kind["change"] == 1
        assert _row(live_db._conn, "C1")["contract_amount"] == 100.0  # 恢复到快照 100
        assert int(_row(live_db._conn, "C1")["is_deleted"]) == 0
    finally:
        snap_conn.close()
        live_db.close()


def test_revive_soft_deleted(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: _seed(d, "C2", "P1", 100.0),  # 快照有效
        lambda d: _seed(d, "C2", "P1", 100.0, deleted=True),  # 当前软删
    )
    try:
        _, res = _preview_and_apply(live_db, snap_conn)
        assert res.applied == 1 and res.by_kind["revive"] == 1
        assert int(_row(live_db._conn, "C2")["is_deleted"]) == 0  # 复活
    finally:
        snap_conn.close()
        live_db.close()


def test_revive_insert_when_absent(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: _seed(d, "C3", "P1", 333.0),  # 快照有
        lambda d: None,  # 当前完全没有
    )
    try:
        _, res = _preview_and_apply(live_db, snap_conn)
        assert res.applied == 1 and res.by_kind["revive"] == 1
        r = _row(live_db._conn, "C3")
        assert r is not None and r["contract_amount"] == 333.0
        assert int(r["is_deleted"]) == 0 and int(r["revision"]) == 1
    finally:
        snap_conn.close()
        live_db.close()


def test_soft_delete_removes_post_snapshot_row(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: None,  # 快照里没有
        lambda d: _seed(d, "C4", "P1", 50.0),  # 当前有(快照后新增)
    )
    try:
        _, res = _preview_and_apply(live_db, snap_conn)
        assert res.applied == 1 and res.by_kind["soft_delete"] == 1
        assert int(_row(live_db._conn, "C4")["is_deleted"]) == 1  # 软删
    finally:
        snap_conn.close()
        live_db.close()


def test_financial_oracle_other_project_byte_identical(tmp_path):
    """恢复 P1 → P1 各行==快照; **P2 整行逐字节不变**(owner 最在意的"碾别项目"红线)。"""
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: (_seed(d, "C1", "P1", 100.0), _seed(d, "C2", "P1", 100.0)),
        lambda d: (
            _seed(d, "C1", "P1", 200.0),
            _seed(d, "C2", "P1", 100.0),
            _seed(d, "CX", "P2", 999.0),  # 别项目
        ),
    )
    try:
        before_p2 = _row(live_db._conn, "CX")
        _, res = _preview_and_apply(live_db, snap_conn)
        assert res.skipped_scope == 0
        # P1: C1 恢复到 100; C2 本就一致(不在 changes)。
        assert _row(live_db._conn, "C1")["contract_amount"] == 100.0
        # P2: 逐字节不变(连 updated_at/revision/content_hash 都不动)。
        assert _row(live_db._conn, "CX") == before_p2
    finally:
        snap_conn.close()
        live_db.close()


def test_scope_guard_skips_foreign_project_change(tmp_path):
    """即便上游误传一条别项目的 change, 作用域防线核 project_id 不符 → 跳过不写。"""
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: _seed(d, "CX", "P2", 111.0),  # 快照里 CX 属 P2
        lambda d: _seed(d, "CX", "P2", 222.0),
    )
    try:
        before = _row(live_db._conn, "CX")
        # 手工构造一条"恢复 P1"却指向 P2 行 CX 的 change(模拟坏输入)。
        bad = [RestoreChange(_TABLE, ("CX",), "change", contested=False)]
        res = apply_restore(live_db, snap_conn, "P1", bad)
        assert res.skipped_scope == 1 and res.applied == 0
        assert _row(live_db._conn, "CX") == before  # P2 行没被碰
    finally:
        snap_conn.close()
        live_db.close()


def test_cell_state_skipped_not_silently_dropped(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path, lambda d: _seed(d, "C1", "P1", 100.0), lambda d: _seed(d, "C1", "P1", 100.0)
    )
    try:
        cs = [RestoreChange("cell_state", (100, "sw_cost_code"), "change", contested=False)]
        res = apply_restore(live_db, snap_conn, "P1", cs)
        assert res.skipped_lane_a == 1 and res.applied == 0  # 计入、不静默丢
    finally:
        snap_conn.close()
        live_db.close()


def test_enqueues_for_propagation(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: _seed(d, "C1", "P1", 200.0),
    )
    try:
        _preview_and_apply(live_db, snap_conn)
        n = live_db.fetchone(
            "SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='contract_ledger'"
        )["n"]
        assert n >= 1  # 前向写自动入队 → 会传播到别机
    finally:
        snap_conn.close()
        live_db.close()


def test_content_hash_authoritative_after_apply(tmp_path):
    """写回后 content_hash == 权威可重算口径(H2 体检守卫零不一致)。"""
    live_db, snap_conn = _setup(
        tmp_path,
        lambda d: (_seed(d, "C1", "P1", 100.0), _seed(d, "C3", "P1", 333.0)),
        lambda d: _seed(d, "C1", "P1", 200.0),  # C1 change, C3 revive(INSERT)
    )
    try:
        _preview_and_apply(live_db, snap_conn)
        chk = mirror_write.verify_content_hash(live_db, repair=False, tables=[_TABLE])
        assert chk["mismatched"] == 0, f"content_hash 应已是权威口径: {chk}"
    finally:
        snap_conn.close()
        live_db.close()


def test_empty_changes_noop(tmp_path):
    live_db, snap_conn = _setup(
        tmp_path, lambda d: _seed(d, "C1", "P1", 100.0), lambda d: _seed(d, "C1", "P1", 100.0)
    )
    try:
        res = apply_restore(live_db, snap_conn, "P1", [])
        assert res.applied == 0 and not res.errors
    finally:
        snap_conn.close()
        live_db.close()
