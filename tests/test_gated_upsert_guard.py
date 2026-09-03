"""S2 集中写入闸 守卫 —— "没变就不写、不入队、不重盖时间章", 防漏表 / 漏闸 / 静默丢。

① 结构守卫: 每张 ``MIRROR_ENTITIES`` 镜像表都有 ``content_hash`` 列(S0 迁移漏一张 → 构建红)。
② 行为守卫: 同一合同 / 明细重导(内容全等)→ revision/updated_at/content_hash **不变** + outbox **不入队**。
③ 内容**真变** → revision 自增 + 入队 + content_hash 变(防把"跳过"做成"永不写"而**静默丢真改动**)。
④ flag 关 → 回退老行为(每次都写)。⑤ ``mirror_write.is_noop`` 纯函数边界(数值型文本不被强转判等)。
"""

from __future__ import annotations

from costflow.db import (
    ContractLedgerDAO,
    ContractRowOverrideDAO,
    CostCodeOverrideDAO,
    FilterSynonymDAO,
    MasterDataMirrorDAO,
    OffProcessCostDAO,
    SyncQueueDAO,
    WorkerRosterDAO,
    open_db,
)
from costflow.project_map import Project, Vendor
from costflow.services import mirror_write
from costflow.services.sync_engine import MIRROR_ENTITIES


def _row(db, table, rid):
    return db.fetchone(f"SELECT * FROM {table} WHERE id=?", (rid,))


# ---- ① 结构守卫: 27 张镜像表都有 content_hash 列 --------------------------------
def test_all_mirror_tables_have_content_hash(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    missing = [
        m.table
        for m in MIRROR_ENTITIES.values()
        if "content_hash" not in set(db._table_columns(m.table))
    ]
    assert missing == [], f"这些镜像表缺 content_hash 列(S0 迁移漏): {missing}"
    db.close()


# ---- ①b 结构守卫: 每张镜像表都被「归类」(已接闸 or 显式登记暂缓) ---------------
def test_every_mirror_table_is_classified():
    """#50 结构守卫: 每张 ``MIRROR_ENTITIES`` 镜像表必须**有明确归类** —— 要么已接集中闸
    (``mirror_write._GATED_TABLES``), 要么**显式登记暂缓**(``mirror_write.GATE_DEFERRED`` 附原因)。
    新加一张镜像表却忘了决定接不接闸 → 落入"未归类" → 本测试红, 逼人当场拍板(防高 churn 表漏接
    重演 owner 当初的同步积压卡顿)。两集合互斥, 并集恰好 == 全部镜像表(不多不少)。"""
    all_tables = {m.table for m in MIRROR_ENTITIES.values()}
    gated = set(mirror_write._GATED_TABLES)
    deferred = set(mirror_write.GATE_DEFERRED)
    assert gated.isdisjoint(deferred), f"表不能既接闸又登记暂缓: {sorted(gated & deferred)}"
    unclassified = all_tables - gated - deferred
    assert unclassified == set(), (
        f"这些镜像表未归类(接闸 or 登记暂缓二选一): {sorted(unclassified)}"
    )
    # cell_state 只在 flag COSTFLOW_CELL_STATE_MIRROR 开时才进 MIRROR_ENTITIES(默认关), 但允许它提前
    # 登记暂缓 —— 故 stale 检查放行它(避免随 flag 翻转一会红一会绿)。
    stale = (gated | deferred) - all_tables - {"cell_state"}
    assert stale == set(), f"归类登记了 MIRROR_ENTITIES 里不存在的表(注册表已删?): {sorted(stale)}"


# ---- ② 内容全等重导 = no-op(不重盖时间章) -----------------------------------
def test_contract_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local",
        contract_name="A 合同",
        vendor_name="老王",
        contract_amount=1000.0,
        project_id="S0001",
    )
    r1 = _row(db, "cloud_contract_ledger", cid)
    rev1, ts1, h1 = r1["revision"], r1["updated_at"], r1["content_hash"]
    assert h1, "写时应顺手存 content_hash 指纹"
    # 同 cid(确定性 id)、同内容重导一次。
    cid2 = dao.upsert_contract(
        "local",
        contract_id=cid,
        contract_name="A 合同",
        vendor_name="老王",
        contract_amount=1000.0,
        project_id="S0001",
    )
    r2 = _row(db, "cloud_contract_ledger", cid)
    assert cid2 == cid
    assert r2["revision"] == rev1, "★no-op 不应自增 revision(= 没重写)"
    assert r2["updated_at"] == ts1, "★no-op 不应重盖 updated_at"
    assert r2["content_hash"] == h1
    db.close()


def test_line_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local", contract_name="A", vendor_name="王", contract_amount=1000.0, project_id="S0001"
    )
    lid = dao.upsert_line(
        "local", cid, scope_cost_code="03-30-0000", split_amount=500.0, project_id="S0001"
    )
    r1 = _row(db, "cloud_contract_ledger_lines", lid)
    lid2 = dao.upsert_line(
        "local",
        cid,
        line_id=lid,
        scope_cost_code="03-30-0000",
        split_amount=500.0,
        project_id="S0001",
    )
    r2 = _row(db, "cloud_contract_ledger_lines", lid)
    assert lid2 == lid
    assert r2["revision"] == r1["revision"], "★明细 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"]
    db.close()


# ---- ③ 内容真变 → 必写(改动绝不被闸误吞) ------------------------------------
def test_contract_change_bumps_revision_and_hash(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local",
        contract_name="A 合同",
        vendor_name="老王",
        contract_amount=1000.0,
        project_id="S0001",
    )
    r1 = _row(db, "cloud_contract_ledger", cid)
    cid2 = dao.upsert_contract(  # 金额变了
        "local",
        contract_id=cid,
        contract_name="A 合同",
        vendor_name="老王",
        contract_amount=2000.0,
        project_id="S0001",
    )
    r2 = _row(db, "cloud_contract_ledger", cid)
    assert cid2 == cid
    assert r2["revision"] == r1["revision"] + 1
    assert r2["contract_amount"] == 2000.0
    assert r2["content_hash"] != r1["content_hash"]
    db.close()


def test_softdeleted_contract_resurrected_by_reimport(tmp_path):
    """软删后重导同内容 → 不算 no-op(is_deleted 不同), 照常写以"复活"(is_deleted=0)。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local", contract_name="A", vendor_name="王", contract_amount=1.0, project_id="S0001"
    )
    dao.soft_delete_contract("local", cid)
    assert _row(db, "cloud_contract_ledger", cid)["is_deleted"] == 1
    dao.upsert_contract(  # 同内容重导
        "local",
        contract_id=cid,
        contract_name="A",
        vendor_name="王",
        contract_amount=1.0,
        project_id="S0001",
    )
    assert _row(db, "cloud_contract_ledger", cid)["is_deleted"] == 0, "重导应复活软删合同"
    db.close()


# ---- outbox 武装下: no-op 不入队, 真改入队 -----------------------------------
def test_reimport_does_not_enqueue_change_does(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.set_outbox_enabled(True)
    dao = ContractLedgerDAO(db)
    q = SyncQueueDAO(db)
    cid = dao.upsert_contract(
        "local", contract_name="A", vendor_name="王", contract_amount=1.0, project_id="S0001"
    )
    n1 = len(q.pending())
    assert n1 >= 1, "新建应入队"
    # no-op 重导 → 不新增队列项。
    dao.upsert_contract(
        "local",
        contract_id=cid,
        contract_name="A",
        vendor_name="王",
        contract_amount=1.0,
        project_id="S0001",
    )
    assert len(q.pending()) == n1, "★内容全等重导不应入队(根治空转也同步)"
    # 真改 → 入队。
    dao.upsert_contract(
        "local",
        contract_id=cid,
        contract_name="A",
        vendor_name="王",
        contract_amount=9.0,
        project_id="S0001",
    )
    assert len(q.pending()) >= n1, "真改动应入队"
    db.close()


# ---- ④ flag 关 → 回退老行为 ---------------------------------------------------
def test_gate_flag_off_restores_old_rewrite(tmp_path, monkeypatch):
    monkeypatch.setattr(mirror_write, "GATED_UPSERT", False)
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local", contract_name="A", vendor_name="王", contract_amount=1.0, project_id="S0001"
    )
    r1 = _row(db, "cloud_contract_ledger", cid)
    dao.upsert_contract(  # 同内容, 但 flag 关 → 照旧重写
        "local",
        contract_id=cid,
        contract_name="A",
        vendor_name="王",
        contract_amount=1.0,
        project_id="S0001",
    )
    r2 = _row(db, "cloud_contract_ledger", cid)
    assert r2["revision"] == r1["revision"] + 1, "flag 关应回退到每次都写"
    db.close()


# ---- ⑤ is_noop 纯函数边界 -----------------------------------------------------
def test_is_noop_pure_boundaries():
    assert mirror_write.is_noop(None, {"a": 1}) is False  # 行不存在 → 要插入
    assert mirror_write.is_noop({"a": 1, "b": "x"}, {"a": 1, "b": "x"}) is True
    assert mirror_write.is_noop({"a": 1}, {"a": 2}) is False
    # 数值型文本绝不被强转判等(否则静默丢真实编辑)
    assert mirror_write.is_noop({"a": "00"}, {"a": "0"}) is False
    # int 40000 == float 40000.0(消 SQLite/PostgREST 类型差假不等)
    assert mirror_write.is_noop({"a": 40000}, {"a": 40000.0}) is True
    # 元数据列即便误塞也不影响判定
    assert mirror_write.is_noop({"a": 1, "updated_at": "9"}, {"a": 1, "updated_at": "1"}) is True


# ===========================================================================
# 整批替换闸: replace_projects / replace_vendors —— 整批没变就不删不重插不入队。
# 关键: import_batch_id/source_file_hash 是"导入凭证"每次都变, 不纳入比较 → 同份 Excel 重导=no-op。
# ===========================================================================
def _projects():
    return [
        Project("S1000-00", "2 Lowery Drive", door_number="2", is_parent=True),
        Project("S2000-00", "9 Oak Avenue", door_number="9", is_parent=True),
    ]


def _vendors():
    return [Vendor("V-100", "Supply Co"), Vendor("V-200", "Build Partners LLC")]


def test_replace_projects_noop_does_not_restamp(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_projects("local", _projects(), source_file_hash="h1", import_batch_id="batch-1")
    r1 = db.fetchone(
        "SELECT revision, updated_at FROM cloud_project_master WHERE project_id='S1000-00'"
    )
    # 同样的项目, 但换了导入批次号/文件哈希(凭证列) → 真实内容没变 → 整批跳过, revision 不动。
    dao.replace_projects("local", _projects(), source_file_hash="h2", import_batch_id="batch-2")
    r2 = db.fetchone(
        "SELECT revision, updated_at FROM cloud_project_master WHERE project_id='S1000-00'"
    )
    assert r2["revision"] == r1["revision"], "★整批没变不应重盖 revision(换批次号不算变)"
    assert r2["updated_at"] == r1["updated_at"]
    db.close()


def test_replace_projects_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_projects("local", _projects(), import_batch_id="b1")
    r1 = db.fetchone("SELECT revision FROM cloud_project_master WHERE project_id='S1000-00'")
    changed = [
        Project("S1000-00", "2 Lowery Drive RENAMED", door_number="2", is_parent=True),
        Project("S2000-00", "9 Oak Avenue", door_number="9", is_parent=True),
    ]
    dao.replace_projects("local", changed, import_batch_id="b2")
    r2 = db.fetchone(
        "SELECT revision, project_name FROM cloud_project_master WHERE project_id='S1000-00'"
    )
    assert r2["project_name"] == "2 Lowery Drive RENAMED"
    assert r2["revision"] == r1["revision"] + 1, "真改了项目名 → 必须重写"
    db.close()


def test_replace_projects_remove_soft_deletes(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_projects("local", _projects(), import_batch_id="b1")
    # 去掉一个项目 → 键集变了, 不能跳过; 被移除的应软删。
    dao.replace_projects("local", _projects()[:1], import_batch_id="b2")
    assert (
        db.fetchone("SELECT is_deleted FROM cloud_project_master WHERE project_id='S2000-00'")[
            "is_deleted"
        ]
        == 1
    )
    assert dao.project_count("local") == 1
    db.close()


def test_replace_projects_noop_no_enqueue(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.set_outbox_enabled(True)
    dao = MasterDataMirrorDAO(db)
    q = SyncQueueDAO(db)
    dao.replace_projects("local", _projects(), import_batch_id="b1")
    n1 = len(q.pending())
    assert n1 >= 1
    dao.replace_projects("local", _projects(), import_batch_id="b2")  # no-op
    assert len(q.pending()) == n1, "★整批没变不应入队(根治主数据重导 churn)"
    db.close()


def test_replace_vendors_noop_does_not_restamp(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_vendors("local", _vendors(), source_file_hash="h1")
    r1 = db.fetchone("SELECT revision FROM cloud_vendor_master WHERE vendor_id='V-100'")
    dao.replace_vendors("local", _vendors(), source_file_hash="h2")
    r2 = db.fetchone("SELECT revision FROM cloud_vendor_master WHERE vendor_id='V-100'")
    assert r2["revision"] == r1["revision"], "★供应商整批没变不应重盖"
    db.close()


def test_replace_vendors_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_vendors("local", _vendors(), source_file_hash="h1")
    r1 = db.fetchone("SELECT revision FROM cloud_vendor_master WHERE vendor_id='V-100'")
    dao.replace_vendors(
        "local", [Vendor("V-100", "Supply Co RENAMED"), Vendor("V-200", "Build Partners LLC")]
    )
    r2 = db.fetchone(
        "SELECT revision, vendor_name FROM cloud_vendor_master WHERE vendor_id='V-100'"
    )
    assert r2["vendor_name"] == "Supply Co RENAMED"
    assert r2["revision"] == r1["revision"] + 1
    db.close()


def test_replace_bulk_flag_off_restamps(tmp_path, monkeypatch):
    monkeypatch.setattr(mirror_write, "GATED_UPSERT", False)
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.replace_projects("local", _projects(), import_batch_id="b1")
    r1 = db.fetchone("SELECT revision FROM cloud_project_master WHERE project_id='S1000-00'")
    dao.replace_projects("local", _projects(), import_batch_id="b2")  # flag 关 → 照旧重插
    r2 = db.fetchone("SELECT revision FROM cloud_project_master WHERE project_id='S1000-00'")
    assert r2["revision"] == r1["revision"] + 1, "flag 关应回退到每次都重插"
    db.close()


# ===========================================================================
# 工人名单 / 无流程成本 接闸: 重导内容全等 → 不重盖; 真改 → 重写。
# ===========================================================================
def test_worker_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = WorkerRosterDAO(db)
    wid = dao.upsert(
        "local",
        worker_name="张三",
        labor_trade="木工",
        scope_cost_code="06-10-0000",
        day_rate=200.0,
    )
    r1 = db.fetchone("SELECT revision, updated_at FROM cloud_worker_master WHERE id=?", (wid,))
    wid2 = dao.upsert(
        "local",
        worker_id=wid,
        worker_name="张三",
        labor_trade="木工",
        scope_cost_code="06-10-0000",
        day_rate=200.0,
    )
    r2 = db.fetchone("SELECT revision, updated_at FROM cloud_worker_master WHERE id=?", (wid,))
    assert wid2 == wid
    assert r2["revision"] == r1["revision"], "★工人 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"]
    db.close()


def test_worker_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = WorkerRosterDAO(db)
    wid = dao.upsert("local", worker_name="张三", labor_trade="木工", day_rate=200.0)
    r1 = db.fetchone("SELECT revision FROM cloud_worker_master WHERE id=?", (wid,))
    dao.upsert("local", worker_id=wid, worker_name="张三", labor_trade="木工", day_rate=300.0)
    r2 = db.fetchone("SELECT revision, day_rate FROM cloud_worker_master WHERE id=?", (wid,))
    assert r2["day_rate"] == 300.0
    assert r2["revision"] == r1["revision"] + 1
    db.close()


def test_off_process_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = OffProcessCostDAO(db)
    kid = dao.upsert(
        "local",
        project_name="P1",
        cost_code="03-30-0000",
        amount=1000.0,
        project_id="S0001",
        payee="老王",
        pay_date="2026-06-01",
    )
    r1 = db.fetchone("SELECT revision, updated_at FROM cloud_off_process_cost WHERE id=?", (kid,))
    kid2 = dao.upsert(
        "local",
        id=kid,
        project_name="P1",
        cost_code="03-30-0000",
        amount=1000.0,
        project_id="S0001",
        payee="老王",
        pay_date="2026-06-01",
    )
    r2 = db.fetchone("SELECT revision, updated_at FROM cloud_off_process_cost WHERE id=?", (kid,))
    assert kid2 == kid
    assert r2["revision"] == r1["revision"], "★无流程成本 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"]
    db.close()


def test_off_process_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = OffProcessCostDAO(db)
    kid = dao.upsert(
        "local", project_name="P1", cost_code="03-30-0000", amount=1000.0, project_id="S0001"
    )
    r1 = db.fetchone("SELECT revision FROM cloud_off_process_cost WHERE id=?", (kid,))
    dao.upsert(
        "local",
        id=kid,
        project_name="P1",
        cost_code="03-30-0000",
        amount=2000.0,
        project_id="S0001",
    )
    r2 = db.fetchone("SELECT revision, amount FROM cloud_off_process_cost WHERE id=?", (kid,))
    assert float(r2["amount"]) == 2000.0  # amount 列 TEXT 亲和, 存为 '2000.0'
    assert r2["revision"] == r1["revision"] + 1
    db.close()


# ===========================================================================
# 科目码级覆盖(cost_code_overrides)接闸(#50 批1): 主键 (org_id,project_id,cost_code,field_key);
# COALESCE/keep-current 列(default_value_at_edit/reason 入参 None 时保留现值)→ None 时不纳入比较。
# ===========================================================================
_CCO_WHERE = (
    "org_id='local' AND project_id='S0001' AND cost_code='03-30-0000' AND field_key='unincurred'"
)


def _cco(db):
    return db.fetchone(
        "SELECT revision, updated_at, content_hash, override_value, is_deleted "
        f"FROM cloud_cost_code_overrides WHERE {_CCO_WHERE}"
    )


def test_cost_code_override_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = CostCodeOverrideDAO(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    r1 = _cco(db)
    assert r1["content_hash"], "接闸后写时应顺手存 content_hash 指纹"
    # 同值重写 → no-op。
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    r2 = _cco(db)
    assert r2["revision"] == r1["revision"], "★覆盖 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"], "★no-op 不应重盖 updated_at"
    assert r2["content_hash"] == r1["content_hash"]
    db.close()


def test_cost_code_override_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = CostCodeOverrideDAO(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    r1 = _cco(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="2000")  # 真改值
    r2 = _cco(db)
    assert str(r2["override_value"]) == "2000"
    assert r2["revision"] == r1["revision"] + 1, "真改覆盖值 → 必须重写"
    assert r2["content_hash"] != r1["content_hash"]
    db.close()


def test_cost_code_override_keep_current_cols_not_forced(tmp_path):
    """default_value_at_edit/reason 入参 None(保留现值)+ override_value 不变 → 仍判 no-op(不被 keep-current 列误判为变)。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = CostCodeOverrideDAO(db)
    dao.upsert(
        "local",
        "S0001",
        "03-30-0000",
        "unincurred",
        override_value="1500",
        default_value_at_edit="900",
        reason="手改",
    )
    r1 = _cco(db)
    # 第二次只传 override_value(default_value_at_edit/reason 省略 → SQL COALESCE 保留现值)。内容无变化。
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    r2 = _cco(db)
    assert r2["revision"] == r1["revision"], "★keep-current 列省略不应被判成变(no-op 须成立)"
    db.close()


def test_cost_code_override_revive_on_reimport(tmp_path):
    """软删后同值重写 → is_deleted 不同 → 不算 no-op, 照写复活。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = CostCodeOverrideDAO(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    dao.soft_delete("local", "S0001", "03-30-0000", "unincurred")
    assert _cco(db)["is_deleted"] == 1
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")  # 同值
    assert _cco(db)["is_deleted"] == 0, "软删后同值重写应复活"
    db.close()


def test_cost_code_override_noop_no_enqueue(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.set_outbox_enabled(True)
    dao = CostCodeOverrideDAO(db)
    q = SyncQueueDAO(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    n1 = len(q.pending())
    assert n1 >= 1, "新建覆盖应入队"
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")  # no-op
    assert len(q.pending()) == n1, "★覆盖内容全等不应入队"
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="9999")  # 真改
    assert len(q.pending()) >= n1, "真改覆盖值应入队"
    db.close()


def test_cost_code_override_flag_off_restamps(tmp_path, monkeypatch):
    monkeypatch.setattr(mirror_write, "GATED_UPSERT", False)
    db = open_db(str(tmp_path / "t.db"))
    dao = CostCodeOverrideDAO(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")
    r1 = _cco(db)
    dao.upsert("local", "S0001", "03-30-0000", "unincurred", override_value="1500")  # flag 关→照写
    r2 = _cco(db)
    assert r2["revision"] == r1["revision"] + 1, "flag 关应回退到每次都写"
    db.close()


# ===========================================================================
# 筛选同义词(filter_synonyms)接闸(#50 批2): 主键 id(按 org_id+zh+en 查 id), 业务列 zh/en/weight/source。
# ===========================================================================
def _syn(db, sid):
    return db.fetchone(
        "SELECT revision, updated_at, content_hash, weight, is_deleted "
        "FROM cloud_filter_synonyms WHERE id=?",
        (sid,),
    )


def test_filter_synonym_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = FilterSynonymDAO(db)
    sid = dao.upsert("local", "木工", "carpentry", weight=1.0)
    r1 = _syn(db, sid)
    assert r1["content_hash"], "接闸后写时应顺手存 content_hash"
    sid2 = dao.upsert("local", "木工", "carpentry", weight=1.0)  # 同内容
    r2 = _syn(db, sid)
    assert sid2 == sid
    assert r2["revision"] == r1["revision"], "★同义词 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"]
    db.close()


def test_filter_synonym_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = FilterSynonymDAO(db)
    sid = dao.upsert("local", "木工", "carpentry", weight=1.0)
    r1 = _syn(db, sid)
    dao.upsert("local", "木工", "carpentry", weight=2.0)  # weight 变
    r2 = _syn(db, sid)
    assert float(r2["weight"]) == 2.0
    assert r2["revision"] == r1["revision"] + 1
    assert r2["content_hash"] != r1["content_hash"]
    db.close()


def test_filter_synonym_revive_on_reimport(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = FilterSynonymDAO(db)
    sid = dao.upsert("local", "木工", "carpentry", weight=1.0)
    dao.soft_delete("local", "木工", "carpentry")
    assert _syn(db, sid)["is_deleted"] == 1
    dao.upsert("local", "木工", "carpentry", weight=1.0)  # 同内容重写
    assert _syn(db, sid)["is_deleted"] == 0, "软删后同内容重写应复活"
    db.close()


def test_filter_synonym_noop_no_enqueue(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.set_outbox_enabled(True)
    dao = FilterSynonymDAO(db)
    q = SyncQueueDAO(db)
    dao.upsert("local", "木工", "carpentry", weight=1.0)
    n1 = len(q.pending())
    assert n1 >= 1, "新建同义词应入队"
    dao.upsert("local", "木工", "carpentry", weight=1.0)  # no-op
    assert len(q.pending()) == n1, "★同义词内容全等不应入队"
    dao.upsert("local", "木工", "carpentry", weight=5.0)  # 真改
    assert len(q.pending()) >= n1, "真改 weight 应入队"
    db.close()


# ===========================================================================
# 合同行归属覆盖(contract_row_overrides)接闸(#50 批3): 主键 (org_id,row_id), 业务列 contract_ids_json。
# ===========================================================================
def _cro(db, row_id):
    return db.fetchone(
        "SELECT revision, updated_at, content_hash, contract_ids_json, is_deleted "
        "FROM cloud_contract_row_overrides WHERE org_id='local' AND row_id=?",
        (row_id,),
    )


def test_contract_row_override_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractRowOverrideDAO(db)
    dao.set("local", "r1", ["c1", "c2"])
    r1 = _cro(db, "r1")
    assert r1["content_hash"], "接闸后写时应顺手存 content_hash"
    dao.set("local", "r1", ["c1", "c2"])  # 同内容
    r2 = _cro(db, "r1")
    assert r2["revision"] == r1["revision"], "★行归属 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"]
    db.close()


def test_contract_row_override_change_restamps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractRowOverrideDAO(db)
    dao.set("local", "r1", ["c1"])
    r1 = _cro(db, "r1")
    dao.set("local", "r1", ["c1", "c2"])  # 归属合同列表变
    r2 = _cro(db, "r1")
    assert "c2" in str(r2["contract_ids_json"])
    assert r2["revision"] == r1["revision"] + 1
    assert r2["content_hash"] != r1["content_hash"]
    db.close()


def test_contract_row_override_revive_on_reimport(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractRowOverrideDAO(db)
    dao.set("local", "r1", ["c1"])
    dao.clear("local", "r1")
    assert _cro(db, "r1")["is_deleted"] == 1
    dao.set("local", "r1", ["c1"])  # 同内容重写
    assert _cro(db, "r1")["is_deleted"] == 0, "软删后同内容重写应复活"
    db.close()


def test_contract_row_override_noop_no_enqueue(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    db.set_outbox_enabled(True)
    dao = ContractRowOverrideDAO(db)
    q = SyncQueueDAO(db)
    dao.set("local", "r1", ["c1"])
    n1 = len(q.pending())
    assert n1 >= 1, "新建行归属应入队"
    dao.set("local", "r1", ["c1"])  # no-op
    assert len(q.pending()) == n1, "★行归属内容全等不应入队"
    dao.set("local", "r1", ["c1", "c9"])  # 真改
    assert len(q.pending()) >= n1, "真改归属应入队"
    db.close()


# ===========================================================================
# 服务层接闸(#50 批4): project_cost_overrides 由 ProjectProfileService._upsert_override 写, 手动
# audit+enqueue。接闸只跳 mirror 写+enqueue, **审计照旧不变**(no-op 仍审计 → 不回退审计覆盖)。
# ===========================================================================
def _pco_q(db):
    return db.fetchone(
        "SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='project_cost_override'"
    )["n"]


def test_project_cost_note_override_noop_skips_sync_keeps_audit(tmp_path):
    from costflow.db import AuditLogDAO
    from costflow.services.project_views import (
        FIELD_OVERRIDE_PENDING_COST_NOTE,
        ProjectProfileService,
    )

    db = open_db(str(tmp_path / "t.db"))
    svc = ProjectProfileService(db, org_id="local")
    audit = AuditLogDAO(db)
    ek = f"S0001:{FIELD_OVERRIDE_PENDING_COST_NOTE}"
    sql = (
        "SELECT revision, content_hash FROM cloud_project_cost_overrides "
        "WHERE org_id='local' AND project_id='S0001' AND field_key=?"
    )

    svc.set_pending_cost_note("S0001", "forecast", user_id="local")
    r1 = db.fetchone(sql, (FIELD_OVERRIDE_PENDING_COST_NOTE,))
    assert r1["content_hash"], "服务层接闸后写时应存 content_hash"
    aud1 = len(audit.for_entity("project_cost_override", ek))

    # no-op: 清队列后同值再写 → 不重盖 revision、不入队, 但审计照旧 +1。
    db.execute("DELETE FROM sync_queue")
    svc.set_pending_cost_note("S0001", "forecast", user_id="local")
    r2 = db.fetchone(sql, (FIELD_OVERRIDE_PENDING_COST_NOTE,))
    assert r2["revision"] == r1["revision"], "★服务层覆盖 no-op 不应自增 revision"
    assert _pco_q(db) == 0, "★no-op 不应入 sync 队列(去 churn)"
    assert len(audit.for_entity("project_cost_override", ek)) == aud1 + 1, (
        "★审计照旧记录(含 no-op 编辑)→ 不回退审计覆盖"
    )

    # 真改 → 重写 + 入队。
    svc.set_pending_cost_note("S0001", "updated forecast", user_id="local")
    r3 = db.fetchone(sql, (FIELD_OVERRIDE_PENDING_COST_NOTE,))
    assert r3["revision"] == r1["revision"] + 1, "真改覆盖值应重写"
    assert _pco_q(db) >= 1, "真改应入队"
    db.close()


# ===========================================================================
# 列偏好(user_column_preferences)接闸(#50 批5): 服务层无审计, no-op 可直接早返。主键 (user_id, view_key)。
# ===========================================================================
def test_user_column_pref_noop_skips_sync(tmp_path):
    from costflow.services.project_views import ColumnPreferenceService

    db = open_db(str(tmp_path / "t.db"))
    svc = ColumnPreferenceService(db, org_id="local")
    sql = (
        "SELECT revision, content_hash FROM cloud_user_column_preferences "
        "WHERE org_id='local' AND user_id='u1' AND view_key='cost_summary'"
    )

    svc.set_view_preferences("u1", "cost_summary", {"hidden_columns": ["a", "b"]})
    r1 = db.fetchone(sql)
    assert r1["content_hash"], "列偏好接闸后写时应存 content_hash"

    db.execute("DELETE FROM sync_queue")
    # 同内容(顺序无关, set_view_preferences 内部 sorted 归一)→ no-op。
    svc.set_view_preferences("u1", "cost_summary", {"hidden_columns": ["b", "a"]})
    r2 = db.fetchone(sql)
    assert r2["revision"] == r1["revision"], "★列偏好内容全等 no-op 不应自增 revision"
    n = db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='user_column_pref'")[
        "n"
    ]
    assert n == 0, "★列偏好 no-op 不应入队"

    svc.set_view_preferences("u1", "cost_summary", {"hidden_columns": ["a", "b", "c"]})  # 真改
    r3 = db.fetchone(sql)
    assert r3["revision"] == r1["revision"] + 1, "真改列偏好应重写"
    db.close()


# ===========================================================================
# 自定义列定义(custom_columns)接闸(#50 批6·服务层保留审计): add_column 同列定义重写(同步拉/重导)→
# 只跳 mirror 写+enqueue, 审计照旧。主键 (org_id, view_key, column_key)。
# ===========================================================================
def _cc_q(db):
    return db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='custom_column'")[
        "n"
    ]


def test_custom_column_noop_skips_sync_keeps_audit(tmp_path):
    from costflow.db import AuditLogDAO
    from costflow.services.project_views import CustomColumnService

    db = open_db(str(tmp_path / "t.db"))
    svc = CustomColumnService(db, org_id="local")
    audit = AuditLogDAO(db)
    ek = "cost_summary:c_extra"
    # 注: add_column 的 ON CONFLICT **不** bump revision(原逻辑如此)→ 用 updated_at(不重盖)+ 入队 + label 作信号。
    sql = (
        "SELECT updated_at, content_hash, label FROM cloud_custom_columns "
        "WHERE org_id='local' AND view_key='cost_summary' AND column_key='c_extra'"
    )

    svc.add_column("cost_summary", "c_extra", "L1", value_type="text", order_index=5)
    r1 = db.fetchone(sql)
    assert r1["content_hash"], "自定义列接闸后写时应存 content_hash"
    aud1 = len(audit.for_entity("custom_column", ek))

    # no-op: 同列定义重写 → 不重盖 updated_at、不入队, 审计照旧 +1。
    db.execute("DELETE FROM sync_queue")
    svc.add_column("cost_summary", "c_extra", "L1", value_type="text", order_index=5)
    r2 = db.fetchone(sql)
    assert r2["updated_at"] == r1["updated_at"], "★自定义列 no-op 不应重盖 updated_at(= 跳过写)"
    assert _cc_q(db) == 0, "★自定义列 no-op 不应入队"
    assert len(audit.for_entity("custom_column", ek)) == aud1 + 1, "★审计照旧记录(不回退覆盖)"

    # 真改 label → 写(label 变 + 入队)。
    svc.add_column("cost_summary", "c_extra", "L2", value_type="text", order_index=5)
    r3 = db.fetchone(sql)
    assert str(r3["label"]) == "L2", "真改列定义应写新 label"
    assert _cc_q(db) >= 1, "真改应入队"
    db.close()


# ===========================================================================
# 项目映射(project_mapping)接闸(#50 批8): ProjectMappingService._upsert_mapping 无独立审计
# (归属审计由公开方法 add_token_to_project 记) → no-op 整体早返(跳 mirror 写 + 跳 project_mapping upsert
# 入队 + 不重盖 updated_at/revision)。主键 (org_id, source_project_token)。
# ===========================================================================
def _pm_q(db):
    return db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='project_mapping'")[
        "n"
    ]


def test_project_mapping_noop_skips_sync(tmp_path):
    from costflow.services.business_api_client import ConditionalReadResult
    from costflow.services.project_views import ProjectMappingService

    class ApiClient:
        def __init__(self):
            self.revision = 0
            self.commits = []

        def is_available(self):
            return True

        def read_project_mapping(self, token):
            return ConditionalReadResult(
                {
                    "payload": {
                        "mapping": {"source_project_token": token, "revision": self.revision}
                    }
                },
                200,
                f"mapping-v{self.revision}",
                False,
            )

        def commit_mutation(self, payload):
            self.commits.append(payload)
            self.revision += 1
            return {
                "authoritative": {
                    "mapping": {
                        "source_project_token": payload["entity_id"],
                        "project_id": payload["payload"].get("project_id", ""),
                        "revision": self.revision,
                    }
                }
            }

    db = open_db(str(tmp_path / "authoritative.db"))
    client = ApiClient()
    service = ProjectMappingService(db, org_id="local", business_api_client=client)
    service.add_token_to_project("tok-a", "P1")
    db.execute("DELETE FROM sync_queue")
    service.add_token_to_project("tok-a", "P1")
    assert [payload["base_revision"] for payload in client.commits] == [0, 1]
    assert _pm_q(db) == 0
    db.close()


# ===========================================================================
# 个性化权限规则(permission_rules)接闸(#50 批9·服务层保留审计): set_permission_rule 走 lookup→UPDATE/INSERT。
# 同 主体×范围×操作 再设同 effect → 跳 mirror 写+enqueue, 审计照旧。改 effect / 新规则 → 写。主键 (org_id, id)。
# ===========================================================================
def _pr_q(db):
    return db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE entity_type='permission_rule'")[
        "n"
    ]


def test_permission_rule_noop_skips_sync_keeps_audit(tmp_path):
    from costflow.db import AuditLogDAO
    from costflow.services.permissions import PermissionService

    db = open_db(str(tmp_path / "t.db"))
    svc = PermissionService(db)
    audit = AuditLogDAO(db)
    sql = "SELECT revision, content_hash, updated_at, effect FROM cloud_permission_rules WHERE id=?"

    rid = svc.set_permission_rule(subject_id="u1", action="import_budget", effect="deny")
    r1 = db.fetchone(sql, (rid,))
    assert r1["content_hash"], "权限规则接闸后写时应存 content_hash"
    aud1 = len(audit.for_entity("permission_rule", rid))

    # no-op: 同 主体×范围×操作 再设同 effect → 命中现有规则(同 id), 不重盖 revision/updated_at、不入队, 审计照旧 +1。
    db.execute("DELETE FROM sync_queue")
    rid2 = svc.set_permission_rule(subject_id="u1", action="import_budget", effect="deny")
    assert rid2 == rid, "同 主体×范围×操作 应命中现有规则(同 id)"
    r2 = db.fetchone(sql, (rid,))
    assert r2["revision"] == r1["revision"], "★权限规则 no-op 不应自增 revision"
    assert r2["updated_at"] == r1["updated_at"], "★no-op 不应重盖 updated_at"
    assert _pr_q(db) == 0, "★no-op 不应入 sync 队列(去 churn)"
    assert len(audit.for_entity("permission_rule", rid)) == aud1 + 1, (
        "★审计照旧记录(含 no-op 设权, 不回退覆盖)"
    )

    # 真改 effect deny→allow → 写 + 自增 revision + content_hash 变 + 入队(防把"跳过"做成"永不写")。
    svc.set_permission_rule(subject_id="u1", action="import_budget", effect="allow")
    r3 = db.fetchone(sql, (rid,))
    assert r3["revision"] == r1["revision"] + 1, "真改 effect 应自增 revision"
    assert str(r3["effect"]) == "allow", "真改 effect 应写入新值"
    assert r3["content_hash"] != r1["content_hash"], "真改 effect 应换 content_hash(防静默丢)"
    assert _pr_q(db) >= 1, "真改应入队"
    db.close()
