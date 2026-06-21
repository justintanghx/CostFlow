"""独立审计(2026-06-21)发现并修复的真洞守卫:
- H2: cell_state(Lane A, 最大表)拉取分页, 防 PostgREST ~1000 行静默截断+水位线越过永久漏行;
- H4: rename_tab(预算改项目, 就地改主键)为旧键留软删 tombstone + 明细行随搬, 防别机孤儿;
- H5: 承诺索引缓存指纹纳入项目/供应商主数据, 改主数据/别名也失效(否则返回旧承诺/旧对齐)。
(H3 是服务器 SQL 修正——OCC 只挂握手镜像表, 不误挂 source_batches/audit_log; H1 见报告, 暂未自动修。)
"""

from types import SimpleNamespace

from costflow.db import MasterDataMirrorDAO, ProjectBudgetVersionDAO, open_db
from costflow.services.split_cache import _master_data_fingerprint


class _FakeQ:
    def __init__(self, rows):
        self.rows = rows
        self._s = 0
        self._e = None
        self._ordered = []

    def select(self, sel):
        return self

    def gte(self, col, val):
        return self

    def order(self, col):
        self._ordered.append(col)
        return self

    def range(self, start, end):
        self._s, self._e = start, end
        return self

    def execute(self):
        class _R:
            pass

        r = _R()
        data = self.rows
        if self._ordered:
            data = sorted(data, key=lambda x: tuple(str(x.get(c)) for c in self._ordered))
        r.data = data[self._s : self._e + 1]
        return r


class _FakeClient:
    def __init__(self, rows):
        self.rows = rows

    def table(self, t):
        return _FakeQ(self.rows)


def test_pull_remote_changes_pages_cell_state(monkeypatch, tmp_path):
    from costflow.services.cloud import CloudClient

    db = open_db(str(tmp_path / "t.db"))
    cc = CloudClient(db)
    monkeypatch.setattr(type(cc), "is_logged_in", property(lambda self: True))
    backing = [
        {"record_id": i, "column": "c", "value": str(i), "updated_at": 5.0} for i in range(2500)
    ]
    monkeypatch.setattr(cc, "_ensure_client", lambda: _FakeClient(backing))
    applied, conflicts = cc.pull_remote_changes()
    n = db.fetchone("SELECT COUNT(*) AS n FROM cell_state")
    assert int(n["n"]) == 2500, f"cell_state 分页漏行(只拉到首页): {int(n['n'])}"
    db.close()


def test_rename_tab_leaves_old_key_tombstones_and_moves_rows(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(
        "local", "OLD", {"version_id": "v1", "imported_at": "1.0", "budget_amount": 100.0}
    )
    db.execute(
        "INSERT INTO cloud_budget_rows(id, org_id, project_id, scope_cost_code, budget_amount, "
        "updated_at, revision, is_deleted) VALUES('br1','local','OLD','03-32-0000',100.0,'1.0',1,0)"
    )
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")
    assert dao.rename_tab("local", "OLD", "NEW", new_alias="新") is True
    # NEW 有 active 标签/版本; 明细行随搬到 NEW。
    assert db.fetchone(
        "SELECT 1 FROM cloud_project_budget_tabs WHERE project_id='NEW' AND COALESCE(is_deleted,0)=0"
    )
    assert db.fetchone(
        "SELECT 1 FROM cloud_project_budget_versions "
        "WHERE project_id='NEW' AND COALESCE(is_deleted,0)=0"
    )
    assert (
        str(db.fetchone("SELECT project_id FROM cloud_budget_rows WHERE id='br1'")["project_id"])
        == "NEW"
    )
    # OLD 留 tombstone + 入队 delete(标签/版本)。
    assert db.fetchone(
        "SELECT 1 FROM cloud_project_budget_tabs WHERE project_id='OLD' AND is_deleted=1"
    )
    q = db.fetchall("SELECT entity_type, entity_key, action FROM sync_queue WHERE status='pending'")
    assert any(
        x["entity_type"] == "budget_tab" and x["entity_key"] == "OLD" and x["action"] == "delete"
        for x in q
    ), q
    assert any(
        x["entity_type"] == "budget_version"
        and "OLD" in str(x["entity_key"])
        and x["action"] == "delete"
        for x in q
    ), q
    db.close()


def test_master_data_fingerprint_changes_on_master_edit(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    fp0 = _master_data_fingerprint(db)
    dao.replace_vendors("local", [SimpleNamespace(vendor_id="V1", name="Acme")])
    fp1 = _master_data_fingerprint(db)
    assert fp0 != fp1, "改供应商主数据后承诺缓存指纹应变(H5)"
    dao.replace_projects(
        "local",
        [
            SimpleNamespace(
                project_id="S1", name="P", door_number="", is_parent=True, parent_id=None
            )
        ],
    )
    fp2 = _master_data_fingerprint(db)
    assert fp2 != fp1, "改项目主数据后承诺缓存指纹应变(H5)"
    db.close()


class _PushClient:
    """记录 cell_state.upsert 的最小 fake(push 侧)。"""

    def __init__(self):
        self.upserted = None

    def table(self, _t):
        return self

    def upsert(self, payload):
        self.upserted = payload
        return self

    def execute(self):
        class _R:
            data = []

        return _R()


def test_laneA_push_watermark_is_max_updated_at_not_wallclock(monkeypatch, tmp_path):
    # 审计 #3: push 后水位线取本批 max(updated_at), 不取墙钟 now → 介于旧 last 与 now 的并发格不被永久跳过。
    from costflow.services.cloud import CONFIG_KEYS, CloudClient

    db = open_db(str(tmp_path / "t.db"))
    cc = CloudClient(db)
    monkeypatch.setattr(type(cc), "is_logged_in", property(lambda self: True))
    monkeypatch.setattr(cc, "_ensure_client", lambda: _PushClient())
    for rid, ts in ((1, 10.0), (2, 20.0)):  # 本批两格, max=20.0
        db.execute(
            "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified)"
            " VALUES(?,?,?,?,?,1)",
            (rid, "c", str(rid), "user", ts),
        )
    assert cc.push_local_changes() == 2
    wm = float(cc._setting(CONFIG_KEYS["last_push"]) or 0.0)
    assert wm == 20.0, f"水位线应为本批 max(updated_at)=20.0, 实为 {wm}(墙钟 now 会是 ~1.7e9)"
    # 模拟「SELECT 后、保存水位线前」的并发编辑: updated_at=25 > 本批 max → 下次 push 仍取得它(不漏)。
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified)"
        " VALUES(3,'c','3','user',25.0,1)"
    )
    pending = db.fetchall(
        "SELECT record_id FROM cell_state WHERE updated_at > ? AND is_user_modified=1", (wm,)
    )
    assert [int(r["record_id"]) for r in pending] == [3], "并发格(ts=25)必仍 > 水位线 → 下轮可推"
    db.close()


def test_rename_tab_moved_tab_revision_beats_leftover_at_target(tmp_path):
    # 审计 #5: 目标 PK 处占位的旧软删标签 revision 可能很高; 硬 DELETE 无墓碑 + 移动标签 revision=旧+1
    # 可能 <= 它 → 推服务器被 OCC 静默拒, 别机仍显示该 PK 为已删。修后移动标签 revision = max(旧,leftover)+1。
    db = open_db(str(tmp_path / "t.db"))
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(
        "local", "OLD", {"version_id": "v1", "imported_at": "1.0", "budget_amount": 100.0}
    )
    db.execute(
        "INSERT INTO cloud_project_budget_tabs(org_id, project_id, tab_alias, is_deleted, "
        "updated_at, revision) VALUES('local','NEW','旧残留',1,'1.0',99)"  # 目标处高 revision 软删占位
    )
    db.set_outbox_enabled(True)
    assert dao.rename_tab("local", "OLD", "NEW", new_alias="新") is True
    moved = db.fetchone(
        "SELECT revision, is_deleted FROM cloud_project_budget_tabs WHERE project_id='NEW'"
    )
    assert int(moved["is_deleted"]) == 0
    assert int(moved["revision"]) >= 100, (
        f"移动后标签 revision 应 > leftover(99) 才赢 OCC, 实为 {moved['revision']}"
    )
    db.close()
