"""条23 修改记录与恢复 —— DB 地基(schema v23 + ChangeLogDAO + 各表 restore_*)。

守住: ① v23 给 audit_log 加 project_id/project_name/restored_*/undo_audit_id 列(幂等);
② ChangeLogDAO 记 增/改/删/恢复 + 按项目/全局查询 + 可恢复列表(删且未恢复) + 恢复留痕;
③ 5 张主数据表软删→恢复闭环(is_deleted 翻回, 行重现)。本层无 Qt/无 UI。
"""

import os
import tempfile
import unittest

import pytest

from costflow.db import (
    SCHEMA_VERSION,
    ChangeLogDAO,
    ContractLedgerDAO,
    CostCodeDictDAO,
    Database,
    MasterDataMirrorDAO,
    WorkerRosterDAO,
)

pytestmark = pytest.mark.db

ORG = "local"


class SchemaV23Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.db.close()

    def test_version_and_columns(self):
        self.assertGreaterEqual(SCHEMA_VERSION, 23)
        cols = set(self.db._table_columns("audit_log"))
        for c in ("project_id", "project_name", "restored_at", "restored_by", "undo_audit_id"):
            self.assertIn(c, cols)

    def test_apply_v23_idempotent(self):
        # 再次运行迁移不应报错、不重复加列。
        self.db._apply_v23()
        self.db._apply_v23()
        cols = [c for c in self.db._table_columns("audit_log") if c == "project_id"]
        self.assertEqual(len(cols), 1)


class ChangeLogDAOTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))
        self.log = ChangeLogDAO(self.db)

    def tearDown(self):
        self.db.close()

    def test_insert_modify_logged_and_project_scoped(self):
        self.log.log_insert(
            entity_type="contract", entity_key="C1", project_id="S1", project_name="项目甲"
        )
        self.log.log_modify(
            entity_type="contract",
            entity_key="C1",
            field_key="contract_amount",
            old_value="100",
            new_value="200",
            project_id="S1",
            project_name="项目甲",
        )
        self.log.log_insert(entity_type="contract", entity_key="C2", project_id="S2")
        s1 = self.log.list_by_project("S1")
        self.assertEqual({r["entity_key"] for r in s1}, {"C1"})
        self.assertEqual({r["action"] for r in s1}, {"insert", "modify"})
        self.assertEqual(len(self.log.list_global()), 3)
        # 最新在前(DESC)。
        self.assertEqual(self.log.list_global()[0]["entity_key"], "C2")

    def test_delete_snapshot_restorable_then_restore_excluded(self):
        snap = {"id": "W9", "worker_name": "张三", "labor_trade": "电工"}
        aid = self.log.log_delete(entity_type="worker", entity_key="W9", payload={"snapshot": snap})
        restorable = self.log.deleted_restorable()
        self.assertEqual(len(restorable), 1)
        self.assertEqual(restorable[0]["payload"]["snapshot"], snap)  # 整行快照保留
        # 恢复 → 标记 restored_* + 追加一条 restore 记录(undo_audit_id 指回)。
        new_id = self.log.log_restore(aid, restored_by="alice")
        rec = self.log.get(aid)
        self.assertIsNotNone(rec["restored_at"])
        self.assertEqual(rec["restored_by"], "alice")
        undo = self.log.get(new_id)
        self.assertEqual(undo["action"], "restore")
        self.assertEqual(int(undo["undo_audit_id"]), aid)
        # 已恢复 → 不再出现在可恢复列表。
        self.assertEqual(self.log.deleted_restorable(), [])

    def test_deleted_restorable_project_scope(self):
        self.log.log_delete(entity_type="contract", entity_key="C1", project_id="S1")
        self.log.log_delete(entity_type="vendor", entity_key="V1", project_id="")  # 全局主数据
        self.assertEqual(len(self.log.deleted_restorable(project_id="S1")), 1)
        self.assertEqual(len(self.log.deleted_restorable(project_id="")), 1)  # 全局
        self.assertEqual(len(self.log.deleted_restorable()), 2)  # 不限项目=全部


class MasterRestoreRoundTripTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.db.close()

    def test_project_soft_delete_then_restore(self):
        dao = MasterDataMirrorDAO(self.db)
        dao.upsert_project(ORG, "S1", "项目甲", "")
        self.assertEqual(len(dao.list_projects(ORG)), 1)
        dao.soft_delete_project(ORG, "S1")
        self.assertEqual(len(dao.list_projects(ORG)), 0)
        dao.restore_project(ORG, "S1")
        self.assertEqual(len(dao.list_projects(ORG)), 1)

    def test_vendor_soft_delete_then_restore(self):
        dao = MasterDataMirrorDAO(self.db)
        dao.upsert_vendor(ORG, "V1", "Acme")
        self.assertEqual(len(dao.list_vendors(ORG)), 1)
        dao.soft_delete_vendor(ORG, "V1")
        self.assertEqual(len(dao.list_vendors(ORG)), 0)
        dao.restore_vendor(ORG, "V1")
        self.assertEqual(len(dao.list_vendors(ORG)), 1)

    def test_cost_code_soft_delete_then_restore(self):
        dao = CostCodeDictDAO(self.db)
        dao.upsert(ORG, "99-99-0099", description="x")
        self.assertEqual(dao.count(ORG), 1)
        dao.soft_delete(ORG, "99-99-0099")
        self.assertEqual(dao.count(ORG), 0)
        dao.restore(ORG, "99-99-0099")
        self.assertEqual(dao.count(ORG), 1)

    def test_contract_soft_delete_then_restore_cascades_lines(self):
        dao = ContractLedgerDAO(self.db)
        cid = dao.upsert_contract(ORG, contract_name="合同A", vendor_name="Acme", project_id="S1")
        dao.upsert_line(ORG, cid, scope_cost_code="06-11-0000", split_amount=100.0, project_id="S1")
        self.assertEqual(len(dao.list_contracts(ORG)), 1)
        self.assertEqual(len(dao.lines_for(cid)), 1)
        dao.soft_delete_contract(ORG, cid)
        self.assertEqual(len(dao.list_contracts(ORG)), 0)
        self.assertEqual(len(dao.lines_for(cid)), 0)  # 明细级联软删
        dao.restore_contract(ORG, cid)
        self.assertEqual(len(dao.list_contracts(ORG)), 1)
        self.assertEqual(len(dao.lines_for(cid)), 1)  # 明细级联恢复

    def test_worker_soft_delete_then_restore(self):
        dao = WorkerRosterDAO(self.db)
        wid = dao.upsert(ORG, None, worker_name="张三", labor_trade="电工")
        self.assertEqual(len(dao.list(ORG)), 1)
        dao.soft_delete(ORG, wid)
        self.assertEqual(len(dao.list(ORG)), 0)
        dao.restore(ORG, wid)
        self.assertEqual(len(dao.list(ORG)), 1)


if __name__ == "__main__":
    unittest.main()
