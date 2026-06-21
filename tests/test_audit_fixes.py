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
