"""S4(owner 2026-06-26 审计 H1): 死队列可视化 + 重试 + 不再自动清 dead。

锁住: ①retry_dead 把 dead 复活成 pending(attempts 归零、清错); ②dead_items 列出真因;
③purge_terminal 清 done 但**绝不清 dead**(保住「同步失败」痕迹); ④面板渲染 + 重试全部。
"""

from __future__ import annotations

import time

from costflow.db import SyncQueueDAO, open_db


def _dead(db, etype, key, error="服务器拒绝: RLS"):
    dao = SyncQueueDAO(db)
    qid = dao.enqueue(entity_type=etype, entity_key=key, action="upsert", payload={"x": 1})
    dao.mark_dead(qid, error)
    return qid


def test_retry_dead_revives_to_pending(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = SyncQueueDAO(db)
    _dead(db, "contract_ledger", "c1")
    _dead(db, "split_row", "r1-L2-0")
    assert dao.dead_count() == 2
    assert len(dao.pending()) == 0
    n = dao.retry_dead()
    assert n == 2
    assert dao.dead_count() == 0
    pend = dao.pending()
    assert len(pend) == 2
    assert all(int(p["attempts"]) == 0 and not p.get("last_error") for p in pend)
    db.close()


def test_dead_items_lists_reason(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _dead(db, "off_process_cost", "k1", error="磁盘满")
    items = SyncQueueDAO(db).dead_items()
    assert len(items) == 1
    assert items[0]["entity_type"] == "off_process_cost"
    assert items[0]["last_error"] == "磁盘满"
    db.close()


def test_purge_keeps_dead_drops_done(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = SyncQueueDAO(db)
    # 一条很旧的 dead + 一条很旧的 done
    qd = dao.enqueue(entity_type="vendor", entity_key="v1", action="upsert", payload={})
    dao.mark_dead(qd, "boom")
    qc = dao.enqueue(entity_type="vendor", entity_key="v2", action="upsert", payload={})
    db.execute(
        "UPDATE sync_queue SET status='done', updated_at=? WHERE id=?",
        (time.time() - 30 * 24 * 3600, qc),
    )
    db.execute(
        "UPDATE sync_queue SET updated_at=? WHERE id=?",
        (time.time() - 30 * 24 * 3600, qd),
    )
    removed = dao.purge_terminal()  # 默认 7 天阈值, 两条都比 7 天旧
    assert removed == 1  # 只清掉 done 那条
    assert dao.dead_count() == 1  # dead 必须留着(否则抹掉「曾有东西没传出去」的痕迹)
    db.close()


def test_mark_dead_preserves_real_error(tmp_path):
    """S4: mark_failed 已存真实推送错误(RLS/FK), 之后置 dead 的兜底泛词不得覆盖它(否则面板查不到真因)。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = SyncQueueDAO(db)
    qid = dao.enqueue(
        entity_type="contract_ledger_line", entity_key="L1", action="upsert", payload={}
    )
    dao.mark_failed(qid, "PostgREST 403: new row violates row-level security policy")
    dao.mark_dead(qid, "exceeded MAX_ATTEMPTS")  # 兜底泛词不该覆盖真因
    items = dao.dead_items()
    assert len(items) == 1 and "row-level security" in str(items[0]["last_error"])
    db.close()


def test_mark_dead_fallback_when_no_real_error(tmp_path):
    """从无真实错误(没经 mark_failed)时, 置 dead 落兜底文案。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = SyncQueueDAO(db)
    qid = dao.enqueue(entity_type="vendor", entity_key="v1", action="upsert", payload={})
    dao.mark_dead(qid, "exceeded MAX_ATTEMPTS")
    assert dao.dead_items()[0]["last_error"] == "exceeded MAX_ATTEMPTS"
    db.close()


def test_dead_queue_count_helper(tmp_path):
    from costflow.views.dead_queue_dialog import dead_queue_count

    db = open_db(str(tmp_path / "t.db"))
    assert dead_queue_count(db) == 0
    _dead(db, "project", "S0001")
    assert dead_queue_count(db) == 1
    db.close()


def test_dead_queue_dialog_renders_and_retries(qapp, tmp_path, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.views.dead_queue_dialog import DeadQueueDialog

    db = open_db(str(tmp_path / "t.db"))
    _dead(db, "contract_ledger", "c1", error="服务器拒绝")
    _dead(db, "split_row", "r9-L2-0", error="锁超时")
    dlg = DeadQueueDialog(db)
    try:
        assert dlg.table.rowCount() == 2
        locs = {dlg.table.item(r, 1).text() for r in range(2)}
        assert any("合同台账" in s for s in locs)
        assert any("拆分行" in s for s in locs)
        # 直接调重试(跳过 QMessageBox 确认), 验证复活
        dlg._dao.retry_dead()
        dlg.refresh()
        assert dlg.table.rowCount() == 0
        assert SyncQueueDAO(db).dead_count() == 0
    finally:
        dlg.close()
    db.close()
