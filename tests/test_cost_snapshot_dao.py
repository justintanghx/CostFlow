"""大改造III D-M0: 成本拍照基础设施(cloud_cost_snapshots + CostSnapshotDAO, 不可变)。"""

import json
import os
import tempfile
import unittest

from costflow.db import SCHEMA_VERSION, CostSnapshotDAO, Database


class CostSnapshotDAOTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = h.name
        h.close()
        self.db = Database(self.db_path)
        self.dao = CostSnapshotDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for s in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + s)
                except FileNotFoundError:
                    pass

    def test_schema_version_and_table(self):
        self.assertGreaterEqual(SCHEMA_VERSION, 21)
        # 表存在(空库即可查)。
        self.assertEqual(self.dao.list_snapshots("local"), [])

    def test_create_and_list_newest_first(self):
        payload = {"codes": [{"code": "06-11-0010", "budget": 100.0, "dynamic": 80.0}]}
        s1 = self.dao.create_snapshot(
            "local",
            project_id="P1",
            snapshot_json=json.dumps(payload),
            label="期初",
            budget_version_id="V1",
            author="alice",
            total_budget=100.0,
            total_dynamic=80.0,
        )
        s2 = self.dao.create_snapshot(
            "local", project_id="P1", snapshot_json="{}", label="期中", author="bob"
        )
        rows = self.dao.list_snapshots("local", project_id="P1")
        self.assertEqual([str(r["id"]) for r in rows], [s2, s1])  # 最新在前
        self.assertEqual(str(rows[1]["label"]), "期初")
        self.assertEqual(str(rows[1]["author"]), "alice")
        self.assertEqual(float(rows[1]["total_dynamic"]), 80.0)

    def test_get_snapshot_preserves_json(self):
        payload = {"codes": [{"code": "33-70-0000", "budget": 5.0}], "totals": {"budget": 5.0}}
        sid = self.dao.create_snapshot("local", project_id="P2", snapshot_json=json.dumps(payload))
        row = self.dao.get_snapshot(sid)
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row["snapshot_json"]), payload)

    def test_project_filter_and_soft_delete(self):
        a = self.dao.create_snapshot("local", project_id="PA", snapshot_json="{}")
        self.dao.create_snapshot("local", project_id="PB", snapshot_json="{}")
        self.assertEqual(len(self.dao.list_snapshots("local", project_id="PA")), 1)
        self.assertEqual(len(self.dao.list_snapshots("local")), 2)  # 不限项目 = 全部
        self.dao.soft_delete_snapshot("local", a)
        self.assertEqual(self.dao.list_snapshots("local", project_id="PA"), [])
        # 软删后仍可 include_deleted 查回(快照不可变, 不物理删)。
        self.assertEqual(
            len(self.dao.list_snapshots("local", project_id="PA", include_deleted=True)), 1
        )

    def test_snapshots_are_append_only(self):
        """DAO 不提供编辑接口 → 快照不可变(决策3 定格不变)。"""
        self.assertFalse(hasattr(self.dao, "update_snapshot"))
        self.assertTrue(hasattr(self.dao, "create_snapshot"))


if __name__ == "__main__":
    unittest.main()
