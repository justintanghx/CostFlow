"""大改造III A1 (第11项): 主数据导入计数区分「新增」与「更新」。

owner 反馈: 在供应商视角导入和之前一样的文件、选「合并」, 结果仍显示全部行数新增。
根因: import_master_indexes 把 insert 与 update 混算成 upserted。修复后重导同一文件 →
新增 0、更新=全部, 不再误报。
"""

import os
import tempfile
import unittest

from costflow.db import Database, MasterDataMirrorDAO
from costflow.master_data_sync import LOCAL_ORG_ID, import_master_indexes
from costflow.project_map import Project, ProjectIndex, Vendor, VendorIndex


class MasterImportDedupTest(unittest.TestCase):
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

    def _vendors(self, pairs):
        return VendorIndex([Vendor(vendor_id=vid, name=name) for vid, name in pairs])

    def _projects(self, pairs):
        return ProjectIndex([Project(pid, name) for pid, name in pairs])

    def _import(self, projects, vendors, mode="merge"):
        return import_master_indexes(self.dao, LOCAL_ORG_ID, projects, vendors, mode=mode)

    def test_reimport_same_file_reports_zero_new(self):
        vendors = self._vendors([("V1", "Acme Co"), ("V2", "Zeta LLC"), ("V3", "Beta Inc")])
        projects = self._projects([("S1000-00", "2 Lowery Dr"), ("S2000-00", "9 Oak Ave")])

        first = self._import(projects, vendors)
        self.assertEqual(first.vendors_added, 3)
        self.assertEqual(first.vendors_updated, 0)
        self.assertEqual(first.projects_added, 2)
        self.assertEqual(first.projects_updated, 0)

        # 重导完全相同的文件(合并) → 0 新增、全部更新。
        again = self._import(projects, vendors)
        self.assertEqual(again.vendors_added, 0)
        self.assertEqual(again.vendors_updated, 3)
        self.assertEqual(again.projects_added, 0)
        self.assertEqual(again.projects_updated, 2)

        # 旧字段兼容: upserted = added + updated。
        self.assertEqual(again.vendors_upserted, 3)
        self.assertEqual(again.projects_upserted, 2)

    def test_mixed_new_and_changed_vendors(self):
        self._import(self._projects([]), self._vendors([("V1", "Acme Co"), ("V2", "Zeta LLC")]))

        # 第二批: V1 改名(更新)、V2 不变(更新)、V9 全新(新增)。
        second = self._import(
            self._projects([]),
            self._vendors([("V1", "Acme Corporation"), ("V2", "Zeta LLC"), ("V9", "New Vendor")]),
        )
        self.assertEqual(second.vendors_added, 1)  # 仅 V9
        self.assertEqual(second.vendors_updated, 2)  # V1, V2
        self.assertEqual(second.vendors_upserted, 3)

    def test_duplicate_id_within_one_file_counts_added_once(self):
        # 同一文件内重复 id 只计一次新增, 第二次出现算更新。
        res = self._import(
            self._projects([]),
            self._vendors([("V1", "Acme Co"), ("V1", "Acme Co (dup)")]),
        )
        self.assertEqual(res.vendors_added, 1)
        self.assertEqual(res.vendors_updated, 1)

    def test_project_renumber_reuses_name_uid_and_new_project_gets_opaque_uid(self):
        first = ProjectIndex(
            [Project(project_id="", name="100 Main St", project_number="S0001")]
        )
        self._import(first, self._vendors([]))
        first_row = self.dao.list_projects(LOCAL_ORG_ID)[0]
        hidden_uid = first_row["project_id"]
        self.assertTrue(hidden_uid.startswith("project-"))
        self.assertNotEqual(hidden_uid, "S0001")

        second = ProjectIndex(
            [Project(project_id="S9999", name="  100   MAIN st ", project_number="S9999")]
        )
        result = self._import(second, self._vendors([]))
        row = self.dao.list_projects(LOCAL_ORG_ID)[0]
        self.assertEqual(result.projects_added, 0)
        self.assertEqual(result.projects_updated, 1)
        self.assertEqual(row["project_id"], hidden_uid)
        self.assertEqual(row["project_number"], "S9999")

    def test_duplicate_project_names_in_one_file_fail_closed(self):
        projects = ProjectIndex(
            [
                Project(project_id="S1", name="Duplicate Name"),
                Project(project_id="S2", name=" duplicate   name "),
            ]
        )
        with self.assertRaisesRegex(ValueError, "project_name_duplicate_in_import"):
            self._import(projects, self._vendors([]))
        self.assertEqual(self.dao.list_projects(LOCAL_ORG_ID), [])

    def test_soft_deleted_project_is_revived_with_same_uid_and_keeps_missing_number(self):
        self._import(
            ProjectIndex(
                [Project(project_id="", name="100 Main St", project_number="S0001")]
            ),
            self._vendors([]),
        )
        original = self.dao.list_projects(LOCAL_ORG_ID)[0]
        hidden_uid = str(original["project_id"])
        self.dao.soft_delete_project(LOCAL_ORG_ID, hidden_uid)

        result = self._import(
            ProjectIndex(
                [Project(project_id="", name=" 100   MAIN st ", project_number="")]
            ),
            self._vendors([]),
        )

        self.assertEqual(result.projects_added, 0)
        self.assertEqual(result.projects_updated, 1)
        revived = self.dao.list_projects(LOCAL_ORG_ID)[0]
        self.assertEqual(revived["project_id"], hidden_uid)
        self.assertEqual(revived["project_number"], "S0001")


if __name__ == "__main__":
    unittest.main()
