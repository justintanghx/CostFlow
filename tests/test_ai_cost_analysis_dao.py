"""P3b 守卫: 云端 AI 造价分析结果(ai_cost_analysis)持久化 DAO + 多机同步。

固化契约:
- upsert/get/list_pending/mark_applied/soft_delete 行为(list_pending 只列 pending 且未删)。
- 每个写方法都把改动入了 sync_queue(给多机同步): DAO 显式 enqueue + 武装后 outbox 触发器,
  经折叠索引去重成每键一条。
- LWW: 每写 revision 递增、updated_at 刷新。
- 实体已注册进 MIRROR_ENTITIES, 键 = id, 表 = ai_cost_analysis(本地/远端同名)。
"""

from __future__ import annotations

import json

import pytest

from costflow.db import AICostAnalysisDAO, Database
from costflow.services.sync_engine import MIRROR_ENTITIES

pytestmark = pytest.mark.db

ORG = "local"


def _db(tmp_path, name="ai.db"):
    """独立句柄(不走 open_db 全局缓存), 武装 outbox 以便同时验证触发器入队路径。"""
    db = Database(str(tmp_path / name))
    db.set_outbox_enabled(True)
    return db


def _pending(db, entity_key=None):
    sql = "SELECT entity_key, action, payload_json FROM sync_queue WHERE entity_type='ai_cost_analysis' AND status='pending'"
    params: tuple = ()
    if entity_key is not None:
        sql += " AND entity_key=?"
        params = (entity_key,)
    return db.fetchall(sql, params)


# ---- registration --------------------------------------------------------
def test_entity_registered_in_mirror():
    m = MIRROR_ENTITIES.get("ai_cost_analysis")
    assert m is not None, "ai_cost_analysis 必须注册进 MIRROR_ENTITIES"
    assert m.table == "ai_cost_analysis"
    assert m.key_cols == ("id",)


# ---- upsert / get --------------------------------------------------------
def test_upsert_inserts_and_get_reads_back(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    rows = json.dumps([{"project": "P1", "code": "03-30", "amount": 1000.0, "location": "1F"}])
    aid = dao.upsert(
        org_id=ORG,
        record_id=42,
        project_id="proj-1",
        status="pending",
        reported_total=1000.0,
        rows_json=rows,
        advice="建议复核混凝土用量",
        warnings_json=json.dumps(["金额与流程不符"]),
        created_by="justin",
    )
    assert aid
    row = dao.get(aid)
    assert row is not None
    assert row["record_id"] == 42
    assert row["project_id"] == "proj-1"
    assert row["status"] == "pending"
    assert float(row["reported_total"]) == 1000.0
    assert row["rows_json"] == rows
    assert row["advice"] == "建议复核混凝土用量"
    assert row["created_by"] == "justin"
    assert int(row["revision"]) == 1
    assert int(row["is_deleted"]) == 0
    db.close()


def test_upsert_enqueues_sync(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    aid = dao.upsert(org_id=ORG, record_id=1, status="pending")
    pend = _pending(db, aid)
    assert len(pend) == 1, "upsert 必须入同步队列(去重后恰一条)"
    assert pend[0]["action"] == "upsert"
    payload = json.loads(pend[0]["payload_json"])
    assert payload.get("org_id") == ORG
    assert payload.get("id") == aid
    db.close()


def test_upsert_with_explicit_id_updates_and_bumps_revision(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    aid = dao.upsert(org_id=ORG, record_id=1, status="pending", advice="v1")
    r1 = dao.get(aid)
    assert int(r1["revision"]) == 1
    # 回传原 id → 冻结主键, 更新内容, revision +1, updated_at 刷新(LWW)
    dao.upsert(aid, org_id=ORG, record_id=1, status="pending", advice="v2")
    r2 = dao.get(aid)
    assert r2["advice"] == "v2"
    assert int(r2["revision"]) == 2, "再写应 bump revision"
    assert float(r2["updated_at"]) >= float(r1["updated_at"]), "updated_at 应单调不退(LWW)"
    # 仍只一行
    cnt = db.fetchone("SELECT COUNT(*) AS n FROM ai_cost_analysis")["n"]
    assert int(cnt) == 1
    db.close()


# ---- list_pending --------------------------------------------------------
def test_list_pending_only_pending_undeleted(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    a_pending = dao.upsert(org_id=ORG, record_id=1, status="pending")
    a_applied = dao.upsert(org_id=ORG, record_id=2, status="pending")
    a_discard = dao.upsert(org_id=ORG, record_id=3, status="pending")
    dao.mark_applied(a_applied)
    dao.soft_delete(a_discard)

    ids = {str(r["id"]) for r in dao.list_pending(ORG)}
    assert a_pending in ids, "pending 行应被列出"
    assert a_applied not in ids, "已应用行不在待确认列表"
    assert a_discard not in ids, "已弃用(软删)行不在待确认列表"
    db.close()


def test_list_pending_scoped_by_org(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    mine = dao.upsert(org_id=ORG, record_id=1, status="pending")
    dao.upsert(org_id="other", record_id=2, status="pending")
    ids = {str(r["id"]) for r in dao.list_pending(ORG)}
    assert ids == {mine}
    db.close()


# ---- mark_applied --------------------------------------------------------
def test_mark_applied_sets_status_bumps_revision_and_enqueues(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    aid = dao.upsert(org_id=ORG, record_id=1, status="pending")
    db.execute("DELETE FROM sync_queue")  # 清掉 upsert 的入队, 单独看 mark_applied
    dao.mark_applied(aid)
    row = dao.get(aid)
    assert row["status"] == "applied"
    assert int(row["revision"]) == 2, "mark_applied 应 bump revision"
    assert int(row["is_deleted"]) == 0, "应用 ≠ 删除, 仍可见"
    pend = _pending(db, aid)
    assert len(pend) == 1 and pend[0]["action"] == "upsert", "mark_applied 必须入队"
    db.close()


# ---- soft_delete ---------------------------------------------------------
def test_soft_delete_discards_and_enqueues_delete(tmp_path):
    db = _db(tmp_path)
    dao = AICostAnalysisDAO(db)
    aid = dao.upsert(org_id=ORG, record_id=1, status="pending")
    db.execute("DELETE FROM sync_queue")
    dao.soft_delete(aid)
    row = dao.get(aid)
    assert row["status"] == "discarded"
    assert int(row["is_deleted"]) == 1
    assert int(row["revision"]) == 2, "soft_delete 应 bump revision"
    pend = _pending(db, aid)
    assert len(pend) == 1 and pend[0]["action"] == "delete", "软删必须入队为 delete(tombstone 上云)"
    db.close()


# ---- disarmed: DAO still enqueues (explicit, belt & suspenders) -----------
def test_dao_enqueues_even_when_outbox_disarmed(tmp_path):
    """outbox 未武装(单机/测试默认)→ 触发器空转, 但 DAO 显式入队仍保证同步队列有该条。"""
    db = Database(str(tmp_path / "disarmed.db"))  # 不 set_outbox_enabled
    assert db.is_outbox_enabled() is False
    dao = AICostAnalysisDAO(db)
    aid = dao.upsert(org_id=ORG, record_id=1, status="pending")
    pend = _pending(db, aid)
    assert len(pend) == 1, "未武装时 DAO 显式 enqueue 仍把改动入队"
    db.close()
