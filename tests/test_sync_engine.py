"""Phase 4 统一同步引擎 —— 抽干 sync_queue 推到云端镜像表 (车道 B) + cell_state (车道 A)。

These tests use a fake CloudClient (no network/server), so they pin the engine's
contract purely from the local DB + queue:
  * a **partial** queue payload still pushes the **full canonical row** (re-read from the
    local mirror table) — never wiping columns the payload omitted;
  * soft-deletes travel the same upsert channel with ``is_deleted=1`` (never a hard delete);
  * unknown entity types and offline/logged-out runs leave the queue untouched;
  * permanently-failing rows stop after MAX_ATTEMPTS; transient failures mark_failed + retry;
  * the cell_state water-line lane (lane A) is always invoked.
"""

from __future__ import annotations

import pytest

from costflow.db import ConflictLogDAO, SyncQueueDAO, open_db
from costflow.services.sync_engine import MAX_ATTEMPTS, SyncEngine

pytestmark = pytest.mark.sync


class _FakeCloud:
    """Records PostgREST upserts and serves canned remote rows instead of hitting a server."""

    def __init__(
        self,
        *,
        configured: bool = True,
        logged_in: bool = True,
        remote: dict = None,
        any_changes=None,
    ):
        self.is_configured = configured
        self.is_logged_in = logged_in
        self.pushed: list[tuple[str, list[dict]]] = []
        self.cell_state_calls = 0
        self.remote: dict = remote or {}  # table -> list[dict] (each dict has updated_at)
        self.pull_remote_calls = 0
        self._any_changes = any_changes  # P1 预检 RPC 返回: True/False/None
        self.any_changes_calls = 0

    def any_changes_since(self, watermarks):
        self.any_changes_calls += 1
        return self._any_changes

    def push_rows(self, table, rows):
        self.pushed.append((table, [dict(r) for r in rows]))
        return len(rows)

    def push_local_changes(self, progress=None):
        self.cell_state_calls += 1
        return 0

    def pull_rows(self, table, since=0.0):
        # 镜像生产: .gte(>=) 语义(防边界 tie 漏行)。
        return [
            dict(r)
            for r in self.remote.get(table, [])
            if float(r.get("updated_at") or 0) >= float(since or 0)
        ]

    def pull_remote_changes(self, progress=None):
        self.pull_remote_calls += 1
        return (0, [])


class _BoomCloud(_FakeCloud):
    def push_rows(self, table, rows):
        raise RuntimeError("network down")


def _seed_profile(db, project_id="S0001", **cols):
    base = {
        "org_id": "local",
        "project_id": project_id,
        "project_type": "新建",
        "cost_owner": "Amy",
        "created_at": "1.0",
        "updated_at": "1.0",
        "revision": 1,
        "is_deleted": 0,
    }
    base.update(cols)
    keys = ", ".join(base)
    qs = ", ".join("?" for _ in base)
    db.execute(f"INSERT INTO cloud_project_profile({keys}) VALUES({qs})", tuple(base.values()))


def test_idle_precheck_skips_pull_when_server_says_no_changes(tmp_path, monkeypatch):
    # P1: flag 开 + 服务器明确答"无变化"→ 只跳过 MIRROR_ENTITIES 逐表 pull(空转止血)。
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(any_changes=False, remote={"cloud_project_master": [{"updated_at": "9.0"}]})
    res = SyncEngine(cloud, db).pull()
    assert res.get("idle_skipped") is True
    assert res["applied"] == 0
    assert cloud.any_changes_calls == 1  # 调了一次预检 RPC
    assert cloud.pull_remote_calls == 1  # 但 Lane A cell_state 仍必须拉


def test_idle_precheck_fail_safe_does_not_skip(tmp_path, monkeypatch):
    # P1 fail-safe(铁律 不遗漏): 服务器答"有变化"(True)或 RPC 不可用(None)→ 绝不跳过, 照常全量 pull。
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    db = open_db(str(tmp_path / "t.db"))
    res_changes = SyncEngine(_FakeCloud(any_changes=True), db).pull()
    assert res_changes.get("idle_skipped") is None  # 有变化 → 不跳过
    res_unavail = SyncEngine(_FakeCloud(any_changes=None), db).pull()
    assert res_unavail.get("idle_skipped") is None  # RPC 不可用 → fail-safe 不跳过


def test_idle_precheck_explicit_off_no_rpc_call(tmp_path, monkeypatch):
    # flag 显式关(COSTFLOW_SYNC_IDLE_PRECHECK=0)→ 不调预检 RPC、不跳过(可一键回退老行为)。
    import costflow.services.sync_engine as se

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", False)
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(any_changes=False)
    res = SyncEngine(cloud, db).pull()
    assert res.get("idle_skipped") is None
    assert cloud.any_changes_calls == 0


def test_idle_precheck_does_not_skip_cell_state_lane(tmp_path, monkeypatch):
    # 普通单元格编辑走 Lane A cell_state, 不在 cf_any_changes 的 MIRROR_ENTITIES 预检范围内。
    import costflow.services.sync_engine as se

    class _CellStateCloud(_FakeCloud):
        def pull_remote_changes(self, progress=None):
            self.pull_remote_calls += 1
            return (1, [])

    monkeypatch.setattr(se, "SYNC_IDLE_PRECHECK", True)
    db = open_db(str(tmp_path / "t.db"))
    cloud = _CellStateCloud(
        any_changes=False,
        remote={"cloud_project_master": [{"project_id": "SHOULD_NOT_PULL", "updated_at": "9.0"}]},
    )
    res = SyncEngine(cloud, db).pull()

    assert res.get("idle_skipped") is True
    assert res["applied"] == 0
    assert res["cell_state"] == 1
    assert cloud.pull_remote_calls == 1
    assert (
        db.fetchone("SELECT 1 FROM cloud_project_master WHERE project_id='SHOULD_NOT_PULL'") is None
    )


def test_partial_payload_pushes_full_canonical_row(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", project_type="新建")
    q = SyncQueueDAO(db)
    # The real enqueue payload only carries the changed field — NOT the whole row.
    q.enqueue(
        entity_type="project_profile",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001", "cost_owner": "Amy"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()

    assert res["status"] == "ok"
    assert res["pushed"] == 1 and res["failed"] == 0
    table, rows = cloud.pushed[0]
    assert table == "cloud_project_profile"
    # The full row is pushed — including project_type, which the payload never mentioned.
    assert rows[0]["project_type"] == "新建"
    assert rows[0]["cost_owner"] == "Amy"
    assert rows[0]["project_id"] == "S0001"
    # queue fully drained
    assert q.pending() == []
    db.close()


def test_soft_delete_uses_same_upsert_channel(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_project_mapping(org_id, source_project_token, project_id, "
        "is_deleted, deleted_at, created_at, updated_at, revision) "
        "VALUES('local','tok-1','S0001',1,'9.0','1.0','9.0',2)"
    )
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="project_mapping",
        entity_key="tok-1",
        action="delete",
        payload={"org_id": "local", "source_project_token": "tok-1"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()

    assert res["deleted"] == 1 and res["pushed"] == 0
    table, rows = cloud.pushed[0]
    assert table == "cloud_project_mapping"
    assert rows[0]["is_deleted"] == 1  # soft delete, not a hard DELETE
    db.close()


def test_unknown_entity_skipped_and_left_pending(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="account_request",  # handled by admin_service, not this engine
        entity_key="r1",
        action="upsert",
        payload={"org_id": "local"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()

    assert res["skipped_unknown"] == 1 and res["pushed"] == 0
    assert cloud.pushed == []
    assert len(q.pending()) == 1  # untouched — another channel will handle it
    db.close()


def test_noop_when_logged_out(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db)
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="project_profile",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001"},
    )
    cloud = _FakeCloud(logged_in=False)
    res = SyncEngine(cloud, db).push()

    assert res["status"] == "offline"
    assert cloud.pushed == [] and cloud.cell_state_calls == 0
    assert len(q.pending()) == 1  # offline never touches the queue
    db.close()


def test_skips_after_max_attempts(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db)
    q = SyncQueueDAO(db)
    qid = q.enqueue(
        entity_type="project_profile",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001"},
    )
    db.execute("UPDATE sync_queue SET attempts=? WHERE id=?", (MAX_ATTEMPTS, qid))
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()

    assert res["skipped_maxattempts"] == 1 and res["pushed"] == 0
    assert cloud.pushed == []
    # B6: 毒丸项置 dead, 离开 pending, 不再每周期重扫; dead_count 报警。
    row = db.fetchone("SELECT status FROM sync_queue WHERE id=?", (qid,))
    assert row["status"] == "dead"
    assert q.pending() == [] and q.dead_count() == 1
    db.close()


def test_push_dedupes_same_key(tmp_path):
    """同 (entity_type, entity_key) 多条 pending → 只推一次, 其余销账(抽干总读本地最新)。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, project_id="S0001")
    q = SyncQueueDAO(db)
    for _ in range(3):  # 同一行排了 3 条
        q.enqueue(
            entity_type="project_profile",
            entity_key="S0001",
            action="upsert",
            payload={"org_id": "local", "project_id": "S0001"},
        )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1  # 只推一次
    assert len(cloud.pushed) == 1
    assert q.pending() == []  # 3 条都销账
    db.close()


def test_purge_terminal_drops_old_done_dead(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    q = SyncQueueDAO(db)
    qid = q.enqueue(entity_type="x", entity_key="k", action="upsert", payload={})
    q.mark_done(qid)
    # 人为把它的 updated_at 调到 10 天前
    db.execute(
        "UPDATE sync_queue SET updated_at=updated_at-?, status='done' WHERE id=?", (10 * 86400, qid)
    )
    removed = q.purge_terminal(older_than_seconds=7 * 86400)
    assert removed == 1
    db.close()


def test_transient_failure_marks_failed_and_retries(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db)
    q = SyncQueueDAO(db)
    qid = q.enqueue(
        entity_type="project_profile",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001"},
    )
    res = SyncEngine(_BoomCloud(), db).push()

    assert res["failed"] == 1 and res["pushed"] == 0
    row = db.fetchone("SELECT attempts, status FROM sync_queue WHERE id=?", (qid,))
    assert row["attempts"] == 1 and row["status"] == "pending"  # stays for next try
    db.close()


def test_cell_state_lane_always_runs(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert cloud.cell_state_calls == 1
    assert res["status"] == "ok"
    db.close()


# --- M4.1: master-data entities (org-scoped + id-PK) ---------------------------


def test_drains_project_master_org_scoped(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_name, "
        "created_at, updated_at, revision, is_deleted) VALUES('local','S0001','100 Main',"
        "'1.0','1.0',1,0)"
    )
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="project_master",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1
    table, rows = cloud.pushed[0]
    assert table == "cloud_project_master"
    assert rows[0]["project_name"] == "100 Main"
    db.close()


def test_project_master_push_keeps_hidden_uid_when_number_changes(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_number, project_name, "
        "created_at, updated_at, revision, is_deleted) VALUES('local','project-uid','S0999',"
        "'100 Main','1.0','1.0',1,0)"
    )
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="project_master",
        entity_key="project-uid",
        action="upsert",
        payload={"org_id": "local", "project_id": "project-uid"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1
    table, rows = cloud.pushed[0]
    assert table == "cloud_project_master"
    assert rows[0]["project_id"] == "project-uid"
    assert rows[0]["project_number"] == "S0999"
    db.close()


def test_drains_worker_master_id_pk(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    # id-PK table: re-read still matches via "org_id=? AND id=?".
    db.execute(
        "INSERT INTO cloud_worker_master(id, org_id, worker_name, labor_trade, "
        "created_at, updated_at, revision, is_deleted) VALUES('w1','local','张三','木工',"
        "'1.0','1.0',1,0)"
    )
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="worker_master",
        entity_key="w1",
        action="upsert",
        payload={"org_id": "local", "id": "w1"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1
    table, rows = cloud.pushed[0]
    assert table == "cloud_worker_master"
    assert rows[0]["worker_name"] == "张三" and rows[0]["id"] == "w1"
    db.close()


def test_drains_custom_cell_value_multi_key(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    # 3-column logical key (view_key, row_key, column_key) — exercises the multi-col re-read.
    db.execute(
        "INSERT INTO cloud_custom_cell_values(org_id, view_key, row_key, column_key, value, "
        "created_at, updated_at, revision, is_deleted) "
        "VALUES('local','project_info','S0001','custom_note','hi','1.0','1.0',1,0)"
    )
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="custom_cell_value",
        entity_key="project_info:S0001:custom_note",
        action="upsert",
        payload={
            "org_id": "local",
            "view_key": "project_info",
            "row_key": "S0001",
            "column_key": "custom_note",
        },
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1
    table, rows = cloud.pushed[0]
    assert table == "cloud_custom_cell_values" and rows[0]["value"] == "hi"
    db.close()


def test_enqueue_helper_guards_on_configured(tmp_path):
    """_v2_enqueue_sync only queues when the cloud is configured (single-machine/tests
    never accumulate a queue, per risk R12)."""
    from costflow.app.main_window import MainWindow

    db = open_db(str(tmp_path / "t.db"))

    class _Win:
        pass

    w = _Win()
    w._costflow_db = db
    w._v2_enqueue_sync = MainWindow._v2_enqueue_sync.__get__(w, _Win)
    q = SyncQueueDAO(db)

    # Unconfigured → no row queued.
    w._costflow_cloud = type("C", (), {"is_configured": False})()
    w._v2_enqueue_sync("project_master", "S1", {"org_id": "local", "project_id": "S1"})
    assert q.pending() == []

    # Configured → queued.
    w._costflow_cloud = type("C", (), {"is_configured": True})()
    w._v2_enqueue_sync("project_master", "S1", {"org_id": "local", "project_id": "S1"})
    pend = q.pending()
    assert len(pend) == 1 and pend[0]["entity_type"] == "project_master"
    db.close()


# --- M4.1c: contract ledger fans out head + all its lines -----------------------


def _bind_contract_helper(db, configured=True):
    """Bind ``_v2_enqueue_contract_sync`` (+ its ``_v2_enqueue_sync`` dependency) onto a bare
    object, so the helper can be exercised without constructing a real MainWindow."""
    from costflow.app.main_window import MainWindow

    class _Win:
        pass

    w = _Win()
    w._costflow_db = db
    w._costflow_cloud = type("C", (), {"is_configured": configured})()
    w._v2_enqueue_sync = MainWindow._v2_enqueue_sync.__get__(w, _Win)
    w._v2_enqueue_contract_sync = MainWindow._v2_enqueue_contract_sync.__get__(w, _Win)
    return w


def test_enqueue_contract_sync_fans_out_to_lines(tmp_path):
    """一条合同改动 → 入队合同头 + 它名下全部明细行(含已软删的, 为推 tombstone)。"""
    from costflow.db import ContractLedgerDAO

    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract("local", contract_name="基础工程")
    l1 = dao.upsert_line("local", cid, scope_cost_code="03-00", split_amount=100.0, project_id="P1")
    l2 = dao.upsert_line("local", cid, scope_cost_code="04-00", split_amount=200.0, project_id="P1")
    dao.soft_delete_line("local", l2)  # 软删的明细也要进队列(别机才知道删)

    w = _bind_contract_helper(db)
    w._v2_enqueue_contract_sync(cid)

    pend = SyncQueueDAO(db).pending()
    keys = {(p["entity_type"], p["entity_key"]) for p in pend}
    assert ("contract_ledger", cid) in keys
    assert ("contract_ledger_line", l1) in keys
    assert ("contract_ledger_line", l2) in keys  # 软删行也入队
    db.close()


def test_enqueue_contract_sync_guards_unconfigured(tmp_path):
    """未配置云端 → 合同同步整体空转, 不入队(单机零积压, R12)。"""
    from costflow.db import ContractLedgerDAO

    db = open_db(str(tmp_path / "t.db"))
    cid = ContractLedgerDAO(db).upsert_contract("local", contract_name="X")
    w = _bind_contract_helper(db, configured=False)
    w._v2_enqueue_contract_sync(cid)
    assert SyncQueueDAO(db).pending() == []
    db.close()


# --- M4.1d: bulk-import full-table enqueue (updates + tombstones) ----------------


def _bind_full_helper(db, configured=True):
    from costflow.app.main_window import MainWindow

    class _Win:
        pass

    w = _Win()
    w._costflow_db = db
    w._costflow_cloud = type("C", (), {"is_configured": configured})()
    w._v2_enqueue_sync = MainWindow._v2_enqueue_sync.__get__(w, _Win)
    w._v2_enqueue_master_table_full = MainWindow._v2_enqueue_master_table_full.__get__(w, _Win)
    return w


def test_enqueue_master_table_full_includes_deleted(tmp_path):
    """批量导入收尾: 整表入队应含已软删行(覆盖导入的 tombstone 也要同步给别机)。"""
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, "
        "updated_at, revision, is_deleted) VALUES('local','S1','A','1','1',1,0)"
    )
    db.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, "
        "updated_at, revision, is_deleted, deleted_at) VALUES('local','S2','B','1','1',2,1,'9')"
    )
    w = _bind_full_helper(db)
    w._v2_enqueue_master_table_full("project_master", "cloud_project_master", "project_id")
    keys = {(p["entity_type"], p["entity_key"]) for p in SyncQueueDAO(db).pending()}
    assert ("project_master", "S1") in keys
    assert ("project_master", "S2") in keys  # 已软删行也入队
    db.close()


def test_enqueue_master_table_full_guards_unconfigured(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, "
        "updated_at, revision, is_deleted) VALUES('local','S1','A','1','1',1,0)"
    )
    w = _bind_full_helper(db, configured=False)
    w._v2_enqueue_master_table_full("project_master", "cloud_project_master", "project_id")
    assert SyncQueueDAO(db).pending() == []
    db.close()


# --- M4.2: pull mirror tables (numeric LWW + conflict log + per-table watermark) -


def _remote_profile(project_id="S0001", updated_at="5.0", **cols):
    base = {
        "org_id": "local",
        "project_id": project_id,
        "project_type": "改建",
        "cost_owner": "Bob",
        "created_at": "1.0",
        "updated_at": updated_at,
        "revision": 9,
        "is_deleted": 0,
    }
    base.update(cols)
    return base


def test_pull_applies_brand_new_remote_row(tmp_path):
    """本地没有的远端行 → 直接落地; 水位线推进到该行 ts。"""
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(remote={"cloud_project_profile": [_remote_profile(updated_at="7.0")]})
    res = SyncEngine(cloud, db).pull()
    assert res["status"] == "ok" and res["applied"] == 1
    row = db.fetchone(
        "SELECT cost_owner, project_type FROM cloud_project_profile WHERE project_id='S0001'"
    )
    assert row["cost_owner"] == "Bob" and row["project_type"] == "改建"
    wm = db.fetchone("SELECT value FROM sync_state WHERE key='pull_wm:project_profile'")
    assert float(wm["value"]) == 7.0
    db.close()


def test_pull_lww_remote_newer_overwrites(tmp_path):
    """远端较新 → 覆盖本地(后写赢)。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", updated_at="1.0")
    cloud = _FakeCloud(
        remote={"cloud_project_profile": [_remote_profile(cost_owner="Bob", updated_at="9.0")]}
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1 and res["conflicts"] == 0
    row = db.fetchone("SELECT cost_owner FROM cloud_project_profile WHERE project_id='S0001'")
    assert row["cost_owner"] == "Bob"  # 远端较新覆盖
    db.close()


def test_pull_lww_local_newer_kept(tmp_path):
    """A3: revision 相等 → 回退 updated_at 墙钟当 tiebreaker; 本地墙钟较新 → 保留本地(不回退)。

    (本地 rev=1/ts=9.0 vs 远端 rev=1/ts=2.0 → 同 revision, 本地墙钟新 → 留本地。)"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", updated_at="9.0")  # 本地 revision 默认 1
    cloud = _FakeCloud(
        remote={
            "cloud_project_profile": [
                _remote_profile(cost_owner="Bob", updated_at="2.0", revision=1)
            ]
        }
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1 and res["skipped_stale"] == 0
    assert ConflictLogDAO(db).unresolved_count() == 0
    row = db.fetchone("SELECT cost_owner FROM cloud_project_profile WHERE project_id='S0001'")
    assert row["cost_owner"] == "Bob"  # 无 pending 的本地旧缓存不能阻挡云端显示权威
    db.close()


def test_pull_cloud_authority_overwrites_non_pending_local_cache_even_if_local_revision_higher(
    tmp_path,
):
    """无 pending 的本地旧缓存即使 revision 更高, 也不能阻挡云端显示权威。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", updated_at="1.0", revision=5)
    cloud = _FakeCloud(
        remote={
            "cloud_project_profile": [
                _remote_profile(cost_owner="Bob", updated_at="9.0", revision=2)
            ]
        }
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1 and res["skipped_stale"] == 0
    assert ConflictLogDAO(db).unresolved_count() == 0
    row = db.fetchone("SELECT cost_owner FROM cloud_project_profile WHERE project_id='S0001'")
    assert row["cost_owner"] == "Bob"
    db.close()


def test_pull_a3_remote_higher_revision_wins_despite_older_wallclock(tmp_path):
    """A3 对照: 远端 revision 更高 → 即便远端墙钟更旧也应用远端(远端改得更多, 该赢)。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", updated_at="9.0", revision=2)
    cloud = _FakeCloud(
        remote={
            "cloud_project_profile": [
                _remote_profile(cost_owner="Bob", updated_at="1.0", revision=5)
            ]
        }
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1 and res["skipped_stale"] == 0
    row = db.fetchone("SELECT cost_owner FROM cloud_project_profile WHERE project_id='S0001'")
    assert row["cost_owner"] == "Bob"  # 远端 revision 更高 → 应用远端(墙钟更旧也不影响)
    db.close()


def test_a3_table_without_revision_falls_back_to_wallclock(tmp_path):
    """A3 防御: 个别表/旧库未迁移没有 revision 列 → _table_has_revision=False, pull 退回墙钟比较,
    绝不能因 SELECT revision 报错而让该表水位线永远卡住(否则每轮重拉 = 卡顿/漏行)。"""
    db = open_db(str(tmp_path / "t.db"))
    eng = SyncEngine(_FakeCloud(), db)
    assert eng._table_has_revision("cloud_project_profile") is True  # 有 revision → 走 OCC
    db.execute("CREATE TABLE _norev(org_id TEXT, k TEXT, updated_at REAL)")  # 造一张无 revision 表
    assert eng._table_has_revision("_norev") is False  # 无 revision → 退回墙钟, 不报错
    # 审计 #4(2026-06-21): split_rows v28 起**物理上有** revision 列, 但它非单调(INSERT OR REPLACE 重置)、
    # 服务器也未对它挂 OCC → 必须强制走墙钟 LWW(两侧口径一致)。断言: 列在、但 _table_has_revision 返 False。
    assert "revision" in {r["name"] for r in db.fetchall("PRAGMA table_info(split_rows)")}
    assert eng._table_has_revision("split_rows") is False  # 有列也强制墙钟(非权威主序)
    db.close()


def test_pull_applies_cloud_over_local_pending_edit_with_conflict(tmp_path):
    """远端较新且本地仍 pending → 显示采用云端, 本地 pending 草稿进冲突箱并退休队列。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", updated_at="1.0")
    SyncQueueDAO(db).enqueue(
        entity_type="project_profile",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001"},
    )
    cloud = _FakeCloud(
        remote={"cloud_project_profile": [_remote_profile(cost_owner="Bob", updated_at="9.0")]}
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1
    assert res["cloud_overrode_local"] == 1 and res["conflicts"] == 1
    conflicts = ConflictLogDAO(db).unresolved()
    assert len(conflicts) == 1
    assert conflicts[0]["entity_type"] == "project_profile"
    assert conflicts[0]["entity_key"] == "S0001"
    assert "Amy" in (conflicts[0].get("payload_json") or "")
    row = db.fetchone("SELECT cost_owner FROM cloud_project_profile WHERE project_id='S0001'")
    assert row["cost_owner"] == "Bob"
    pending = db.fetchone(
        "SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='project_profile' "
        "AND entity_key='S0001' AND status='pending'"
    )
    assert int(pending["n"]) == 0
    db.close()


def test_pull_overwrites_local_when_not_pending(tmp_path):
    """对照: 本地此键**不在** pending(本地已与云端同步、无未推改动)→ 远端较新仍正常后写赢覆盖。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, cost_owner="Amy", updated_at="1.0")  # 不入队 = 无未推改动
    cloud = _FakeCloud(
        remote={"cloud_project_profile": [_remote_profile(cost_owner="Bob", updated_at="9.0")]}
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1 and res["protected_local"] == 0
    row = db.fetchone("SELECT cost_owner FROM cloud_project_profile WHERE project_id='S0001'")
    assert row["cost_owner"] == "Bob"  # 无本地未推改动 → 远端较新正常覆盖
    db.close()


def test_pull_cloud_authority_overwrites_non_pending_user_modified_split_without_conflict(
    tmp_path,
):
    """旧 user_modified 拆分缓存没有 pending 队列时直接采用云端, 不再制造用户看不懂的冲突。"""
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        """
        INSERT INTO split_rows(
            org_id, row_id, record_id, parent_row_id, level, sort_order, project_name, cost_code,
            split_amount, split_basis, warning_flags, recognized_project_id,
            recognized_project_name, recognized_cost_code, is_user_modified, updated_at,
            revision, is_deleted
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            "local",
            "row-1",
            101,
            "",
            3,
            1,
            "Old project",
            "01-00",
            100.0,
            "old local cache",
            "[]",
            "S0001",
            "Old project",
            "01-00",
            1,
            "999.0",
            1,
            0,
        ),
    )
    remote = {
        "org_id": "local",
        "row_id": "row-1",
        "record_id": 101,
        "parent_row_id": "",
        "level": 3,
        "sort_order": 1,
        "project_name": "Cloud project",
        "cost_code": "02-00",
        "split_amount": 200.0,
        "split_basis": "cloud current",
        "warning_flags": "[]",
        "recognized_project_id": "S0001",
        "recognized_project_name": "Cloud project",
        "recognized_cost_code": "02-00",
        "is_user_modified": 1,
        "updated_at": "1.0",
        "revision": 1,
        "is_deleted": 0,
    }
    res = SyncEngine(_FakeCloud(remote={"split_rows": [remote]}), db).pull()

    assert res["applied"] == 1
    assert ConflictLogDAO(db).unresolved_count() == 0
    row = db.fetchone("SELECT split_amount, cost_code FROM split_rows WHERE row_id='row-1'")
    assert float(row["split_amount"]) == 200.0
    assert row["cost_code"] == "02-00"
    db.close()


def test_pull_watermark_is_max_seen_not_wallclock(tmp_path):
    """R6: 水位线取「已见最大远端 ts」(10 与 20 → 20.0), 绝不用本地墙钟(time.time()≫20)。"""
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        remote={
            "cloud_project_profile": [
                _remote_profile(project_id="A", updated_at="10.0"),
                _remote_profile(project_id="B", updated_at="20.0"),
            ]
        }
    )
    SyncEngine(cloud, db).pull()
    wm = db.fetchone("SELECT value FROM sync_state WHERE key='pull_wm:project_profile'")
    assert float(wm["value"]) == 20.0  # 已见最大, 不是 time.time()
    db.close()


def test_pull_soft_delete_travels_down(tmp_path):
    """远端软删行(is_deleted=1)带 updated_at 被拉下 → 本地按 LWW 落地软删状态。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, updated_at="1.0", is_deleted=0)
    cloud = _FakeCloud(
        remote={
            "cloud_project_profile": [
                _remote_profile(updated_at="9.0", is_deleted=1, deleted_at="9.0")
            ]
        }
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1
    row = db.fetchone("SELECT is_deleted FROM cloud_project_profile WHERE project_id='S0001'")
    assert int(row["is_deleted"]) == 1
    db.close()


def test_pull_multi_key_custom_cell_value(tmp_path):
    """3 列逻辑主键(view/row/col)的镜像表也能正确拉取+落地。"""
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        remote={
            "cloud_custom_cell_values": [
                {
                    "org_id": "local",
                    "view_key": "project_info",
                    "row_key": "S0001",
                    "column_key": "note",
                    "value": "远端值",
                    "created_at": "1.0",
                    "updated_at": "5.0",
                    "revision": 1,
                    "is_deleted": 0,
                }
            ]
        }
    )
    res = SyncEngine(cloud, db).pull()
    assert res["applied"] == 1
    row = db.fetchone(
        "SELECT value FROM cloud_custom_cell_values WHERE view_key='project_info' "
        "AND row_key='S0001' AND column_key='note'"
    )
    assert row["value"] == "远端值"
    db.close()


def test_pull_offline_noop(tmp_path):
    """未登录 → status=offline, 不动本地, 不调 cell_state 下行。"""
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(logged_in=False, remote={"cloud_project_profile": [_remote_profile()]})
    res = SyncEngine(cloud, db).pull()
    assert res["status"] == "offline" and cloud.pull_remote_calls == 0
    assert db.fetchone("SELECT 1 FROM cloud_project_profile") is None
    db.close()


def test_pull_cell_state_lane_always_runs(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).pull()
    assert cloud.pull_remote_calls == 1 and res["status"] == "ok"
    db.close()


def test_pull_leaves_watermark_when_a_row_fails_to_apply(tmp_path):
    """硬审计 critical 修复: 某行 apply 失败 → 水位线**不推进** → 下次整表重拉, 绝不永久漏行。"""
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        remote={
            "cloud_project_profile": [
                _remote_profile(project_id="OK", updated_at="10.0"),
                _remote_profile(project_id="BOOM", updated_at="20.0"),
            ]
        }
    )

    class _BoomEngine(SyncEngine):
        def _apply_remote(self, mirror, etype, remote, rts, pending, result):
            if remote.get("project_id") == "BOOM":
                raise RuntimeError("boom apply")
            return super()._apply_remote(mirror, etype, remote, rts, pending, result)

    _BoomEngine(cloud, db).pull()
    # 有行失败 → 水位线没推进(留在 0/无), 下次会重拉(包含 BOOM 行)。
    wm = db.fetchone("SELECT value FROM sync_state WHERE key='pull_wm:project_profile'")
    assert wm is None or float(wm["value"]) == 0.0
    # 但 OK 行照样应用了(单行失败不连累其余)。
    assert db.fetchone("SELECT 1 FROM cloud_project_profile WHERE project_id='OK'") is not None
    db.close()


def test_pull_watermark_held_back_logs_persistently_and_dedups(tmp_path, monkeypatch):
    """#6(纯可观测): 某表 apply 失败致水位线 held-back → 写一条**持久**警告日志(打包版可查),
    本会话内同表去重只写一次(防每 ~20s 一个 tick 刷屏)。语义不变=水位线仍不推进(不漏行)。"""
    from costflow.services import error_guard

    calls: list = []
    monkeypatch.setattr(
        error_guard, "log_exception", lambda exc, context="": calls.append((str(exc), context))
    )

    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        remote={"cloud_project_profile": [_remote_profile(project_id="BOOM", updated_at="20.0")]}
    )

    class _BoomEngine(SyncEngine):
        def _apply_remote(self, mirror, etype, remote, rts, pending, result):
            raise RuntimeError("boom apply")

    eng = _BoomEngine(cloud, db)
    eng.pull()
    # 写了一条持久日志(含表名 + held-back 上下文标识)
    assert len(calls) == 1
    assert "project_profile" in calls[0][0]
    assert "held-back" in calls[0][1]
    # 语义不变: 水位线没推进(下次整表重拉=不漏行)
    wm = db.fetchone("SELECT value FROM sync_state WHERE key='pull_wm:project_profile'")
    assert wm is None or float(wm["value"]) == 0.0

    # 第二轮同样失败 → 去重, 不再重复写(防刷屏)
    eng.pull()
    assert len(calls) == 1
    db.close()


def test_pull_gte_boundary_row_not_dropped(tmp_path):
    """边界 tie: 新行与水位线 ts 相等, .gte 仍能取到(用 .gt 会永久漏)。"""
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        remote={"cloud_project_profile": [_remote_profile(project_id="A", updated_at="5.0")]}
    )
    eng = SyncEngine(cloud, db)
    eng.pull()  # 水位线 → 5.0
    # 之后另一台机器写了 B, 也恰好 ts=5.0(批量共享 now 很常见)。
    cloud.remote["cloud_project_profile"].append(_remote_profile(project_id="B", updated_at="5.0"))
    eng.pull()
    assert db.fetchone("SELECT 1 FROM cloud_project_profile WHERE project_id='B'") is not None
    db.close()


def test_lane_a_cell_state_watermark_is_max_remote_ts_not_wallclock(tmp_path):
    """硬审计 critical 修复: cell_state(车道A) 水位线取「已见最大远端 ts」, 绝不用本地墙钟。"""
    from costflow.services.cloud import CONFIG_KEYS, CloudClient

    db = open_db(str(tmp_path / "t.db"))
    client = CloudClient(db)
    client._user_id = "u1"  # is_logged_in
    client._configured = True

    class _Resp:
        def __init__(self, data):
            self.data = data

    class _Q:
        def __init__(self, rows):
            self._rows, self._val = rows, 0.0
            self._s, self._e = 0, None

        def select(self, *a):
            return self

        def gte(self, col, val):
            self._val = float(val)
            return self

        def order(self, col):  # 审计 H2: pull_remote_changes 现分页, 走 order+range
            return self

        def range(self, start, end):
            self._s, self._e = start, end
            return self

        def execute(self):
            data = [r for r in self._rows if float(r["updated_at"]) >= self._val]
            if self._e is not None:
                data = data[self._s : self._e + 1]
            return _Resp(data)

    class _C:
        def __init__(self, rows):
            self._rows = rows

        def table(self, name):
            return _Q(self._rows)

    client._client = _C([{"record_id": 1, "column": "x", "value": "v", "updated_at": 30.0}])
    applied, conflicts = client.pull_remote_changes()
    assert applied == 1
    wm = float(client._setting(CONFIG_KEYS["last_pull"]) or 0.0)
    assert wm == 30.0  # = 最大远端 ts, 不是 time.time()(那会是 ~1.7e9)
    db.close()


def test_sync_pushes_then_pulls(tmp_path):
    """sync() = 先 push 后 pull: 本地待推被抽干, 远端新行被拉下。"""
    db = open_db(str(tmp_path / "t.db"))
    _seed_profile(db, project_id="L1", cost_owner="Local", updated_at="1.0")
    SyncQueueDAO(db).enqueue(
        entity_type="project_profile",
        entity_key="L1",
        action="upsert",
        payload={"org_id": "local", "project_id": "L1"},
    )
    cloud = _FakeCloud(
        remote={"cloud_project_profile": [_remote_profile(project_id="R1", updated_at="5.0")]}
    )
    res = SyncEngine(cloud, db).sync()
    assert res["push"]["pushed"] == 1  # 本地 L1 推上去
    assert res["pull"]["applied"] == 1  # 远端 R1 拉下来
    assert db.fetchone("SELECT 1 FROM cloud_project_profile WHERE project_id='R1'") is not None
    db.close()


# ---------------------------------------------------------------------------
# B4 冲突收件箱: 车道 A 冲突过去只计数就丢, 现在落地到 conflict_log(去重)。
# ---------------------------------------------------------------------------


class _ConflictCloud(_FakeCloud):
    """pull_remote_changes 每次返回固定的一条车道 A 冲突(模拟两人改同一格)。"""

    def pull_remote_changes(self, progress=None):
        from costflow.services.cloud import SyncConflict

        self.pull_remote_calls += 1
        return (
            0,
            [
                SyncConflict(
                    record_id=42,
                    column="amount",
                    local_value="100",
                    local_updated_at=5.0,
                    remote_value="200",
                    remote_updated_at=9.0,
                )
            ],
        )


class _ChangingConflictCloud(_FakeCloud):
    """同一格的本地草稿值变化时, 应追加新的冲突草稿。"""

    def pull_remote_changes(self, progress=None):
        from costflow.services.cloud import SyncConflict

        self.pull_remote_calls += 1
        local_value = "100" if self.pull_remote_calls == 1 else "101"
        return (
            0,
            [
                SyncConflict(
                    record_id=42,
                    column="amount",
                    local_value=local_value,
                    local_updated_at=5.0 + self.pull_remote_calls,
                    remote_value="200",
                    remote_updated_at=9.0,
                )
            ],
        )


def test_pull_persists_lane_a_conflict_to_inbox(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    res = SyncEngine(_ConflictCloud(), db).pull()
    assert res["cell_state_conflicts"] == 1
    rows = ConflictLogDAO(db).unresolved()
    assert len(rows) == 1
    r = rows[0]
    assert r["entity_type"] == "cell_state"
    assert r["entity_key"] == "42:amount"
    assert r["local_value"] == "100" and r["remote_value"] == "200"
    db.close()


def test_pull_dedupes_lane_a_conflict_across_pulls(tmp_path):
    """同一格完全相同的冲突每 ~20 秒拉取都会重算; 收件箱只留一条未处理。"""
    db = open_db(str(tmp_path / "t.db"))
    eng = SyncEngine(_ConflictCloud(), db)
    eng.pull()
    eng.pull()
    eng.pull()
    assert ConflictLogDAO(db).unresolved_count() == 1
    db.close()


def test_pull_keeps_new_lane_a_draft_on_same_key(tmp_path):
    """同一格后续产生新的本地草稿值时, 不得被旧未处理冲突吞掉。"""
    db = open_db(str(tmp_path / "t.db"))
    eng = SyncEngine(_ChangingConflictCloud(), db)
    eng.pull()
    eng.pull()
    eng.pull()
    rows = ConflictLogDAO(db).unresolved()
    assert [r["local_value"] for r in rows] == ["100", "101"]
    db.close()


def test_resolved_lane_a_conflict_can_reappear(tmp_path):
    """标记已处理后, 若该格仍与云端不一致(下次拉取又报)→ 允许重新出现一条新的未处理记录。"""
    db = open_db(str(tmp_path / "t.db"))
    clog = ConflictLogDAO(db)
    eng = SyncEngine(_ConflictCloud(), db)
    eng.pull()
    clog.resolve_all(resolution="acknowledged", resolved_by="tester")
    assert clog.unresolved_count() == 0
    eng.pull()  # 仍不一致 → 再记一条
    assert clog.unresolved_count() == 1
    db.close()


# ===========================================================================
# S1 空转闸(同步重做·2026-06-25): 真没写东西的一轮 sync 跳过 WAL checkpoint。
# 只影响"何时回收 WAL", 不动任何同步内容/水位线/LWW。flag=SYNC_IDLE_GATE。
# ===========================================================================
def test_tick_wrote_detects_writes():
    """_tick_wrote: 任一写动作计数>0 → True; 全 0(空转)→ False; source_applied 是 list 按长度计。"""
    assert SyncEngine._tick_wrote({"pushed": 0, "deleted": 0}, {"applied": 0}) is False
    assert SyncEngine._tick_wrote({"pushed": 1}, {}) is True
    assert SyncEngine._tick_wrote({"deleted": 2}, {}) is True
    assert SyncEngine._tick_wrote({}, {"applied": 3}) is True
    assert SyncEngine._tick_wrote({}, {"split_applied": 1}) is True
    assert SyncEngine._tick_wrote({}, {"source_applied": ["speed", "ramp"]}) is True
    assert SyncEngine._tick_wrote({"cell_state": 1}, {}) is True
    # 缺字段/None → 当 0(无数据=没写=不必 checkpoint), 不抛错
    assert SyncEngine._tick_wrote(None, None) is False


def test_idle_sync_skips_checkpoint_active_sync_runs_it(tmp_path):
    """空转一轮 sync → 不 checkpoint; 有改动可推的一轮 → 照常 checkpoint 一次。"""
    db = open_db(str(tmp_path / "t.db"))
    calls = {"n": 0}
    orig = db.checkpoint

    def _spy(*a, **k):
        calls["n"] += 1
        return orig(*a, **k)

    db.checkpoint = _spy  # type: ignore[assignment]

    cloud = _FakeCloud()
    # 空转: 队列空、远端空 → 这轮不写任何行 → 跳过 checkpoint。
    SyncEngine(cloud, db).sync()
    assert calls["n"] == 0

    # 有一条本地改动可推 → 这轮真写(推 1 行)→ checkpoint 跑一次。
    _seed_profile(db, cost_owner="Amy")
    SyncQueueDAO(db).enqueue(
        entity_type="project_profile",
        entity_key="S0001",
        action="upsert",
        payload={"org_id": "local", "project_id": "S0001", "cost_owner": "Amy"},
    )
    SyncEngine(cloud, db).sync()
    assert calls["n"] == 1
    db.close()
