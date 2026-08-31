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
                # Hierarchy is explicit hidden metadata; the project number is display-only.
                Project(
                    "S1000-01",
                    "2 Lowery Drive Unit B",
                    door_number="2",
                    is_parent=False,
                    parent_id="S1000-00",
                ),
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
        self.assertTrue(idx.resolve_one("2").ambiguous)
        self.assertTrue(idx.resolve_one("9").ambiguous)
        # parent-child is restored only from explicit hidden parent metadata.
        child = next(p for p in idx.all if p.project_id == "S1000-01")
        self.assertFalse(child.is_parent)
        self.assertEqual(child.parent_id, "S1000-00")

    def test_project_number_is_display_only_while_uid_stays_hidden(self):
        dao = MasterDataMirrorDAO(self.db)
        dao.upsert_project(
            LOCAL_ORG_ID, "project-parent-uid", "2 Lowery Drive", project_number="S9000-00"
        )
        dao.upsert_project(
            LOCAL_ORG_ID, "project-child-uid", "2 Lowery Drive Unit B", project_number="S9000-01"
        )

        idx = load_projects_from_db(self.db)
        child = next(p for p in idx.all if p.project_id == "project-child-uid")
        self.assertEqual(child.project_number, "S9000-01")
        self.assertIsNone(child.parent_id)
        self.assertTrue(child.is_parent)
        match = idx.resolve_one("2 Lowery Drive Unit B")
        self.assertEqual(match.matched.project_id, "project-child-uid")

    def test_vendors_loaded_from_db(self):
        self._seed()
        vidx = load_vendors_from_db(self.db)
        names = {v.name for v in vidx.all}
        self.assertEqual(names, {"Supply Co", "Build Partners LLC"})
        self.assertEqual(
            {v.vendor_number for v in vidx.all},
            {"V-100", "V-200"},
        )

    def test_empty_db_yields_empty_index(self):
        self.assertEqual(len(load_projects_from_db(self.db).all), 0)
        self.assertEqual(len(load_vendors_from_db(self.db).all), 0)

    def test_resolve_master_indexes_uses_db_when_populated(self):
        # DB 有数据 → 直接从 DB 读，完全不碰 xlsx（给个不存在的路径也照常返回）。
        self._seed()
        projects, vendors = resolve_master_indexes(self.db, "/no/such/file.xlsx", "/no/such/dir")
        self.assertEqual(len(projects.all), 5)
        self.assertEqual(len(vendors.all), 2)
        self.assertTrue(projects.resolve_one("2").ambiguous)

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


class MasterDataCrudTest(unittest.TestCase):
    """Step 0b: editable master-data CRUD (the backbone the mgmt UI drives)."""

    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.dao = MasterDataMirrorDAO(self.db)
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

    def test_upsert_insert_then_update_bumps_revision(self):
        self.dao.upsert_project(LOCAL_ORG_ID, "S0001", "1 Larch Dr")
        rows = self.dao.list_projects(LOCAL_ORG_ID)
        self.assertEqual(
            [(r["project_id"], r["project_name"]) for r in rows], [("S0001", "1 Larch Dr")]
        )
        self.assertEqual(rows[0]["project_number"], "S0001")
        self.assertEqual(rows[0]["revision"], 1)
        # update same id → name changes, revision++ (not a duplicate row)
        self.dao.upsert_project(LOCAL_ORG_ID, "S0001", "1 Larch Drive")
        rows = self.dao.list_projects(LOCAL_ORG_ID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project_name"], "1 Larch Drive")
        self.assertEqual(rows[0]["project_number"], "S0001")
        self.assertEqual(rows[0]["revision"], 2)

    def test_update_project_number_only_changes_display_number(self):
        self.dao.upsert_project(LOCAL_ORG_ID, "project-uid", "1 Larch Dr", project_number="S0001")
        self.dao.update_project_number(LOCAL_ORG_ID, "project-uid", "S0099")

        rows = self.dao.list_projects(LOCAL_ORG_ID)
        self.assertEqual(
            [(r["project_id"], r["project_number"]) for r in rows], [("project-uid", "S0099")]
        )
        self.assertEqual(rows[0]["project_name"], "1 Larch Dr")

    def test_number_columns_backfill_nulls_but_preserve_blank_strings(self):
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name) "
            "VALUES('local', 'legacy-project', 'Legacy Project')"
        )
        self.db.execute(
            "INSERT INTO cloud_vendor_master(org_id, vendor_id, vendor_name) "
            "VALUES('local', 'legacy-vendor', 'Legacy Vendor')"
        )

        self.db._ensure_current_schema()
        self.assertEqual(
            self.dao.list_projects(LOCAL_ORG_ID)[0]["project_number"], "legacy-project"
        )
        self.assertEqual(self.dao.list_vendors(LOCAL_ORG_ID)[0]["vendor_number"], "legacy-vendor")

        self.dao.update_project_number(LOCAL_ORG_ID, "legacy-project", "")
        self.dao.update_vendor_number(LOCAL_ORG_ID, "legacy-vendor", "")
        self.db._ensure_current_schema()

        self.assertEqual(self.dao.list_projects(LOCAL_ORG_ID)[0]["project_number"], "")
        self.assertEqual(self.dao.list_vendors(LOCAL_ORG_ID)[0]["vendor_number"], "")

    def test_soft_delete_hides_from_list_count_and_index(self):
        self.dao.upsert_project(LOCAL_ORG_ID, "S0001", "1 Larch Dr")
        self.dao.upsert_project(LOCAL_ORG_ID, "S0002", "924 Magnolia Dr")
        self.dao.soft_delete_project(LOCAL_ORG_ID, "S0001")
        ids = {r["project_id"] for r in self.dao.list_projects(LOCAL_ORG_ID)}
        self.assertEqual(ids, {"S0002"})
        self.assertEqual(self.dao.project_count(LOCAL_ORG_ID), 1)
        # recognition index also excludes the soft-deleted project
        idx = load_projects_from_db(self.db)
        self.assertEqual({p.project_id for p in idx.all}, {"S0002"})

    def test_upsert_revives_soft_deleted_row(self):
        self.dao.upsert_project(LOCAL_ORG_ID, "S0001", "1 Larch Dr")
        self.dao.soft_delete_project(LOCAL_ORG_ID, "S0001")
        self.dao.upsert_project(LOCAL_ORG_ID, "S0001", "1 Larch Dr")
        ids = {r["project_id"] for r in self.dao.list_projects(LOCAL_ORG_ID)}
        self.assertEqual(ids, {"S0001"})

    def test_vendor_crud_with_normalized_name(self):
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V-1", "Build Partners LLC")
        rows = self.dao.list_vendors(LOCAL_ORG_ID)
        self.assertEqual(rows[0]["vendor_name"], "Build Partners LLC")
        self.assertEqual(rows[0]["vendor_number"], "V-1")
        self.assertTrue(rows[0]["normalized_vendor_name"])  # normalized populated
        self.dao.soft_delete_vendor(LOCAL_ORG_ID, "V-1")
        self.assertEqual(self.dao.vendor_count(LOCAL_ORG_ID), 0)

    def test_update_vendor_number_only_changes_display_number(self):
        self.dao.upsert_vendor(
            LOCAL_ORG_ID, "vendor-uid", "Build Partners LLC", vendor_number="V-1"
        )
        self.dao.update_vendor_number(LOCAL_ORG_ID, "vendor-uid", "V-99")

        rows = self.dao.list_vendors(LOCAL_ORG_ID)
        self.assertEqual(
            [(r["vendor_id"], r["vendor_number"]) for r in rows], [("vendor-uid", "V-99")]
        )
        self.assertEqual(rows[0]["vendor_name"], "Build Partners LLC")

    def test_import_merge_updates_import_rows_keeps_others(self):
        # Project names are the business identity. Reusing a display number with
        # a different name creates a different project and never renames S1.
        from costflow.master_data_sync import import_master_indexes
        from costflow.project_map import ProjectIndex, VendorIndex

        self.dao.upsert_project(LOCAL_ORG_ID, "S1", "old name", source="import")
        self.dao.upsert_project(LOCAL_ORG_ID, "KEEP", "in-app only")  # manual
        pidx = ProjectIndex([Project("S1", "new name"), Project("S2", "924 Magnolia Dr")])
        res = import_master_indexes(self.dao, LOCAL_ORG_ID, pidx, VendorIndex([]), mode="merge")
        self.assertEqual(res.projects_upserted, 2)
        self.assertEqual(res.projects_deleted, 0)
        by_id = {r["project_id"]: r["project_name"] for r in self.dao.list_projects(LOCAL_ORG_ID)}
        self.assertEqual(by_id["S1"], "old name")
        generated = {pid: name for pid, name in by_id.items() if pid.startswith("project-")}
        self.assertEqual(set(generated.values()), {"new name", "924 Magnolia Dr"})
        self.assertIn("KEEP", by_id)  # merge does NOT remove in-app rows

    def test_import_does_not_overwrite_manual_row(self):
        # ⑤ 完全保护: 相同编号不是身份。手动项目保留，另一个名称成为新项目。
        from costflow.master_data_sync import import_master_indexes
        from costflow.project_map import ProjectIndex, Vendor, VendorIndex

        self.dao.upsert_project(LOCAL_ORG_ID, "S1", "我的手填名字")  # manual
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V1", "我的手填供应商")  # manual
        pidx = ProjectIndex([Project("S1", "excel 名字")])
        vidx = VendorIndex([Vendor("V1", "excel 供应商")])
        import_master_indexes(self.dao, LOCAL_ORG_ID, pidx, vidx, mode="replace")
        projects = {row["project_name"]: row for row in self.dao.list_projects(LOCAL_ORG_ID)}
        vrow = self.dao.list_vendors(LOCAL_ORG_ID)[0]
        self.assertEqual(projects["我的手填名字"]["source"], "manual")
        self.assertEqual(projects["excel 名字"]["source"], "import")
        self.assertTrue(projects["excel 名字"]["project_id"].startswith("project-"))
        self.assertEqual(vrow["vendor_name"], "我的手填供应商")
        self.assertEqual(vrow["source"], "manual")

    def test_explicit_parent_override_persists_and_loads(self):
        # 显式指定隐藏父 UID → 存 raw_json → 加载时生效。
        self.dao.upsert_project(LOCAL_ORG_ID, "100", "Child House", parent_id="S0069-00")
        idx = load_projects_from_db(self.db)
        p = next(x for x in idx.all if x.project_id == "100")
        self.assertEqual(p.parent_id, "S0069-00")
        self.assertFalse(p.is_parent)
        # 覆盖为顶层(空) → is_parent True
        self.dao.upsert_project(LOCAL_ORG_ID, "100", "Child House", parent_id="")
        idx = load_projects_from_db(self.db)
        p = next(x for x in idx.all if x.project_id == "100")
        self.assertIsNone(p.parent_id)
        self.assertTrue(p.is_parent)

    def test_no_parent_override_stays_top_level_regardless_of_project_number(self):
        # 不传 parent_id → 顶层；编号后缀不得建立父子关系。
        self.dao.upsert_project(LOCAL_ORG_ID, "S1000-01", "Unit B")
        idx = load_projects_from_db(self.db)
        p = next(x for x in idx.all if x.project_id == "S1000-01")
        self.assertIsNone(p.parent_id)
        self.assertTrue(p.is_parent)

    def test_recognize_vendors_if_missing_fills_then_noops(self):
        from costflow.db import FlowTransactionDAO, SettingsDAO
        from costflow.master_data_sync import recognize_vendors_if_missing
        from costflow.project_map import Vendor, VendorIndex
        from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

        SettingsDAO(self.db).set(SETTING_BUSINESS_API_READ_MODELS, "0")

        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "v-1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "payee": "Home Depot",
                    "amount": 10,
                }
            ],
        )
        vidx = VendorIndex([Vendor("V-1", "Home Depot"), Vendor("V-2", "Lowes")])
        n = recognize_vendors_if_missing(self.db, vidx)
        self.assertEqual(n, 1)
        row = self.db.fetchone(
            "SELECT recognized_vendor_name, recognized_vendor_state FROM flow_transactions WHERE record_key='v-1'"
        )
        self.assertEqual(row["recognized_vendor_name"], "Home Depot")
        self.assertTrue((row["recognized_vendor_state"] or "").strip())
        # second call is a guarded no-op (already recognised)
        self.assertEqual(recognize_vendors_if_missing(self.db, vidx), 0)

    def test_upsert_default_source_is_manual(self):
        # 基础(来源标记): 管理界面手动新增/修改 → source='manual'(默认)。
        self.dao.upsert_project(LOCAL_ORG_ID, "S1", "1 Larch Dr")
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V-1", "Home Depot")
        prow = self.dao.list_projects(LOCAL_ORG_ID)[0]
        vrow = self.dao.list_vendors(LOCAL_ORG_ID)[0]
        self.assertEqual(prow["source"], "manual")
        self.assertEqual(vrow["source"], "manual")

    def test_upsert_import_source_tag(self):
        # 来源标记: 导入路径显式标 'import'，可与手动行区分(供 ④⑤ 用)。
        self.dao.upsert_project(LOCAL_ORG_ID, "S1", "a", source="import")
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V-1", "Home Depot", source="import")
        self.assertEqual(self.dao.list_projects(LOCAL_ORG_ID)[0]["source"], "import")
        self.assertEqual(self.dao.list_vendors(LOCAL_ORG_ID)[0]["source"], "import")

    def test_import_master_indexes_tags_rows_import(self):
        # import_master_indexes 走的是导入,新增/更新的行来源应记为 'import'。
        from costflow.master_data_sync import import_master_indexes
        from costflow.project_map import ProjectIndex, Vendor, VendorIndex

        pidx = ProjectIndex([Project("S1", "a")])
        vidx = VendorIndex([Vendor("V-1", "Home Depot")])
        import_master_indexes(self.dao, LOCAL_ORG_ID, pidx, vidx, mode="merge")
        self.assertEqual(self.dao.list_projects(LOCAL_ORG_ID)[0]["source"], "import")
        self.assertEqual(self.dao.list_vendors(LOCAL_ORG_ID)[0]["source"], "import")

    def test_import_replace_soft_deletes_only_import_rows(self):
        # ⑤ 覆盖模式只软删"来源=import"且 Excel 里没有的行; 手动行(MINE)受保护不删。
        from costflow.master_data_sync import import_master_indexes
        from costflow.project_map import ProjectIndex, Vendor, VendorIndex

        self.dao.upsert_project(LOCAL_ORG_ID, "S1", "a", source="import")
        self.dao.upsert_project(LOCAL_ORG_ID, "GONE", "import, not in file", source="import")
        self.dao.upsert_project(LOCAL_ORG_ID, "MINE", "manual, not in file")  # manual
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V-IMP", "Imported", source="import")
        self.dao.upsert_vendor(LOCAL_ORG_ID, "V-MINE", "My Vendor")  # manual, not in file
        pidx = ProjectIndex([Project("S1", "a")])
        vidx = VendorIndex([Vendor("V-IMP", "Imported")])
        res = import_master_indexes(self.dao, LOCAL_ORG_ID, pidx, vidx, mode="replace")
        self.assertEqual(res.projects_deleted, 1)  # only GONE
        self.assertEqual(res.vendors_deleted, 0)  # V-MINE manual, V-IMP in file
        pids = {r["project_id"] for r in self.dao.list_projects(LOCAL_ORG_ID)}
        vids = {r["vendor_id"] for r in self.dao.list_vendors(LOCAL_ORG_ID)}
        self.assertEqual(pids, {"S1", "MINE"})  # GONE deleted, MINE protected
        self.assertEqual(vids, {"V-IMP", "V-MINE"})  # V-MINE protected


if __name__ == "__main__":
    unittest.main()
