"""第二轮深度审计(2026-06-21, 不变量 harness 第二遍)挖到并修的真洞守卫:
- A1: 成本汇总缓存指纹纳入 cloud_project_cost_overrides(待发生成本)/cloud_project_profile(项目类型/面积);
- A6: split_rows 远端较新但本地手改行内容不同 → 落 conflict_log 保存本地草稿, 当前显示采用云端较新行;
- A8: cell_state 跨钟本地判赢但值不同且在容差内 → 落冲突, 不静默丢远端更晚编辑。
(A2 staleness idx6 见 test_stage_b; A3 align 见 test_contract_index; A7 分页见 audit/source sync。)
"""

from costflow.db import open_db
from costflow.services.cache_coordinator import _presenter_namespace_revision


def test_a1_cost_summary_fingerprint_tracks_overrides_and_profile(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    fp0 = _presenter_namespace_revision(db, "cost_summary")
    # 改「待发生成本」→ cloud_project_cost_overrides(此前表名拼错恒 :0:0 → 指纹不变 → 看旧值)。
    db.execute(
        "INSERT INTO cloud_project_cost_overrides(org_id, project_id, field_key, override_value, "
        "updated_at, revision, is_deleted) VALUES('local','S1','summary_pending_cost','5','1.0',1,0)"
    )
    fp1 = _presenter_namespace_revision(db, "cost_summary")
    assert fp1 != fp0, "改待发生成本后成本汇总指纹应变(A1)"
    # 改项目类型/面积类型 → cloud_project_profile(此前完全没列入指纹)。
    db.execute(
        "INSERT INTO cloud_project_profile(org_id, project_id, area_type, updated_at, revision, "
        "is_deleted) VALUES('local','S1','大', '2.0', 1, 0)"
    )
    fp2 = _presenter_namespace_revision(db, "cost_summary")
    assert fp2 != fp1, "改项目档案(项目类型/面积)后成本汇总指纹应变(A1)"
    db.close()


def test_cost_summary_fingerprint_tracks_cost_code_pending_locks(tmp_path):
    db = open_db(str(tmp_path / "cost-code-lock-fingerprint.db"))
    fp0 = _presenter_namespace_revision(db, "cost_summary")
    db.execute(
        "INSERT INTO cloud_cost_code_overrides("
        "org_id, project_id, cost_code, field_key, override_value, "
        "created_at, updated_at, revision, is_deleted, raw_json) "
        "VALUES('local','P1','01-10-0010','unincurred','900','1','1',1,0,'{}')"
    )
    fp1 = _presenter_namespace_revision(db, "cost_summary")
    assert fp1 != fp0
    db.close()


def _split_mirror():
    from costflow.services.sync_engine import MIRROR_ENTITIES

    for m in MIRROR_ENTITIES.values():
        if getattr(m, "table", None) == "split_rows":
            return m
    raise AssertionError("split_rows mirror 未注册")


class _FakeCloud:
    is_logged_in = True
    is_configured = True


def test_a6_split_manual_row_cloud_newer_wins_with_conflict_draft(tmp_path):
    from costflow.services.sync_engine import SyncEngine

    db = open_db(str(tmp_path / "t.db"))
    # 本地手改拆分行(is_user_modified=1), 旧墙钟时间。
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, level, sort_order, project_name, split_amount, "
        "recognized_cost_code, is_user_modified, updated_at, org_id, revision, is_deleted) "
        "VALUES('42-L3-0', 42, 3, 0, '本地项目', 100.0, '06-11-0010', 1, 10.0, 'local', 1, 0)"
    )
    eng = SyncEngine(_FakeCloud(), db)
    mirror = _split_mirror()
    result = {"applied": 0, "skipped_stale": 0, "conflicts": 0}
    # 远端较新(rts=20>10)且内容不同(金额/码不同)→ 当前显示采用云端, 本地手改进 conflict_log。
    remote = {
        "org_id": "local",
        "row_id": "42-L3-0",
        "record_id": 42,
        "level": 3,
        "sort_order": 0,
        "project_name": "别机项目",
        "split_amount": 999.0,
        "recognized_cost_code": "06-11-0030",
        "is_user_modified": 1,
        "updated_at": 20.0,
        "is_deleted": 0,
    }
    eng._apply_remote(mirror, "split_row", remote, 20.0, set(), result)
    row = db.fetchone(
        "SELECT split_amount, recognized_cost_code FROM split_rows WHERE row_id='42-L3-0'"
    )
    assert float(row["split_amount"]) == 999.0, "远端较新拆分行应成为当前显示(A6)"
    assert str(row["recognized_cost_code"]) == "06-11-0030"
    assert int(result["conflicts"]) == 1, "应记一条冲突交人工(A6)"
    assert int(result["applied"]) == 1
    db.close()


def test_a6_split_manual_row_same_content_no_spurious_conflict(tmp_path):
    from costflow.services.sync_engine import SyncEngine

    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, level, sort_order, project_name, split_amount, "
        "recognized_cost_code, is_user_modified, updated_at, org_id, revision, is_deleted) "
        "VALUES('42-L3-0', 42, 3, 0, 'P', 100.0, '06-11-0010', 1, 10.0, 'local', 1, 0)"
    )
    eng = SyncEngine(_FakeCloud(), db)
    result = {"applied": 0, "skipped_stale": 0, "conflicts": 0}
    remote = {  # 内容与本地相同(只是远端较新)→ 不应记冲突, 正常 adopt。
        "org_id": "local",
        "row_id": "42-L3-0",
        "record_id": 42,
        "level": 3,
        "sort_order": 0,
        "project_name": "P",
        "split_amount": 100.0,
        "recognized_cost_code": "06-11-0010",
        "is_user_modified": 1,
        "updated_at": 20.0,
        "is_deleted": 0,
    }
    eng._apply_remote(_split_mirror(), "split_row", remote, 20.0, set(), result)
    assert int(result["conflicts"]) == 0, "内容相同不应记冲突(A6 防误报)"
    db.close()


def test_a8_cell_state_skew_logs_conflict_not_silent(tmp_path, monkeypatch):
    from costflow.services.cloud import CloudClient

    class _Q:
        def __init__(self, rows):
            self.rows = rows

        def select(self, *a, **k):
            return self

        def gte(self, *a):
            return self

        def order(self, *a):
            return self

        def range(self, *a):
            return self

        def execute(self):
            return type("R", (), {"data": self.rows})()

    class _Client:
        def __init__(self, rows):
            self.rows = rows

        def table(self, _t):
            return _Q(self.rows)

    db = open_db(str(tmp_path / "t.db"))
    # 本地手改格, 本机墙钟 ts=100(可能偏快)。
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified) "
        "VALUES(1, 'c', '本地值', 'user', 100.0, 1)"
    )
    cc = CloudClient(db)
    monkeypatch.setattr(type(cc), "is_logged_in", property(lambda self: True))
    # 远端值不同, 服务器 ts=99(<100 但在容差内)→ 跨钟无法确信本地真更晚 → 应记冲突, 不静默丢。
    remote_rows = [{"record_id": 1, "column": "c", "value": "别机值", "updated_at": 99.0}]
    monkeypatch.setattr(cc, "_ensure_client", lambda: _Client(remote_rows))
    applied, conflicts = cc.pull_remote_changes()
    assert len(conflicts) == 1, "跨钟容差内值不同应记冲突(A8), 不静默保留"
    row = db.fetchone("SELECT value FROM cell_state WHERE record_id=1 AND column='c'")
    assert str(row["value"]) == "本地值", "本地仍保留(交人工), 不被远端覆盖"
    db.close()


# ─────────────────────────────────────────────────────────────────────────────
# A4 修正(自查复核推翻原 A4「假修复」): off-process DAO 必须返回 dict, 否则消费方 .get() 抛错被吞
# → 无流程成本整功能静默失效。用**真实 DAO 行**测(此前所有 off-process 测试只喂 dict 字面量, 漏掉本类)。
# ─────────────────────────────────────────────────────────────────────────────
def test_a4_off_process_dao_returns_dicts_real_path(tmp_path):
    from costflow.db import OffProcessCostDAO
    from costflow.services.off_process_cost import build_off_process_synthetics

    db = open_db(str(tmp_path / "t.db"))
    dao = OffProcessCostDAO(db)
    dao.upsert(
        "local",
        project_id="S1",
        project_name="测试项目",
        cost_code="06-11-0010",
        amount="500",
        payee="供应商A",
        include_in_dynamic="是",
    )
    rows = dao.list("local")
    # 关键: sqlite3.Row 没有 .get(); 消费方全用 r.get(...) → 必须是 dict, 否则整功能静默失效。
    assert rows and hasattr(rows[0], "get"), (
        "OffProcessCostDAO.list 必须返回 dict(否则 .get() 抛错被吞)"
    )
    _recs, splits = build_off_process_synthetics(rows)  # 真实 DAO 行喂合成器
    assert len(splits) == 1 and abs(float(splits[0].split_amount) - 500.0) < 1e-9


def test_a4_off_process_counted_in_commitment_footer(tmp_path):
    from costflow.db import OffProcessCostDAO
    from costflow.services.project_views import _commitment_incurred_by_project

    db = open_db(str(tmp_path / "t.db"))
    dao = OffProcessCostDAO(db)
    dao.upsert(
        "local",
        project_id="S1",
        project_name="P",
        cost_code="06-11-0010",
        amount="500",
        payee="V",
        include_in_dynamic="是",
    )
    out = _commitment_incurred_by_project(db, "local", {})  # 无流程叶子, 仅 off-process
    assert abs(out.get("S1", 0.0) - 500.0) < 1e-9, (
        "合计口径应含 include_in_dynamic=是 的 off-process(A4)"
    )
    # 计入动态=否 → 不计。
    dao.upsert(
        "local",
        project_id="S2",
        project_name="Q",
        cost_code="06-11-0010",
        amount="300",
        payee="V",
        include_in_dynamic="否",
    )
    out2 = _commitment_incurred_by_project(db, "local", {})
    assert abs(out2.get("S2", 0.0)) < 1e-9, "include_in_dynamic=否 不计入合计"
    db.close()
