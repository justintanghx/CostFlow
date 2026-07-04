"""owner 2026-06-21 同步验收·收口尾巴(对抗复审后定稿):
- 真删除(hard_delete_tab)/ 重导入(replace_projects/vendors)**移除行**必须留软删 tombstone
  (触发器入队 delete → 别机也删, 杜绝"删了没同步"残留孤儿);
- 重导入用「旧版+1」revision(含旧 tombstone, OCC 单调, 防刚激活的服务器 OCC 把重导/再加回当陈旧写拒);
- 重复/空主键跳过(防 PK 冲突崩); hard_delete 连 cloud_budget_rows 一并删+tombstone。
- 多项目合同: load_ledger_contracts 按明细行项目拆成多份(match_contracts 配套按 (合同,项目) 索引,
  见 test_contract_matching.MultiProjectContractTest)。单项目仍一份, 行为不变。
"""

from types import SimpleNamespace

from costflow.db import (
    ContractLedgerDAO,
    MasterDataMirrorDAO,
    ProjectBudgetVersionDAO,
    open_db,
)
from costflow.services.contract_index import load_ledger_contracts


def _proj(pid):
    return SimpleNamespace(
        project_id=pid, name="项目" + pid, door_number="", is_parent=True, parent_id=None
    )


def _vend(vid):
    return SimpleNamespace(vendor_id=vid, name="供应商" + vid)


def _pending(db):
    return db.fetchall(
        "SELECT entity_type, entity_key, action FROM sync_queue WHERE status='pending'"
    )


def test_replace_projects_tombstones_removed_and_keeps_revision_monotonic(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_projects("local", [_proj("S1"), _proj("S2")])  # 先有 S1 S2(revision 1)
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")
    dao.replace_projects("local", [_proj("S1")])  # 重导只剩 S1 → S2 被移除
    # S2 留 tombstone(is_deleted=1, revision 旧+1) + 入队 delete。
    r = db.fetchone("SELECT is_deleted, revision FROM cloud_project_master WHERE project_id='S2'")
    assert r is not None and int(r["is_deleted"]) == 1, "移除的 S2 应留 tombstone"
    assert int(r["revision"]) >= 2, "tombstone revision 应单调(旧版+1)"
    q = _pending(db)
    assert any(
        x["entity_type"] == "project_master" and x["entity_key"] == "S2" and x["action"] == "delete"
        for x in q
    ), q
    # S1 仍 active 且 revision 单调(旧 1 → 重导 2, 防 OCC 拒)。
    s1 = db.fetchone(
        "SELECT revision FROM cloud_project_master "
        "WHERE project_id='S1' AND COALESCE(is_deleted,0)=0"
    )
    assert s1 is not None and int(s1["revision"]) >= 2

    # 把 S2 再加回 → revision 应承 tombstone 版本继续 +1(不倒退被 OCC 拒)。
    s2_tomb_rev = int(r["revision"])
    dao.replace_projects("local", [_proj("S1"), _proj("S2")])
    s2 = db.fetchone(
        "SELECT revision FROM cloud_project_master "
        "WHERE project_id='S2' AND COALESCE(is_deleted,0)=0"
    )
    assert s2 is not None and int(s2["revision"]) > s2_tomb_rev, "删过又加回, revision 不可倒退"
    db.close()


def test_replace_projects_duplicate_id_does_not_crash(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    # 同一 project_id 出现两次 → 不崩(跳过重复), 留一行。
    dao.replace_projects("local", [_proj("D1"), _proj("D1")])
    rows = db.fetchall(
        "SELECT project_id FROM cloud_project_master "
        "WHERE org_id='local' AND COALESCE(is_deleted,0)=0"
    )
    assert [r["project_id"] for r in rows] == ["D1"]
    db.close()


def test_replace_projects_same_name_new_number_keeps_uid_without_delete_tombstone(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "project-uid", "项目A", project_number="S0500", source="import")
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")

    dao.replace_projects(
        "local",
        [
            SimpleNamespace(
                project_id="S0999",
                project_number="S0999",
                name="项目A",
                door_number="",
                is_parent=True,
                parent_id=None,
            )
        ],
    )

    rows = db.fetchall(
        "SELECT project_id, project_number, COALESCE(is_deleted,0) AS is_deleted "
        "FROM cloud_project_master WHERE org_id='local' ORDER BY project_id"
    )
    assert [(r["project_id"], r["project_number"], r["is_deleted"]) for r in rows] == [
        ("project-uid", "S0999", 0)
    ]
    q = _pending(db)
    assert not any(
        x["entity_type"] == "project_master"
        and x["entity_key"] == "project-uid"
        and x["action"] == "delete"
        for x in q
    ), q
    db.close()


def test_replace_vendors_tombstones_removed_row(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_vendors("local", [_vend("V1"), _vend("V2")])
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")
    dao.replace_vendors("local", [_vend("V1")])  # 重导只剩 V1 → V2 移除
    r = db.fetchone("SELECT is_deleted FROM cloud_vendor_master WHERE vendor_id='V2'")
    assert r is not None and int(r["is_deleted"]) == 1
    q = _pending(db)
    assert any(
        x["entity_type"] == "vendor_master" and x["entity_key"] == "V2" and x["action"] == "delete"
        for x in q
    ), q
    db.close()


def test_hard_delete_tab_physical_delete_but_leaves_sync_tombstone(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ProjectBudgetVersionDAO(db)
    dao.add_version(
        "local", "S9", {"version_id": "v1", "imported_at": "1.0", "budget_amount": 100.0}
    )
    # 预算明细行(cloud_budget_rows, 按 project_id 存)。
    db.execute(
        "INSERT INTO cloud_budget_rows(id, org_id, project_id, scope_cost_code, budget_amount, "
        "updated_at, revision, is_deleted) VALUES('br1','local','S9','03-32-0000',100.0,'1.0',1,0)"
    )
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")
    dao.hard_delete_tab("local", "S9")
    # 本地物理删: 无 active 标签 / 版本 / 明细行。
    for tbl in (
        "cloud_project_budget_tabs",
        "cloud_project_budget_versions",
        "cloud_budget_rows",
    ):
        n = db.fetchone(
            f"SELECT COUNT(*) n FROM {tbl} WHERE project_id='S9' AND COALESCE(is_deleted,0)=0"
        )
        assert int(n["n"]) == 0, f"{tbl} 物理删后应无 active 行"
    # 但三张表各留 tombstone + 入队 delete → 别机据此删之。
    q = _pending(db)
    for et, key_has in (("budget_tab", "S9"), ("budget_version", "S9"), ("budget_row", "br1")):
        assert any(
            x["entity_type"] == et and key_has in str(x["entity_key"]) and x["action"] == "delete"
            for x in q
        ), f"{et} 应留 tombstone delete, 实际队列: {[dict(x) for x in q]}"
    # 恢复列表排除最小 tombstone(无 alias), 不会被误恢复成空预算。
    assert all(str(r["project_id"]) != "S9" for r in dao.deleted_tabs("local")), (
        "hard tombstone 不应进恢复列表"
    )
    db.close()


def test_load_ledger_contracts_splits_multiproject_per_line(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local",
        contract_name="Foundation",
        vendor_name="Acme",
        contract_amount=300.0,
        project_id="PA",
    )
    dao.upsert_line("local", cid, scope_cost_code="03-32-0000", split_amount=100.0, project_id="PA")
    dao.upsert_line("local", cid, scope_cost_code="06-11-0000", split_amount=200.0, project_id="PB")
    out = load_ledger_contracts(db, "local", project_canon=lambda t: str(t or ""))
    by_proj = {c.project: c for c in out}
    assert set(by_proj) == {"PA", "PB"}, f"应按明细行项目拆成两份, 实得 {list(by_proj)}"
    assert by_proj["PA"].lines == [("03-32-0000", 100.0)]
    assert by_proj["PB"].lines == [("06-11-0000", 200.0)]
    db.close()


def test_load_ledger_contracts_single_project_unchanged(tmp_path):
    # 单项目合同(全部明细同项目)→ 仍只一份(守住现库全单项目不动数字)。
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local", contract_name="Roofing", vendor_name="Bee", contract_amount=50.0, project_id="PX"
    )
    dao.upsert_line("local", cid, scope_cost_code="07-40-0000", split_amount=50.0, project_id="PX")
    out = load_ledger_contracts(db, "local", project_canon=lambda t: str(t or ""))
    assert len(out) == 1 and out[0].project == "PX"
    assert out[0].lines == [("07-40-0000", 50.0)]
    db.close()
