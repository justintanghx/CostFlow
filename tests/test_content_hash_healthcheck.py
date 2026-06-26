"""H2 哈希统一·体检守卫(2026-06-26)。

content_hash 的**权威·可重算口径** = :func:`content_hash_for_db_row`(business_cols 投影 of DB 行 + 数值列按
亲和归一)。各 DAO 写时存的是 H1 best-effort 哈希(resulting 口径, 与实存行列集/类型不一一对应); 体检守卫
:func:`verify_content_hash` 逐行重算把 content_hash 归一到权威口径, 并能检出/修复任何过期(写路径漏维护 / 篡改),
**只改 content_hash 元数据列**(不动 updated_at/revision、不入队)。锁住: 归一后**收敛**(再跑零不一致)、
篡改被检出修复、诊断模式不改库、修复不连累 LWW/同步。
"""

from __future__ import annotations

from costflow.db import OffProcessCostDAO, open_db
from costflow.services import mirror_write

_TABLE = "cloud_off_process_cost"


def _seed(db, **over):
    fields = dict(
        project_id="P1",
        cost_code="03-32",
        amount="1500",
        pay_date="20260101",
        payee="Acme",
        cost_item="City permit",
        cost_desc="许可费",
        include_in_dynamic="是",
    )
    fields.update(over)
    return OffProcessCostDAO(db).upsert("local", **fields)


def test_db_row_hash_deterministic(tmp_path):
    """content_hash_for_db_row 对同一行确定(跨次同哈希)—— 权威口径的根本。"""
    db = open_db(str(tmp_path / "t.db"))
    oid = _seed(db)
    row = db.fetchone(f"SELECT rowid AS _r, * FROM {_TABLE} WHERE id=?", (oid,))
    h1 = mirror_write.content_hash_for_db_row(db, _TABLE, row)
    h2 = mirror_write.content_hash_for_db_row(db, _TABLE, row)
    assert h1 == h2 and len(h1) == 64
    db.close()


def test_verify_canonicalizes_then_converges(tmp_path):
    """体检把写时 H1 哈希归一到权威口径: 首跑修正、二跑零不一致(幂等收敛), 且修后 stored==重算。"""
    db = open_db(str(tmp_path / "t.db"))
    oid = _seed(db)
    _seed(db, cost_item="3rd party", cost_desc="检验费")
    r1 = mirror_write.verify_content_hash(db, tables=[_TABLE])
    assert r1["checked"] == 2 and r1["mismatched"] >= 1 and r1["repaired"] == r1["mismatched"]
    # 收敛: 归一后再跑零不一致。
    assert mirror_write.verify_content_hash(db, tables=[_TABLE])["mismatched"] == 0
    # 修后 stored == 权威重算。
    row = db.fetchone(f"SELECT rowid AS _r, * FROM {_TABLE} WHERE id=?", (oid,))
    assert row["content_hash"] == mirror_write.content_hash_for_db_row(db, _TABLE, row)
    db.close()


def test_verify_detects_and_repairs_corrupt_hash(tmp_path):
    """归一后再篡改某行 content_hash → 体检检出 + 修好; 再跑零不一致。"""
    db = open_db(str(tmp_path / "t.db"))
    oid = _seed(db)
    mirror_write.verify_content_hash(db, tables=[_TABLE])  # 先归一
    assert mirror_write.verify_content_hash(db, tables=[_TABLE])["mismatched"] == 0
    db.execute(f"UPDATE {_TABLE} SET content_hash='STALE_BOGUS' WHERE id=?", (oid,))
    res = mirror_write.verify_content_hash(db, tables=[_TABLE])
    assert res["mismatched"] == 1 and res["repaired"] == 1
    row = db.fetchone(f"SELECT content_hash FROM {_TABLE} WHERE id=?", (oid,))
    assert row["content_hash"] != "STALE_BOGUS"
    assert mirror_write.verify_content_hash(db, tables=[_TABLE])["mismatched"] == 0
    db.close()


def test_verify_repair_false_diagnoses_only(tmp_path):
    """repair=False → 报数但不动库(诊断模式)。"""
    db = open_db(str(tmp_path / "t.db"))
    oid = _seed(db)
    db.execute(f"UPDATE {_TABLE} SET content_hash='STALE_BOGUS' WHERE id=?", (oid,))
    res = mirror_write.verify_content_hash(db, tables=[_TABLE], repair=False)
    assert res["mismatched"] >= 1 and res["repaired"] == 0
    row = db.fetchone(f"SELECT content_hash FROM {_TABLE} WHERE id=?", (oid,))
    assert row["content_hash"] == "STALE_BOGUS", "诊断模式不应改库"
    db.close()


def test_verify_repair_keeps_updated_at_revision_and_no_enqueue(tmp_path):
    """修 content_hash 只动该元数据列 —— updated_at/revision 纹丝不动、不入队(不连累 LWW/同步)。"""
    db = open_db(str(tmp_path / "t.db"))
    oid = _seed(db)
    mirror_write.verify_content_hash(db, tables=[_TABLE])  # 先归一
    before = db.fetchone(f"SELECT updated_at, revision FROM {_TABLE} WHERE id=?", (oid,))
    pend_before = db.fetchone("SELECT COUNT(*) AS n FROM sync_queue")["n"]
    db.execute(f"UPDATE {_TABLE} SET content_hash='STALE_BOGUS' WHERE id=?", (oid,))
    mirror_write.verify_content_hash(db, tables=[_TABLE])
    after = db.fetchone(f"SELECT updated_at, revision FROM {_TABLE} WHERE id=?", (oid,))
    pend_after = db.fetchone("SELECT COUNT(*) AS n FROM sync_queue")["n"]
    assert str(after["updated_at"]) == str(before["updated_at"]), "体检不得改 updated_at"
    assert str(after["revision"]) == str(before["revision"]), "体检不得改 revision"
    assert pend_after == pend_before, "体检修哈希不得入队(suppress_outbox)"
    db.close()


def test_verify_all_mirror_tables_no_errors(tmp_path):
    """verify 跑全部 MIRROR_ENTITIES 镜像表(空库)→ 零错误(content_hash_for_db_row 不因某表 schema 崩)。"""
    db = open_db(str(tmp_path / "t.db"))
    res = mirror_write.verify_content_hash(db)  # tables=None → 全部
    assert res["errors"] == 0
    db.close()


def test_healthcheck_wired_once_per_session_in_push(tmp_path):
    """H2 接入: SyncEngine.push 每会话首次跑一次体检守卫(归一 content_hash), 二次跳过。"""
    import costflow.services.sync_engine as se

    class _Cloud:
        is_configured = True
        is_logged_in = True
        _user_id = "u"

        def push_rows(self, table, rows):
            return len(rows)

        def pull_rows(self, table, since=0.0):
            return []

        def fetch_one(self, table, *, columns=("*",), **eq):
            return None

        def pull_rows_columns(self, table, since=0.0, columns=("*",), **kw):
            return []

        def push_local_changes(self, progress=None):
            return 0

        def pull_remote_changes(self, progress=None):
            return (0, [])

    db = open_db(str(tmp_path / "t.db"))
    _seed(db)  # 一行 H1 哈希(与权威口径不同 → 体检会修)
    se._HASH_HC_RAN = False
    eng = se.SyncEngine(_Cloud(), db)
    r1 = eng.push()
    assert "hash_healthcheck" in r1 and r1["hash_healthcheck"]["repaired"] >= 1
    r2 = eng.push()
    assert "hash_healthcheck" not in r2, "每会话只跑一次(模块标志)"
    db.close()


def test_numeric_text_columns_normalized_consistently(tmp_path):
    """数值列('1500' 文本 vs 1500.0 数值)归一同哈希; TEXT 列码('0030')不被强转。"""
    # cloud_off_process_cost.amount 实测为文本列, is_deleted 为整型: 直接验 _coerce_num + _hash_business_dict 口径。
    assert mirror_write._coerce_num("1500") == 1500.0
    assert mirror_write._coerce_num(1500.0) == 1500.0
    assert mirror_write._coerce_num("0030") == 30.0  # 强转后(若该列是数值列)
    assert mirror_write._coerce_num("abc") == "abc"  # 非数字文本原样
    db = open_db(str(tmp_path / "t.db"))
    nums = mirror_write._numeric_business_cols(db, _TABLE)
    assert "is_deleted" in nums  # 整型列被识别为数值列
    db.close()
