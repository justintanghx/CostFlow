"""1C-2 Step 2: per-row project recognition stamped during auto_split, and the
识别项目名称/识别供应商名称 columns surfaced (live master name + yellow)."""

import os
import tempfile
import unittest

from costflow import ui_colors
from costflow.cost_code import CostCodeIndex
from costflow.db import Database, FlowTransactionDAO, SettingsDAO
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services import business_api_read_models as read_models
from costflow.services.split_cache import compute_source_revision
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows


def _index():
    return ProjectIndex(
        [
            Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True),
            Project("S2", "9 Oak Avenue", door_number="9", is_parent=True),
            Project("S3", "9 Oak Street", door_number="9", is_parent=True),  # same door# → 多义
        ]
    )


def _rec(rid, addr, amount="100", **extra):
    # recognized_* live in Record.derived (loader lifts them there), not effective.
    derived = {k: v for k, v in extra.items() if k.startswith("recognized_")}
    # 默认「计入动态」(Speed Lark + Approved), 这些用例测聚合而非动态过滤; 需要时可经 extra 覆盖。
    raw = {
        "sw_project_addr": addr,
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
    }
    raw.update({k: v for k, v in extra.items() if not k.startswith("recognized_")})
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived=derived)


class RecognitionStampTest(unittest.TestCase):
    def test_level0_single_project_is_recognized(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rows = eng.auto_split(_rec(1, "924 Magnolia Dr"))
        self.assertEqual(rows[0].level, 0)
        self.assertEqual(rows[0].recognized_project_id, "S1")
        self.assertEqual(rows[0].recognized_project_state, "confirmed")

    def test_split_subject_rows_recognized_with_ambiguous_flagged(self):
        # 两层: 拆分科目行(L3叶子)各带自身项目识别。
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rows = eng.auto_split(_rec(2, "924 Magnolia Dr | 9", amount="200"))
        leaves = {r.project_name: r for r in rows if r.level == 3}
        self.assertEqual(leaves["924 Magnolia Dr"].recognized_project_id, "S1")
        self.assertEqual(leaves["9"].recognized_project_state, "ambiguous")
        self.assertEqual(leaves["9"].recognized_project_id, "")  # no single match

    def test_level1_aggregate_not_recognized(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rows = eng.auto_split(_rec(3, "924 Magnolia Dr | 9", amount="200"))
        l1 = next(r for r in rows if r.level == 1)
        self.assertEqual(l1.recognized_project_id, "")


class RecognitionColumnsTest(unittest.TestCase):
    def test_display_uses_live_master_name_and_yellow(self):
        # master S1 has been RENAMED; the row stores the frozen id, so the
        # 识别项目名称 column must show the CURRENT master name (rename follows).
        renamed = ProjectIndex(
            [
                Project("S1", "924 Magnolia Drive RENAMED", door_number="924", is_parent=True),
                Project("S2", "9 Oak Avenue", door_number="9", is_parent=True),
                Project("S3", "9 Oak Street", door_number="9", is_parent=True),
            ]
        )
        eng = SplitEngine(_index(), CostCodeIndex([]))  # recognised against ORIGINAL names
        rec = _rec(2, "924 Magnolia Dr | 9", amount="200", recognized_vendor_name="Acme Co",
                   recognized_vendor_id="vendor-1", recognized_vendor_state="confirmed")
        eng.auto_split(rec)
        rows = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(renamed),  # CURRENT master
        )
        leaves = [r for r in rows if r.level == 3]
        self.assertEqual(len(leaves), 2)
        by_project_id = {r.raw_cells.get("recognized_project_id"): r for r in leaves}
        # Recognition/splitting must not replace the source project's full text.
        for row in leaves:
            self.assertEqual(row.cells["project_name"], "924 Magnolia Dr | 9")
        # rename followed via stored id S1
        self.assertEqual(
            by_project_id["S1"].cells["recognized_project_name"],
            "924 Magnolia Drive RENAMED",
        )
        self.assertEqual(by_project_id["S1"].cells["recognized_vendor_name"], "Acme Co")
        # ambiguous row → yellow + shows its raw token snapshot
        amb = by_project_id[""]
        self.assertEqual(amb.cell_backgrounds.get("recognized_project_name"), "#FFF59D")

    def test_vendor_identity_cache_and_manual_name_have_distinct_authority(self):
        for identity, state, name, expected, color in (
            ("vendor-1", "confirmed", "Acme Co", "Acme Co", None),
            ("", "confirmed", "Stale cached name", "Original payee", ui_colors.RECOGNITION_UNMATCHED),
            ("", "user", "User choice", "User choice", ui_colors.USER_MODIFIED),
        ):
            with self.subTest(identity=identity, state=state):
                eng = SplitEngine(_index(), CostCodeIndex([]))
                rec = _rec(8, "924 Magnolia Dr", payee="Original payee",
                           recognized_vendor_id=identity, recognized_vendor_state=state,
                           recognized_vendor_name=name)
                eng.auto_split(rec)
                before = (dict(rec.raw), dict(rec.effective), dict(rec.derived))
                rows = build_rows([rec], eng, CostCodeIndex([]), view_mode=ViewMode.FLOW,
                                  project_resolver=ProjectResolver(_index()))
                row = next(row for row in rows if not row.is_group)
                self.assertEqual(row.cells["recognized_vendor_name"], expected)
                self.assertEqual(row.cell_backgrounds.get("recognized_vendor_name"), color)
                self.assertEqual((rec.raw, rec.effective, rec.derived), before)


class L1RecognizedCellTest(unittest.TestCase):
    """C1: 一级行(L1)识别项目名称格 = 各二级子行识别名的 | 合成(供显示 + 多选编辑器预勾)。"""

    def test_level1_cell_joins_children_recognized_names(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(20, "924 Magnolia Dr | 9 Oak Avenue", amount="200")
        eng.auto_split(rec)
        rows = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(_index()),
        )
        l1 = next(r for r in rows if r.level == 1)
        # 两个子行唯一命中 → 一级行识别格显示二者的 | 合成(不再是空)
        self.assertEqual(l1.cells["recognized_project_name"], "924 Magnolia Dr | 9 Oak Avenue")

        cost_rows = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_index()),
        )
        cost_l1 = next(r for r in cost_rows if r.level == 1)
        self.assertEqual(
            cost_l1.cells["recognized_project_name"],
            "924 Magnolia Dr | 9 Oak Avenue",
        )

    def test_level1_cell_purple_when_all_children_user_confirmed(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(21, "924 Magnolia Dr | 9 Oak Avenue", amount="200")
        rows = eng.auto_split(rec)
        for r in rows:
            if r.level == 3:
                eng.set_recognized_project(r.row_id, r.project_name)  # 人工确认 → state=user
        out = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(_index()),
        )
        l1 = next(r for r in out if r.level == 1)
        # 所有子行都被用户确认 → 一级行识别格上紫色
        self.assertEqual(
            l1.cell_backgrounds.get("recognized_project_name"),
            ui_colors.USER_MODIFIED,
        )

    def test_level3_cell_echoes_parent_project_recognition(self):
        # 拆分科目行(L3)识别格回显父拆分项目行的识别名(否则用户看到一片空白)。
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(22, "924 Magnolia Dr | 9 Oak Avenue", amount="200")
        eng.auto_split(rec)  # → 流程行→拆分项目行(S1/S2)→各1条拆分科目行
        rows = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(_index()),
        )
        l3s = [r for r in rows if r.level == 3]
        self.assertEqual(len(l3s), 2)
        self.assertEqual(
            {r.cells.get("recognized_project_name") for r in l3s},
            {"924 Magnolia Dr", "9 Oak Avenue"},  # 回显父项目识别名, 非空
        )


def _leaves(rows):
    """取数叶子 = 无子行的行(拆分科目行L3 / 叶子拆分项目行L2 / 无需拆分行L0)。"""
    parents = {r.parent_row_id for r in rows if r.parent_row_id}
    return [r for r in rows if r.row_id not in parents]


class ApplyRecognizedProjectsL0Test(unittest.TestCase):
    """C6: 双击无需拆分行(L0)识别项目名称多选 → 嵌套(流程行→拆分项目行→拆分科目行)。"""

    def test_l0_single_pick_just_recognizes(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(30, "924 Magnolia Dr", amount="200")
        rows = eng.auto_split(rec)
        l0 = rows[0]
        self.assertEqual(l0.level, 0)
        eng.apply_recognized_projects(l0.row_id, ["9 Oak Avenue"], record=rec)
        self.assertEqual(l0.level, 0)  # 仍是无需拆分行
        self.assertEqual(l0.recognized_project_id, "S2")
        self.assertEqual(l0.recognized_project_state, "user")

    def test_l0_multi_pick_splits_into_flat_with_red(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(31, "924 Magnolia Dr", amount="200", sw_cost_code="01-00")
        eng.auto_split(rec)
        eng.apply_recognized_projects("31-L1", ["924 Magnolia Dr", "9 Oak Avenue"], record=rec)
        rows = eng.rows_by_record[31]
        l1 = next(r for r in rows if r.level == 1)
        leaves = _leaves(rows)  # 两层: 流程行 + 平铺拆分科目行(L3)
        self.assertEqual(len(leaves), 2)
        self.assertEqual(l1.split_amount, 200.0)
        self.assertTrue(all(r.split_amount == 100.0 for r in leaves))  # 200 平均分
        self.assertTrue(all(r.split_basis == "平均拆分" for r in leaves))
        self.assertTrue(all("amount_assumed_average" in r.warning_flags for r in leaves))
        self.assertTrue(all(r.cost_code == "01-00" for r in leaves))  # 共享码在科目行
        self.assertEqual({r.recognized_project_id for r in leaves}, {"S1", "S2"})
        self.assertTrue(all(r.recognized_project_state == "user" for r in leaves))

    def test_l0_multi_pick_accepts_dropdown_id_name_format(self):
        # 下拉选项是 "ID␠␠Name"，也要能解析到对应 id，且 project_name 显示干净名。
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(32, "924 Magnolia Dr", amount="100")
        eng.auto_split(rec)
        eng.apply_recognized_projects(
            "32-L1", ["S1  924 Magnolia Dr", "S2  9 Oak Avenue"], record=rec
        )
        leaves = [r for r in eng.rows_by_record[32] if r.level == 3]
        self.assertEqual({r.recognized_project_id for r in leaves}, {"S1", "S2"})
        self.assertEqual({r.project_name for r in leaves}, {"924 Magnolia Dr", "9 Oak Avenue"})


class ApplyRecognizedProjectsL1Test(unittest.TestCase):
    """C6: 流程行(L1)多选重构 — owner 金额矩阵(方案甲嵌套, 叶子=拆分科目行)。"""

    def test_l1_single_pick_collapses_to_l0(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(40, "924 Magnolia Dr | 9 Oak Avenue", amount="200")
        eng.auto_split(rec)
        eng.apply_recognized_projects("40-L1", ["924 Magnolia Dr"], record=rec)
        rows = eng.rows_by_record[40]
        self.assertEqual(len(rows), 1)
        l0 = rows[0]
        self.assertEqual(l0.level, 0)
        self.assertEqual(l0.split_amount, 200.0)  # = 流程金额
        self.assertEqual(l0.split_basis, "")  # 无需拆分行不标依据
        self.assertEqual(l0.recognized_project_id, "S1")
        self.assertEqual(l0.recognized_project_state, "user")

    def test_l1_remove_project_reequal_splits_with_red(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(
            41,
            "924 Magnolia Dr | 9 Oak Avenue | 9 Oak Street",
            amount="600",
            flow_split_amount="100|200|300",
        )
        eng.auto_split(rec)
        # 原为分析计算(按流程拆分金额) — 叶子=拆分科目行。
        self.assertTrue(
            all(r.split_basis == "分析计算拆分" for r in _leaves(eng.rows_by_record[41]))
        )
        eng.apply_recognized_projects("41-L1", ["924 Magnolia Dr", "9 Oak Avenue"], record=rec)
        rows = eng.rows_by_record[41]
        leaves = _leaves(rows)
        self.assertEqual(len(leaves), 2)
        self.assertEqual(sorted(r.split_amount for r in leaves), [300.0, 300.0])  # 600 重新平均
        self.assertTrue(all(r.split_basis == "平均拆分" for r in leaves))
        self.assertTrue(all("amount_assumed_average" in r.warning_flags for r in leaves))

    def test_l1_add_project_was_calc_keeps_and_zeros_new(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(42, "924 Magnolia Dr | 9 Oak Avenue", amount="300", flow_split_amount="100|200")
        eng.auto_split(rec)
        eng.apply_recognized_projects(
            "42-L1", ["924 Magnolia Dr", "9 Oak Avenue", "9 Oak Street"], record=rec
        )
        rows = eng.rows_by_record[42]
        by_pid = {r.recognized_project_id: r for r in _leaves(rows)}
        self.assertEqual(by_pid["S1"].split_amount, 100.0)  # 保留
        self.assertEqual(by_pid["S2"].split_amount, 200.0)  # 保留
        self.assertEqual(by_pid["S3"].split_amount, 0.0)  # 新增=0
        l1 = next(r for r in rows if r.level == 1)
        self.assertEqual(l1.split_amount, 300.0)  # 100+200+0
        # 新增项目的拆分科目行标红待填。
        self.assertIn("amount_needs_user", by_pid["S3"].warning_flags)

    def test_l1_add_project_was_average_reequal_splits_all(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(43, "924 Magnolia Dr | 9 Oak Avenue", amount="200")  # 无流程拆分→平均
        eng.auto_split(rec)
        self.assertTrue(all(r.split_basis == "平均拆分" for r in _leaves(eng.rows_by_record[43])))
        eng.apply_recognized_projects(
            "43-L1", ["924 Magnolia Dr", "9 Oak Avenue", "9 Oak Street"], record=rec
        )
        rows = eng.rows_by_record[43]
        leaves = _leaves(rows)
        self.assertEqual(len(leaves), 3)
        self.assertEqual(sorted(r.split_amount for r in leaves), [66.66, 66.67, 66.67])  # 200/3
        self.assertTrue(all(r.split_basis == "平均拆分" for r in leaves))


class ResetRecordTest(unittest.TestCase):
    """C7: 返回初始 — 把一条流程的拆分重置为系统自动拆分。"""

    def test_reset_record_to_auto_after_manual_restructure(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(50, "924 Magnolia Dr", amount="200")
        eng.auto_split(rec)
        eng.apply_recognized_projects("50-L1", ["924 Magnolia Dr", "9 Oak Avenue"], record=rec)
        self.assertEqual(len([r for r in eng.rows_by_record[50] if r.level == 3]), 2)
        eng.reset_record_to_auto(rec)
        rows = eng.rows_by_record[50]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level, 0)  # 回到无需拆分行
        self.assertFalse(rows[0].is_user_modified)  # 自动行，非用户行


class CostSummaryByRecognitionTest(unittest.TestCase):
    def test_summary_aggregates_by_recognized_id_with_live_name_and_unmatched_bucket(self):
        eng = SplitEngine(
            ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)]),
            CostCodeIndex([]),
        )
        r1 = _rec(10, "924 Magnolia Dr", amount="100")
        r2 = _rec(11, "99999 Nowhere Rd", amount="50")  # unmatched
        eng.auto_split(r1)
        eng.auto_split(r2)
        renamed = ProjectResolver(
            ProjectIndex(
                [
                    Project("S1", "924 Magnolia RENAMED", door_number="924", is_parent=True),
                    Project("S9", "Empty Project No Flow", door_number="999", is_parent=True),
                ]
            )
        )
        rows = build_rows(
            [r1, r2],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.COST_SUMMARY,
            project_resolver=renamed,
        )
        by_name = {r.cells.get("summary_project_name"): r for r in rows}
        # bucket label follows the live master rename; amount aggregated under it
        self.assertIn("924 Magnolia RENAMED", by_name)
        self.assertIn("100", by_name["924 Magnolia RENAMED"].cells.get("summary_incurred_cost", ""))
        # 两层: 未匹配行按字面识别名各成一行(无"未识别/空"合并桶)。
        self.assertIn("99999 Nowhere Rd", by_name)
        self.assertIn("50", by_name["99999 Nowhere Rd"].cells.get("summary_incurred_cost", ""))
        # #7: a standard project with no flow is hidden (0-amount empty)
        self.assertNotIn("Empty Project No Flow", by_name)

    def test_summary_climbs_l3_leaf_to_parent_project(self):
        # 方案甲(C5): 取数叶子=拆分科目行(L3,无项目识别)→爬到父拆分项目行(L2)按其识别归桶。
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rec = _rec(60, "924 Magnolia Dr | 9 Oak Avenue", amount="200")
        eng.auto_split(rec)  # → L1 → L2(924)→L3, L2(9 Oak Ave)→L3; 平均分 100/100
        rows = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.COST_SUMMARY,
            project_resolver=ProjectResolver(_index()),
        )
        by_name = {r.cells.get("summary_project_name"): r for r in rows}
        # 若没爬升, L3 识别为空 → 全进「未识别/空」; 爬升后应按 S1/S2 分桶。
        self.assertIn("924 Magnolia Dr", by_name)
        self.assertIn("9 Oak Avenue", by_name)
        self.assertIn("100", by_name["924 Magnolia Dr"].cells.get("summary_incurred_cost", ""))
        self.assertIn("100", by_name["9 Oak Avenue"].cells.get("summary_incurred_cost", ""))


class RecognitionFreezeTest(unittest.TestCase):
    def test_edit_project_name_re_recognizes_only_that_row(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rows = eng.auto_split(_rec(5, "924 Magnolia Dr | 9", amount="200"))
        leaves = {r.project_name: r for r in rows if r.level == 3}
        target, sibling = leaves["9"], leaves["924 Magnolia Dr"]
        self.assertEqual(target.recognized_project_state, "ambiguous")
        # user fixes the ambiguous row's project name → only that row re-recognises
        eng.on_cell_changed(target.row_id, "project_name", "9", "924 Magnolia Dr")
        self.assertEqual(target.recognized_project_id, "S1")
        self.assertEqual(target.recognized_project_state, "confirmed")
        self.assertEqual(sibling.recognized_project_id, "S1")  # untouched


class SplitRevisionFreezeTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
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

    def test_master_data_change_does_not_change_split_revision(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [{"record_key": "k1", "source_key": "speed_lark", "source_row": 1, "amount": 10}],
        )
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
            "VALUES('local','S1','Old Name','1','1')"
        )
        rev1 = compute_source_revision(self.db, "SQLite:flow_transactions")
        # rename a master project (bumps its updated_at) → split revision must NOT change
        self.db.execute(
            "UPDATE cloud_project_master SET project_name='New Name', updated_at='999' WHERE project_id='S1'"
        )
        rev2 = compute_source_revision(self.db, "SQLite:flow_transactions")
        self.assertEqual(rev1, rev2)
        self.assertTrue(rev1)


if __name__ == "__main__":
    unittest.main()
