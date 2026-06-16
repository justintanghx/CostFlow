"""大改造III F-M0: 文档智能本地表(v25, 合并 main 时从 v23 顺延) + DAO + ReconItem 单测。

纯本地、可单测: 用临时库验证 v25 四表建出、迁移幂等(重开不报错)、各 DAO 往返,
以及 ReconItem/recon_status 汇总逻辑。
"""

from __future__ import annotations

import struct

from costflow.db import (
    SCHEMA_VERSION,
    CostCodeEmbeddingDAO,
    Database,
    KnowledgeBaseDAO,
    OcrTextCacheDAO,
    ReconciliationResultDAO,
)
from costflow.services.doc_intelligence.schema import (
    VERDICT_MISMATCH,
    VERDICT_MISSING,
    VERDICT_OK,
    VERDICT_WARN,
    ReconItem,
    recon_status,
)


def _open(tmp_path):
    return Database(str(tmp_path / "t.db"))


def test_v25_tables_exist_and_migration_idempotent(tmp_path):
    db = _open(tmp_path)
    names = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in (
        "ocr_text_cache",
        "cost_code_embeddings",
        "reconciliation_results",
        "knowledge_base_entries",
    ):
        assert t in names
    # v25 四表存在; 版本随 SCHEMA_VERSION 走(v26 起又加了 audit_log uid/synced, 不影响这四表)。
    assert db.fetchone("SELECT value FROM schema_meta WHERE key='version'")["value"] == str(
        SCHEMA_VERSION
    )
    db.close()
    # 重开同一文件 → _ensure_current_schema 再跑一遍, 必须幂等不报错。
    db2 = Database(str(tmp_path / "t.db"))
    assert db2.fetchone("SELECT value FROM schema_meta WHERE key='version'")["value"] == str(
        SCHEMA_VERSION
    )
    db2.close()


def test_ocr_text_cache_dao(tmp_path):
    dao = OcrTextCacheDAO(_open(tmp_path))
    dao.put(
        "h1",
        "C:/a/inv.png",
        "Home Depot 2x6 lumber $800",
        ocr_engine="rapidocr",
        record_id=7,
        line_count=3,
    )
    got = dao.get("h1")
    assert got["ocr_text"].startswith("Home Depot")
    assert got["record_id"] == 7 and got["ocr_engine"] == "rapidocr"
    hits = dao.search("lumber")
    assert hits and hits[0]["file_hash"] == "h1"
    assert dao.search("nonexistent-token-xyz") == []


def test_cost_code_embedding_dao(tmp_path):
    dao = CostCodeEmbeddingDAO(_open(tmp_path))
    vec = struct.pack("<4f", 0.1, 0.2, 0.3, 0.4)
    dao.put(
        "06-12-0000",
        "scope_en",
        "bge-small-en-v1.5",
        dim=4,
        vector=vec,
        text_hash="x",
        source_text="Framing",
    )
    got = dao.get("06-12-0000", "scope_en", "bge-small-en-v1.5")
    assert got["dim"] == 4 and got["vector"] == vec and got["source_text"] == "Framing"
    assert len(dao.all_for_model("bge-small-en-v1.5")) == 1
    dao.clear_model("bge-small-en-v1.5")
    assert dao.all_for_model("bge-small-en-v1.5") == []


def test_reconciliation_result_dao(tmp_path):
    dao = ReconciliationResultDAO(_open(tmp_path))
    dao.put(
        42,
        status=VERDICT_WARN,
        payload='[{"field":"payee"}]',
        confidence=0.7,
        source_file="inv.png",
    )
    got = dao.get(42)
    assert got["status"] == VERDICT_WARN and got["confidence"] == 0.7
    assert len(dao.all()) == 1
    dao.clear(42)
    assert dao.get(42) is None


def test_knowledge_base_dao(tmp_path):
    dao = KnowledgeBaseDAO(_open(tmp_path))
    rid = dao.add(
        "560 项目动态成本超预算的科目: 06-12", title="超预算", tags="预算,560", author="me"
    )
    assert rid > 0
    assert len(dao.all()) == 1
    assert dao.search("超预算")[0]["id"] == rid
    assert dao.search("毫不相干的词") == []
    dao.delete(rid)
    assert dao.all() == []


def test_recon_item_status_rollup():
    ok = ReconItem(field="a", verdict=VERDICT_OK)
    warn = ReconItem(field="b", verdict=VERDICT_WARN)
    missing = ReconItem(field="c", verdict=VERDICT_MISSING)
    bad = ReconItem(field="d", verdict=VERDICT_MISMATCH)
    assert recon_status([ok, ok]) == VERDICT_OK
    assert recon_status([ok, warn]) == VERDICT_WARN
    assert recon_status([ok, missing]) == VERDICT_WARN
    assert recon_status([ok, warn, bad]) == VERDICT_MISMATCH
    assert recon_status([]) == VERDICT_OK
