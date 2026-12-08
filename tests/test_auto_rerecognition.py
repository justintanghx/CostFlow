"""第二批 ④ 自动重识别.

主数据(标准项目/供应商)改名或新增后,"无法对应/空/多义"的叶子行要能自动重新识别;
但已识别成功(有 project_id/vendor_id)或用户手动确认(state=user)的行永远冻结、不被重算
覆盖。这里测纯逻辑单元: SplitEngine.rerecognize_unmatched (项目) 与
master_data_sync.rerecognize_unmatched_vendors (供应商)。
"""

import unittest

from costflow.cost_code import CostCodeIndex
from costflow.master_data_sync import rerecognize_unmatched_vendors
from costflow.project_map import (
    Project,
    ProjectIndex,
    Vendor,
    VendorIndex,
    VendorResolver,
)
from costflow.schema import Record
from costflow.split_engine import SplitEngine


def make_record(record_id=1, **values):
    raw = {k: str(v) for k, v in values.items()}
    return Record(
        record_id=record_id,
        excel_row=record_id + 1,
        raw=dict(raw),
        effective=dict(raw),
        record_key=f"k{record_id}",
    )


def _swap_master(engine, projects):
    """模拟用户改/加了标准项目表 → 换掉引擎的 project_index 并清掉缓存的 resolver。"""
    engine.project_index = ProjectIndex(projects)
    engine._project_resolver = None


class ProjectRerecognitionTest(unittest.TestCase):
    def _engine(self, projects):
        return SplitEngine(ProjectIndex(projects), CostCodeIndex([]))

    def test_unmatched_row_rerecognizes_after_master_gains_project(self):
        eng = self._engine([])  # 主数据空 → 一开始认不出
        rec = make_record(sw_project_addr="924 Magnolia Dr", amount="100")
        rows = eng.auto_split(rec)
        self.assertEqual(rows[0].recognized_project_id, "")
        # owner 把这个项目加进标准表:
        _swap_master(
            eng, [Project("S4000-00", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [rec.record_id])
        self.assertEqual(rows[0].recognized_project_id, "S4000-00")
        self.assertEqual(rows[0].recognized_project_state, "confirmed")

    def test_ambiguous_row_rerecognizes_when_disambiguated(self):
        # 多义(一个号对上两个项目) → id 空; 删掉其中一个后变唯一 → 自动认上。
        eng = self._engine(
            [
                Project("S1-00", "9 Oak Ave", door_number="9", is_parent=True),
                Project("S2-00", "9 Oak St", door_number="9", is_parent=True),
            ]
        )
        rec = make_record(sw_project_addr="9", amount="100")
        rows = eng.auto_split(rec)
        self.assertEqual(rows[0].recognized_project_state, "ambiguous")
        self.assertEqual(rows[0].recognized_project_id, "")
        _swap_master(eng, [Project("S1-00", "9 Oak Ave", door_number="9", is_parent=True)])
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [rec.record_id])
        self.assertEqual(rows[0].recognized_project_id, "S1-00")

    def test_directory_rename_refreshes_stored_name_with_same_identity(self):
        eng = self._engine([Project("S1-00", "Old Name", door_number="2", is_parent=True)])
        rec = make_record(sw_project_addr="Old Name", amount="100")
        rows = eng.auto_split(rec)
        self.assertEqual(rows[0].recognized_project_id, "S1-00")
        _swap_master(eng, [Project("S1-00", "New Name", door_number="2", is_parent=True)])
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [rec.record_id])
        self.assertEqual(rows[0].recognized_project_id, "S1-00")
        self.assertEqual(rows[0].recognized_project_name, "New Name")
        self.assertEqual(eng.rerecognize_unmatched(), [])

    def test_user_confirmed_row_is_frozen(self):
        eng = self._engine([])
        rec = make_record(sw_project_addr="924 Magnolia Dr", amount="100")
        rows = eng.auto_split(rec)
        eng.set_recognized_project(rows[0].row_id, "手填名字")  # state=user
        self.assertEqual(rows[0].recognized_project_state, "user")
        _swap_master(
            eng, [Project("S4000-00", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [])
        self.assertEqual(rows[0].recognized_project_state, "user")


class VendorRerecognitionTest(unittest.TestCase):
    def _resolver(self, vendors):
        return VendorResolver(VendorIndex(vendors))

    def test_unmatched_vendor_rerecognizes_after_master_gains_vendor(self):
        rec = make_record(payee="Home Depot")
        rec.derived = {
            "recognized_vendor_id": "",
            "recognized_vendor_state": "unmatched",
            "recognized_vendor_name": "",
        }
        changed = rerecognize_unmatched_vendors(
            [rec], self._resolver([Vendor("V-1", "Home Depot")])
        )
        self.assertEqual(changed, [rec])
        self.assertEqual(rec.derived["recognized_vendor_id"], "V-1")
        self.assertEqual(rec.derived["recognized_vendor_name"], "Home Depot")

    def test_matched_vendor_is_frozen(self):
        rec = make_record(payee="Home Depot")
        rec.derived = {
            "recognized_vendor_id": "V-OLD",
            "recognized_vendor_state": "confirmed",
            "recognized_vendor_name": "Home Depot Old",
        }
        changed = rerecognize_unmatched_vendors(
            [rec], self._resolver([Vendor("V-1", "Home Depot")])
        )
        self.assertEqual(changed, [])
        self.assertEqual(rec.derived["recognized_vendor_id"], "V-OLD")

    def test_user_confirmed_vendor_is_frozen(self):
        rec = make_record(payee="Home Depot")
        rec.derived = {
            "recognized_vendor_id": "",
            "recognized_vendor_state": "user",
            "recognized_vendor_name": "手填供应商",
        }
        changed = rerecognize_unmatched_vendors(
            [rec], self._resolver([Vendor("V-1", "Home Depot")])
        )
        self.assertEqual(changed, [])
        self.assertEqual(rec.derived["recognized_vendor_state"], "user")

    def test_blank_payee_left_alone(self):
        rec = make_record(payee="")
        rec.derived = {"recognized_vendor_id": "", "recognized_vendor_state": "unmatched"}
        changed = rerecognize_unmatched_vendors(
            [rec], self._resolver([Vendor("V-1", "Home Depot")])
        )
        self.assertEqual(changed, [])


class OrphanedRerecognitionTest(unittest.TestCase):
    """① 动态识别: 已识别项目/供应商被删除后, 指向已删项目的行应重识别(不再显示旧快照名)。"""

    def _engine(self, projects):
        return SplitEngine(ProjectIndex(projects), CostCodeIndex([]))

    # ---- 项目侧 ----

    def test_orphaned_project_rerecognizes_when_new_project_added(self):
        # 先识别成 OLD_ID, 然后主数据把 OLD_ID 删掉并加了一个能匹配的新项目。
        eng = self._engine(
            [Project("OLD_ID", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        rec = make_record(sw_project_addr="924 Magnolia Dr", amount="100")
        rows = eng.auto_split(rec)
        self.assertEqual(rows[0].recognized_project_id, "OLD_ID")
        # 删掉 OLD_ID, 换成新 ID NEW_ID
        _swap_master(eng, [Project("NEW_ID", "924 Magnolia Dr", door_number="924", is_parent=True)])
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [rec.record_id])
        self.assertEqual(rows[0].recognized_project_id, "NEW_ID")

    def test_orphaned_project_becomes_unmatched_when_no_replacement(self):
        # 先识别成 OLD_ID, 然后整个删掉(主数据表清空), 重识别后变为空/unmatched。
        eng = self._engine(
            [Project("OLD_ID", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        rec = make_record(sw_project_addr="924 Magnolia Dr", amount="100")
        rows = eng.auto_split(rec)
        self.assertEqual(rows[0].recognized_project_id, "OLD_ID")
        _swap_master(eng, [])  # 删掉所有标准项目
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [rec.record_id])
        self.assertEqual(rows[0].recognized_project_id, "")  # 不再指向已删的 OLD_ID

    def test_user_confirmed_orphaned_row_still_frozen(self):
        # state=user 的行即便指向已删项目也不重识别(用户手动确认优先级最高)。
        eng = self._engine(
            [Project("OLD_ID", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        rec = make_record(sw_project_addr="924 Magnolia Dr", amount="100")
        rows = eng.auto_split(rec)
        eng.set_recognized_project(rows[0].row_id, "924 Magnolia Dr")  # state=user
        _swap_master(eng, [])  # 删除所有标准项目
        changed = eng.rerecognize_unmatched()
        self.assertEqual(changed, [])  # 手动确认行不被重识别

    # ---- 供应商侧 ----

    def test_orphaned_vendor_rerecognizes_when_new_vendor_added(self):
        rec = make_record(payee="Home Depot")
        rec.derived = {
            "recognized_vendor_id": "V-OLD",  # 已被删
            "recognized_vendor_state": "confirmed",
            "recognized_vendor_name": "Old Depot",
        }
        # 重新加了能匹配的供应商(新 ID)
        resolver = VendorResolver(VendorIndex([Vendor("V-NEW", "Home Depot")]))
        valid_vids = {"V-NEW"}
        changed = rerecognize_unmatched_vendors([rec], resolver, valid_vendor_ids=valid_vids)
        self.assertEqual(changed, [rec])
        self.assertEqual(rec.derived["recognized_vendor_id"], "V-NEW")

    def test_orphaned_vendor_cleared_when_no_replacement(self):
        # 删除了供应商, 也没有替代 → 清空 vendor_id, state=unmatched。
        rec = make_record(payee="Home Depot")
        rec.derived = {
            "recognized_vendor_id": "V-OLD",
            "recognized_vendor_state": "confirmed",
            "recognized_vendor_name": "Old Depot",
        }
        resolver = VendorResolver(VendorIndex([]))  # 空供应商表
        valid_vids: set = set()
        changed = rerecognize_unmatched_vendors([rec], resolver, valid_vendor_ids=valid_vids)
        self.assertEqual(changed, [rec])
        self.assertEqual(rec.derived["recognized_vendor_id"], "")
        self.assertEqual(rec.derived["recognized_vendor_state"], "unmatched")


if __name__ == "__main__":
    unittest.main()
