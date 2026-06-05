"""Step 0a: build the Project/Vendor recognition indexes FROM the DB.

The DB (``cloud_project_master`` / ``cloud_vendor_master``) is the source of
truth for recognition — the standard tables ship in the exe and are edited
in-app, not read from xlsx. These loaders must reproduce exactly what the xlsx
loader produced (same door#, parent-child, match behaviour).
"""

import os
import tempfile
import unittest

from costflow.db import Database, MasterDataMirrorDAO
from costflow.master_data_sync import (
    LOCAL_ORG_ID,
    load_projects_from_db,
    load_vendors_from_db,
    resolve_master_indexes,
)
from costflow.project_map import Project, Vendor


class MasterDataDbLoadTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def _seed(self):
        dao = MasterDataMirrorDAO(self.db)
        dao.replace_projects(
            LOCAL_ORG_ID,
            [
                Project("S1000-00", "2 Lowery Drive", door_number="2", is_parent=True),
                Project("S2000-00", "9 Oak Avenue", door_number="9", is_parent=True),
                Project("S3000-00", "9 Oak Street", door_number="9", is_parent=True),
                Project("S4000-00", "924 Magnolia Dr", door_number="924", is_parent=True),
                # child id (NN != 00) → parent-child reconstructed from id pattern
                Project("S1000-01", "2 Lowery Drive Unit B", door_number="2", is_parent=False),
            ],
        )
        dao.replace_vendors(
            LOCAL_ORG_ID,
            [Vendor("V-100", "Supply Co"), Vendor("V-200", "Build Partners LLC")],
        )

    def test_projects_loaded_from_db_with_door_and_parent_child(self):
        self._seed()
        idx = load_projects_from_db(self.db)
        self.assertEqual(len(idx.all), 5)
        # unique door# resolves; duplicate door# (9) is ambiguous
        self.assertEqual(idx.resolve_one("924 Magnolia Dr").matched.project_id, "S4000-00")
        self.assertEqual(idx.resolve_one("2").matched.project_id, "S1000-00")
        self.assertTrue(idx.resolve_one("9").ambiguous)
        # parent-child reconstructed from id pattern (S1000-01 → child)
        child = next(p for p in idx.all if p.project_id == "S1000-01")
        self.assertFalse(child.is_parent)
        self.assertEqual(child.parent_id, "S1000-00")

    def test_vendors_loaded_from_db(self):
        self._seed()
        vidx = load_vendors_from_db(self.db)
        names = {v.name for v in vidx.all}
        self.assertEqual(names, {"Supply Co", "Build Partners LLC"})

    def test_empty_db_yields_empty_index(self):
        self.assertEqual(len(load_projects_from_db(self.db).all), 0)
        self.assertEqual(len(load_vendors_from_db(self.db).all), 0)

    def test_resolve_master_indexes_uses_db_when_populated(self):
        # DB 有数据 → 直接从 DB 读，完全不碰 xlsx（给个不存在的路径也照常返回）。
        self._seed()
        projects, vendors = resolve_master_indexes(self.db, "/no/such/file.xlsx", "/no/such/dir")
        self.assertEqual(len(projects.all), 5)
        self.assertEqual(len(vendors.all), 2)
        self.assertEqual(projects.resolve_one("2").matched.project_id, "S1000-00")

    def test_resolve_master_indexes_empty_db_no_xlsx_is_safe(self):
        # DB 空 + 找不到 xlsx → 返回空索引，不崩溃，也不写 DB。
        projects, vendors = resolve_master_indexes(self.db, "", "/no/such/dir")
        self.assertEqual(len(projects.all), 0)
        self.assertEqual(len(vendors.all), 0)
        self.assertEqual(MasterDataMirrorDAO(self.db).project_count(LOCAL_ORG_ID), 0)

    def test_soft_deleted_rows_are_skipped(self):
        self._seed()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_project_master SET is_deleted=1 WHERE project_id=?",
                ("S4000-00",),
            )
        idx = load_projects_from_db(self.db)
        self.assertEqual(len(idx.all), 4)
        self.assertIsNone(idx.resolve_one("924 Magnolia Dr").matched)


if __name__ == "__main__":
    unittest.main()
