"""全量数据上云 Part 1 (2026-06-17): 之前漏同步的 11 张用户数据表接入镜像同步。

用 FakeCloud(无网络)固化契约: ① 11 个实体都注册进 MIRROR_ENTITIES; ② 部分 payload 仍推完整本地
权威行(含 blob); ③ 复合主键(预算版本)按全键重读并推; ④ 软删走同一 upsert 通道(tombstone); ⑤ 远端
行能 pull 落地。
"""

from __future__ import annotations

from costflow.db import SyncQueueDAO, open_db
from costflow.services.sync_engine import MIRROR_ENTITIES, SyncEngine

_NEW_ENTITIES = {
    "budget_version": "cloud_project_budget_versions",
    "budget_tab": "cloud_project_budget_tabs",
    "budget_import_batch": "cloud_budget_import_batches",
    "budget_row": "cloud_budget_rows",
    "cost_snapshot": "cloud_cost_snapshots",
    "report_version": "cloud_report_versions",
    "contract_row_override": "cloud_contract_row_overrides",
    "custom_column": "cloud_custom_columns",
    "user_column_pref": "cloud_user_column_preferences",
    "filter_synonym": "cloud_filter_synonyms",
    "user_project_perm": "cloud_user_project_permissions",
}


class _FakeCloud:
    def __init__(self, remote=None):
        self.is_configured = True
        self.is_logged_in = True
        self.pushed: list = []
        self.remote = remote or {}

    def push_rows(self, table, rows):
        self.pushed.append((table, [dict(r) for r in rows]))
        return len(rows)

    def push_local_changes(self, progress=None):
        return 0

    def pull_rows(self, table, since=0.0):
        return [
            dict(r)
            for r in self.remote.get(table, [])
            if float(r.get("updated_at") or 0) >= float(since or 0)
        ]

    def pull_remote_changes(self, progress=None):
        return (0, [])


def test_all_new_user_data_entities_registered():
    for etype, table in _NEW_ENTITIES.items():
        assert etype in MIRROR_ENTITIES, etype
        assert MIRROR_ENTITIES[etype].table == table


def test_cost_snapshot_pushes_full_row(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_cost_snapshots(id, org_id, project_id, label, snapshot_json, "
        "total_budget, total_dynamic, created_at, updated_at, revision, is_deleted) "
        "VALUES('S1','local','P1','拍照1','{\"x\":1}',100.0,80.0,'1.0','1.0',1,0)"
    )
    q = SyncQueueDAO(db)
    # 部分 payload(只带主键)→ 仍推完整本地行(含 snapshot_json blob)。
    q.enqueue(
        entity_type="cost_snapshot",
        entity_key="S1",
        action="upsert",
        payload={"org_id": "local", "id": "S1"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1 and res["failed"] == 0
    table, rows = cloud.pushed[0]
    assert table == "cloud_cost_snapshots"
    assert rows[0]["snapshot_json"] == '{"x":1}' and rows[0]["total_dynamic"] == 80.0
    db.close()


def test_budget_version_composite_key_pushes_full_row(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_project_budget_versions(org_id, project_id, version_id, snapshot_json, "
        "budget_amount, is_current, created_at, updated_at, revision, is_deleted) "
        "VALUES('local','P1','V1','{\"grid\":1}',5000.0,1,'1.0','1.0',1,0)"
    )
    q = SyncQueueDAO(db)
    # 复合主键(project_id, version_id): payload 须带全键, _canonical_row 才重读得到。
    q.enqueue(
        entity_type="budget_version",
        entity_key="P1:V1",
        action="upsert",
        payload={"org_id": "local", "project_id": "P1", "version_id": "V1"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["pushed"] == 1 and res["failed"] == 0
    table, rows = cloud.pushed[0]
    assert table == "cloud_project_budget_versions"
    assert rows[0]["snapshot_json"] == '{"grid":1}' and rows[0]["budget_amount"] == 5000.0
    db.close()


def test_user_project_perm_soft_delete_travels(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO cloud_user_project_permissions(user_id, org_id, project_id, can_view, "
        "is_deleted, deleted_at, created_at, updated_at, revision) "
        "VALUES('u1','local','P1',1,1,'9.0','1.0','9.0',2)"
    )
    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="user_project_perm",
        entity_key="u1:P1",
        action="delete",
        payload={"org_id": "local", "user_id": "u1", "project_id": "P1"},
    )
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).push()
    assert res["deleted"] == 1
    _table, rows = cloud.pushed[0]
    assert rows[0]["is_deleted"] == 1  # tombstone, not a hard delete
    db.close()


def test_report_version_pulls_remote(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    remote = {
        "cloud_report_versions": [
            {
                "id": "R9",
                "org_id": "local",
                "report_type": "post_eval",
                "raw_json": '{"html":"<h1>x</h1>"}',
                "updated_at": "50.0",
                "is_deleted": 0,
                "revision": 1,
            }
        ]
    }
    SyncEngine(_FakeCloud(remote), db).pull()
    row = db.fetchone("SELECT raw_json FROM cloud_report_versions WHERE id='R9'")
    assert row is not None and "html" in row["raw_json"]
    db.close()
