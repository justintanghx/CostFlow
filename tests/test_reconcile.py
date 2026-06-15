"""硬化 C 同步对账 —— 本机 vs 云端逐表行数比对(对不上标红的底层逻辑)。"""

from __future__ import annotations

import pytest

from costflow.db import MasterDataMirrorDAO, open_db
from costflow.services.reconcile import RECONCILE_TABLES, reconcile, summarize


class _FakeCloud:
    def __init__(self, counts, *, configured=True, logged_in=True):
        self.is_configured = configured
        self.is_logged_in = logged_in
        self._counts = counts

    def remote_count(self, table):
        v = self._counts.get(table)
        if isinstance(v, Exception):
            raise v
        return int(v or 0)


def _seed_cell_state(db, record_id, column="x"):
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified) "
        "VALUES(?,?,?,?,?,1)",
        (record_id, column, "v", "user", "1.0"),
    )


def test_reconcile_match_and_mismatch(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    dao.upsert_project("local", "S2", "B", source="import")  # 本机 2 行
    _seed_cell_state(db, 1)  # 本机 cell_state 1 行
    cloud = _FakeCloud({"cloud_project_master": 2, "cell_state": 3})  # cell_state 云端 3
    res = reconcile(cloud, db, tables=("cloud_project_master", "cell_state"))
    by = {r.table: r for r in res}
    assert by["cloud_project_master"].match is True
    assert by["cloud_project_master"].diff == 0
    assert by["cell_state"].match is False
    assert by["cell_state"].local == 1 and by["cell_state"].remote == 3
    assert by["cell_state"].diff == -2
    assert summarize(res) == (1, 1)
    db.close()


def test_reconcile_counts_include_tombstones(tmp_path):
    """软删后本机行还在(is_deleted=1), 计入总数; 与云端(同样保留 tombstone)应一致。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    dao.soft_delete_project("local", "S1")  # 仍是 1 行(is_deleted=1)
    cloud = _FakeCloud({"cloud_project_master": 1})
    res = reconcile(cloud, db, tables=("cloud_project_master",))
    assert res[0].match is True and res[0].local == 1
    db.close()


def test_reconcile_remote_error_is_isolated(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud({"cloud_project_master": RuntimeError("no such table")})
    res = reconcile(cloud, db, tables=("cloud_project_master",))
    assert res[0].error and "no such table" in res[0].error
    assert res[0].match is False  # 出错算对不上
    db.close()


def test_reconcile_requires_login(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud({}, logged_in=False)
    with pytest.raises(RuntimeError):
        reconcile(cloud, db, tables=("cell_state",))
    db.close()


def test_reconcile_dialog_renders(qapp, tmp_path):
    from costflow.views.reconcile_dialog import ReconcileDialog

    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    # 全表都给个云端数: project_master 对得上(1), 其余 0(本机也 0, 对得上)。
    counts = {t: 0 for t in RECONCILE_TABLES}
    counts["cloud_project_master"] = 1
    dlg = ReconcileDialog(_FakeCloud(counts), db)
    try:
        assert dlg.table.rowCount() == len(counts)
        # 找到项目主数据那行, 状态应是一致。
        labels = [dlg.table.item(r, 0).text() for r in range(dlg.table.rowCount())]
        assert "项目主数据" in labels
    finally:
        dlg.close()
    db.close()
