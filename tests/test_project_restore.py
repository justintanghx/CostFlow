"""按项目数据恢复·只读预览引擎(救命功能·§5.5)守卫。

锁住: 项目作用域 diff 三分类(将改/将复活/将软删) + "快照后被他人改过"标记 + 业务内容相同不列 +
快照只读打开(不动) + 快照枚举从新到旧。**只读, 绝不写库**。
"""

from __future__ import annotations

import sqlite3
import zipfile

from costflow.db import ContractLedgerDAO, open_db
from costflow.services import project_restore as pr

_TABLE = "cloud_contract_ledger"
_KEY = ("id",)
_TABLES = [(_TABLE, _KEY)]


def _seed(db, cid, project_id, amount, *, deleted=False, updated_at=None):
    ContractLedgerDAO(db).upsert_contract(
        "local",
        cid,
        contract_name="N",
        vendor_name="V",
        contract_amount=amount,
        project_id=project_id,
    )
    sets, args = [], []
    if deleted:
        sets.append("is_deleted=1")
    if updated_at is not None:
        sets.append("updated_at=?")
        args.append(str(updated_at))
    if sets:
        args.append(cid)
        db.execute(f"UPDATE {_TABLE} SET {', '.join(sets)} WHERE id=?", tuple(args))


def _raw(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return c


def _seed_split(db, row_id, record_id, project_id, amount, *, deleted=False):
    from costflow.db import SplitRowDAO

    SplitRowDAO(db).upsert_one(
        {
            "row_id": row_id,
            "record_id": record_id,
            "recognized_project_id": project_id,
            "level": 0,
            "sort_order": 0,
            "split_amount": amount,
            "is_user_modified": True,
            "is_deleted": 1 if deleted else 0,
        }
    )


def _seed_cell(db, record_id, column, value):
    from costflow.db import CellStateDAO

    CellStateDAO(db).upsert(record_id, column, value, source="user")


def _preview(tmp_path, seed_snap, seed_live, project="P1", snap_ts=0.0, tables=None):
    # 逐个 open→seed→close(open_db 同进程复用单连接, 不能同时开两个 Database 包装)。
    snap_db = open_db(str(tmp_path / "snap.db"))
    seed_snap(snap_db)
    snap_db.close()
    live_db = open_db(str(tmp_path / "live.db"))
    seed_live(live_db)
    live_db.close()
    rs, rl = _raw(str(tmp_path / "snap.db")), _raw(str(tmp_path / "live.db"))
    try:
        return pr.preview_project_restore(rl, rs, project, snap_ts, tables=tables or _TABLES)
    finally:
        rs.close()
        rl.close()


def test_change_detected(tmp_path):
    changes = _preview(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: _seed(d, "C1", "P1", 200.0),  # 当前金额不同
    )
    assert [(c.table, c.key, c.kind) for c in changes] == [(_TABLE, ("C1",), "change")]


def test_business_same_not_listed(tmp_path):
    changes = _preview(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: _seed(d, "C1", "P1", 100.0),  # 内容一样
    )
    assert changes == []


def test_revive_detected(tmp_path):
    changes = _preview(
        tmp_path,
        lambda d: _seed(d, "C2", "P1", 100.0),  # 快照有效
        lambda d: _seed(d, "C2", "P1", 100.0, deleted=True),  # 当前软删
    )
    assert [c.kind for c in changes] == ["revive"]


def test_soft_delete_detected(tmp_path):
    changes = _preview(
        tmp_path,
        lambda d: None,  # 快照里没有
        lambda d: _seed(d, "C3", "P1", 100.0),  # 当前有效(快照后新增)
    )
    assert [c.kind for c in changes] == ["soft_delete"]


def test_other_project_not_touched(tmp_path):
    changes = _preview(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: (_seed(d, "C1", "P1", 200.0), _seed(d, "CX", "P2", 999.0)),  # 别项目 P2 改了
    )
    # 只列 P1 的改动, P2 完全不进差异集。
    assert [c.key for c in changes] == [("C1",)]


def test_contested_flag_when_changed_after_snapshot(tmp_path):
    # 当前行 updated_at=5000 > 快照时间 1000 → 快照后被改过 → contested。
    changes = _preview(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: _seed(d, "C1", "P1", 200.0, updated_at=5000.0),
        snap_ts=1000.0,
    )
    assert len(changes) == 1 and changes[0].contested is True


def test_not_contested_when_snapshot_newer(tmp_path):
    changes = _preview(
        tmp_path,
        lambda d: _seed(d, "C1", "P1", 100.0),
        lambda d: _seed(d, "C1", "P1", 200.0, updated_at=500.0),
        snap_ts=9000.0,  # 快照比当前行还新 → 没被别人后改 → 不 contested
    )
    assert len(changes) == 1 and changes[0].contested is False


def test_list_snapshots_parses_and_sorts(tmp_path):
    d = tmp_path / "auto_cache"
    d.mkdir()
    for name in (
        "cache_20260101_010000.zip",
        "cache_20260103_120000.zip",
        "cache_20260102_080000.zip",
    ):
        (d / name).write_bytes(b"x")
    (d / "not_a_snapshot.txt").write_bytes(b"x")  # 无关文件忽略
    snaps = pr.list_snapshots(str(d))
    assert [s.label for s in snaps] == [
        "2026-01-03 12:00:00",
        "2026-01-02 08:00:00",
        "2026-01-01 01:00:00",
    ]  # 从新到旧


_SPLIT = [("split_rows", ("row_id",))]
_CELL = [("cell_state", ("record_id", "column"))]


def test_split_rows_scoped_by_recognized_project(tmp_path):
    """split_rows 经自带 recognized_project_id 归属项目: 改了金额 → change; 别项目的不进。"""
    changes = _preview(
        tmp_path,
        lambda d: (
            _seed_split(d, "100-L0", 100, "P1", 50.0),
            _seed_split(d, "200-L0", 200, "P2", 9.0),
        ),
        lambda d: (
            _seed_split(d, "100-L0", 100, "P1", 88.0),
            _seed_split(d, "200-L0", 200, "P2", 9.0),
        ),
        tables=_SPLIT,
    )
    assert [(c.key, c.kind) for c in changes] == [(("100-L0",), "change")]  # P2 不进


def test_cell_state_scoped_via_split_rows(tmp_path):
    """cell_state 无项目列 → 经 split_rows(record_id→recognized_project_id)反查归属。改了值 → change。"""

    def seed(d, val):
        _seed_split(d, "100-L0", 100, "P1", 50.0)  # 让 record 100 归 P1
        _seed_cell(d, 100, "sw_cost_code", val)

    changes = _preview(
        tmp_path, lambda d: seed(d, "03-12"), lambda d: seed(d, "06-11"), tables=_CELL
    )
    assert [(c.key, c.kind) for c in changes] == [((100, "sw_cost_code"), "change")]


def test_cell_state_orphan_record_excluded(tmp_path):
    """cell_state 的 record_id 在该项目 split_rows 里查不到(归属未定)→ 不纳入恢复。"""

    def seed(d, val):
        _seed_split(d, "100-L0", 100, "P1", 50.0)  # P1 只含 record 100
        _seed_cell(d, 999, "sw_cost_code", val)  # record 999 不属 P1

    changes = _preview(
        tmp_path, lambda d: seed(d, "03-12"), lambda d: seed(d, "06-11"), tables=_CELL
    )
    assert changes == []  # 归属未定 → 默认不恢复


def test_open_snapshot_db_readonly(tmp_path):
    # 造一个真 zip(内含 costflow.db) → 只读打开能查、且只读(写入抛错)。
    src = open_db(str(tmp_path / "src.db"))
    _seed(src, "C9", "P1", 777.0)
    src.close()
    zpath = str(tmp_path / "cache_20260101_000000.zip")
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.write(str(tmp_path / "src.db"), arcname="costflow.db")
    conn, tmp = pr.open_snapshot_db(zpath)
    try:
        n = conn.execute(f"SELECT COUNT(*) FROM {_TABLE} WHERE id='C9'").fetchone()[0]
        assert n == 1
        raised = False
        try:
            conn.execute(f"UPDATE {_TABLE} SET contract_amount=0 WHERE id='C9'")
        except sqlite3.OperationalError:
            raised = True
        assert raised, "快照必须只读打开(写入应被拒)"
    finally:
        pr.close_snapshot_db(conn, tmp)
