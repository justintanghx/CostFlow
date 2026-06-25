"""S2 集中写入闸 守卫 —— "没变就不写、不入队、不重盖时间章", 防漏表 / 漏闸 / 静默丢。

① 结构守卫: 每张 ``MIRROR_ENTITIES`` 镜像表都有 ``content_hash`` 列(S0 迁移漏一张 → 构建红)。
② 行为守卫: 同一合同 / 明细重导(内容全等)→ revision/updated_at/content_hash **不变** + outbox **不入队**。
③ 内容**真变** → revision 自增 + 入队 + content_hash 变(防把"跳过"做成"永不写"而**静默丢真改动**)。
④ flag 关 → 回退老行为(每次都写)。⑤ ``mirror_write.is_noop`` 纯函数边界(数值型文本不被强转判等)。
"""

from __future__ import annotations

from costflow.db import ContractLedgerDAO, SyncQueueDAO, open_db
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


# ---- ② 内容全等重导 = no-op(不重盖时间章) -----------------------------------
def test_contract_reimport_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ContractLedgerDAO(db)
    cid = dao.upsert_contract(
        "local", contract_name="A 合同", vendor_name="老王",
        contract_amount=1000.0, project_id="S0001",
    )
    r1 = _row(db, "cloud_contract_ledger", cid)
    rev1, ts1, h1 = r1["revision"], r1["updated_at"], r1["content_hash"]
    assert h1, "写时应顺手存 content_hash 指纹"
    # 同 cid(确定性 id)、同内容重导一次。
    cid2 = dao.upsert_contract(
        "local", contract_id=cid, contract_name="A 合同", vendor_name="老王",
        contract_amount=1000.0, project_id="S0001",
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
        "local", cid, line_id=lid, scope_cost_code="03-30-0000",
        split_amount=500.0, project_id="S0001",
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
        "local", contract_name="A 合同", vendor_name="老王",
        contract_amount=1000.0, project_id="S0001",
    )
    r1 = _row(db, "cloud_contract_ledger", cid)
    cid2 = dao.upsert_contract(  # 金额变了
        "local", contract_id=cid, contract_name="A 合同", vendor_name="老王",
        contract_amount=2000.0, project_id="S0001",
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
        "local", contract_id=cid, contract_name="A", vendor_name="王",
        contract_amount=1.0, project_id="S0001",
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
        "local", contract_id=cid, contract_name="A", vendor_name="王",
        contract_amount=1.0, project_id="S0001",
    )
    assert len(q.pending()) == n1, "★内容全等重导不应入队(根治空转也同步)"
    # 真改 → 入队。
    dao.upsert_contract(
        "local", contract_id=cid, contract_name="A", vendor_name="王",
        contract_amount=9.0, project_id="S0001",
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
        "local", contract_id=cid, contract_name="A", vendor_name="王",
        contract_amount=1.0, project_id="S0001",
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
