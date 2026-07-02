"""S5: cell_state 迁镜像(flag COSTFLOW_CELL_STATE_MIRROR)守卫。

锁住: ①cell_state 补齐同步列(org_id/revision/is_deleted/content_hash, 幂等不升 schema)②业务列只 value+is_deleted
(source/is_user_modified 非内容)③outbox 触发器只对手改格(is_user_modified=1)开火 ④flag 开则 cell_state 进
MIRROR_ENTITIES + 手改格写入即入队 'cell_state'(走 Lane B changes-feed)。flag 关时一切不变(其余测试守)。
"""

from __future__ import annotations

import importlib

from costflow.db import CellStateDAO, open_db
from costflow.services import mirror_write
from costflow.services import outbox_triggers as ob


def test_cell_state_sync_columns_present(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cols = set(db._table_columns("cell_state"))
    assert {
        "org_id",
        "revision",
        "is_deleted",
        "content_hash",
        "sync_dirty",
        "server_updated_at",
    }.issubset(cols)
    # 默认值: 旧/默认插入天然 org_id='local' / revision=1 / is_deleted=0(flag 关无害)。
    CellStateDAO(db).upsert(1, "c", "v", source="user")
    r = db.fetchone(
        "SELECT org_id, revision, is_deleted, sync_dirty "
        "FROM cell_state WHERE record_id=1 AND column='c'"
    )
    assert str(r["org_id"]) == "local" and int(r["revision"]) == 1 and int(r["is_deleted"]) == 0
    assert int(r["sync_dirty"]) == 1
    db.close()


def test_cell_state_business_cols(tmp_path):
    """业务列 = 内容(value) + 状态(is_deleted); source/is_user_modified 是来源/控制标志, 非内容。"""
    db = open_db(str(tmp_path / "t.db"))
    bc = mirror_write.business_cols(db, "cell_state", ("record_id", "column"))
    assert bc == ["is_deleted", "value"]
    db.close()


def test_cell_state_trigger_only_user_modified():
    """outbox 触发器 WHEN 必含 is_user_modified=1(刷新来源的派生格不入队, 同 split_row)。"""
    stmts = ob.trigger_statements("cell_state", "cell_state", ("record_id", "column"))
    create = " ".join(stmts)
    assert "is_user_modified=1" in create
    assert ob.EXTRA_FIRE_WHEN.get("cell_state") == "NEW.is_user_modified=1 AND NEW.sync_dirty=1"


def test_cell_state_mirror_flag_enqueues(tmp_path, monkeypatch):
    """flag 开: cell_state 进 MIRROR_ENTITIES + 手改格写入即入队 'cell_state'(Lane B)。flag 关时不在(末尾复位)。"""
    from costflow.services import sync_engine

    assert "cell_state" not in sync_engine.MIRROR_ENTITIES  # 默认关: 不在
    monkeypatch.setenv("COSTFLOW_CELL_STATE_MIRROR", "1")
    importlib.reload(sync_engine)
    try:
        assert "cell_state" in sync_engine.MIRROR_ENTITIES
        db = open_db(
            str(tmp_path / "m.db")
        )  # open 时 _ensure_outbox_triggers 取重载后的注册表 → 建 cell_state 触发器
        try:
            db.set_outbox_enabled(True)
            db.execute("DELETE FROM sync_queue")
            CellStateDAO(db).upsert(100, "sw_cost_code", "03-12", source="user")  # 手改格 → 应入队
            n = db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='cell_state'")[
                "n"
            ]
            assert n == 1, "手改 cell_state 应入 Lane B 队列"
            # 刷新来源的格(is_user_modified=0)不入队。
            db.execute("DELETE FROM sync_queue")
            CellStateDAO(db).upsert(200, "x", "v", source="refresh")
            n2 = db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='cell_state'")[
                "n"
            ]
            assert n2 == 0, "刷新来源格(is_user_modified=0)不该入队"
        finally:
            db.close()
    finally:
        monkeypatch.delenv("COSTFLOW_CELL_STATE_MIRROR", raising=False)
        importlib.reload(sync_engine)  # 复位 MIRROR_ENTITIES(不含 cell_state), 不污染后续测试
    assert "cell_state" not in sync_engine.MIRROR_ENTITIES
