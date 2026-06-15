"""硬化 A3「导入不盖 NOW」—— 主数据 upsert 内容没变时是真·空操作(不 bump updated_at/revision)。

防的是 owner 最担心的「陈旧导入悄悄覆盖」: 重导同一/旧文件过去会把每行 updated_at 盖成 now、
revision+1, 在 LWW 下越过别人较新的云端修改。加 ON CONFLICT ... WHERE 内容差异守卫后, 重导不变的
行不再产生任何写入, 自然不会越过云端。
"""

from __future__ import annotations

from costflow.db import CostCodeDictDAO, MasterDataMirrorDAO, open_db


def _proj(db, org="local", pid="S0001"):
    return db.fetchone(
        "SELECT project_name, updated_at, revision, is_deleted "
        "FROM cloud_project_master WHERE org_id=? AND project_id=?",
        (org, pid),
    )


def test_project_reimport_same_name_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S0001", "Madrone", source="import")
    before = _proj(db)
    assert before["revision"] == 1
    # 重导同名 → 内容没变 → updated_at / revision 都不动。
    dao.upsert_project("local", "S0001", "Madrone", source="import")
    after = _proj(db)
    assert after["revision"] == 1
    assert after["updated_at"] == before["updated_at"]
    db.close()


def test_project_changed_name_bumps(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S0001", "Madrone", source="import")
    dao.upsert_project("local", "S0001", "Madrone Ave", source="import")
    after = _proj(db)
    assert after["project_name"] == "Madrone Ave"
    assert after["revision"] == 2  # 真改了 → bump
    db.close()


def test_project_reimport_undeletes(tmp_path):
    """软删后重导同名 → 必须翻回 is_deleted=0(内容守卫含 is_deleted 检查, 不会误判空操作)。"""
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S0001", "Madrone", source="import")
    dao.soft_delete_project("local", "S0001")
    assert _proj(db)["is_deleted"] == 1
    dao.upsert_project("local", "S0001", "Madrone", source="import")
    assert _proj(db)["is_deleted"] == 0
    db.close()


def test_vendor_reimport_same_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_vendor("local", "V1", "ACME Inc", source="import")
    before = db.fetchone(
        "SELECT updated_at, revision FROM cloud_vendor_master WHERE org_id='local' AND vendor_id='V1'"
    )
    dao.upsert_vendor("local", "V1", "ACME Inc", source="import")
    after = db.fetchone(
        "SELECT updated_at, revision FROM cloud_vendor_master WHERE org_id='local' AND vendor_id='V1'"
    )
    assert after["revision"] == 1 and after["updated_at"] == before["updated_at"]
    # 改名 → bump
    dao.upsert_vendor("local", "V1", "ACME LLC", source="import")
    after2 = db.fetchone(
        "SELECT vendor_name, revision FROM cloud_vendor_master WHERE org_id='local' AND vendor_id='V1'"
    )
    assert after2["vendor_name"] == "ACME LLC" and after2["revision"] == 2
    db.close()


def test_cost_code_dict_reimport_same_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = CostCodeDictDAO(db)
    dao.upsert("local", "06-11-0010", description="Framing Labor", source="import")
    before = db.fetchone(
        "SELECT updated_at, revision FROM cloud_cost_code_dict WHERE org_id='local' AND code='06-11-0010'"
    )
    dao.upsert("local", "06-11-0010", description="Framing Labor", source="import")
    after = db.fetchone(
        "SELECT updated_at, revision FROM cloud_cost_code_dict WHERE org_id='local' AND code='06-11-0010'"
    )
    assert after["revision"] == 1 and after["updated_at"] == before["updated_at"]
    # 改描述 → bump
    dao.upsert("local", "06-11-0010", description="Framing Labour", source="import")
    after2 = db.fetchone(
        "SELECT description, revision FROM cloud_cost_code_dict WHERE org_id='local' AND code='06-11-0010'"
    )
    assert after2["description"] == "Framing Labour" and after2["revision"] == 2
    db.close()
