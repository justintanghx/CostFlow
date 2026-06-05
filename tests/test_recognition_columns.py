"""1C-2 Step 2: per-row project recognition stamped during auto_split, and the
识别项目名称/识别收款单位 columns surfaced (live master name + yellow)."""

import unittest

from costflow.cost_code import CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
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
    raw = {"sw_project_addr": addr, "amount": amount, **extra}
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw))


class RecognitionStampTest(unittest.TestCase):
    def test_level0_single_project_is_recognized(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rows = eng.auto_split(_rec(1, "924 Magnolia Dr"))
        self.assertEqual(rows[0].level, 0)
        self.assertEqual(rows[0].recognized_project_id, "S1")
        self.assertEqual(rows[0].recognized_project_state, "confirmed")

    def test_level2_rows_recognized_with_ambiguous_flagged(self):
        eng = SplitEngine(_index(), CostCodeIndex([]))
        rows = eng.auto_split(_rec(2, "924 Magnolia Dr | 9", amount="200"))
        l2 = {r.project_name: r for r in rows if r.level == 2}
        self.assertEqual(l2["924 Magnolia Dr"].recognized_project_id, "S1")
        self.assertEqual(l2["9"].recognized_project_state, "ambiguous")
        self.assertEqual(l2["9"].recognized_project_id, "")  # no single match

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
        rec = _rec(2, "924 Magnolia Dr | 9", amount="200", recognized_vendor_name="Acme Co")
        eng.auto_split(rec)
        rows = build_rows(
            [rec],
            eng,
            CostCodeIndex([]),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(renamed),  # CURRENT master
        )
        by_proj = {r.cells.get("project_name"): r for r in rows if r.level == 2}
        # rename followed via stored id S1
        self.assertEqual(
            by_proj["924 Magnolia Dr"].cells["recognized_project_name"],
            "924 Magnolia Drive RENAMED",
        )
        self.assertEqual(by_proj["924 Magnolia Dr"].cells["recognized_vendor_name"], "Acme Co")
        # ambiguous row → yellow + shows its raw token snapshot
        amb = by_proj["9"]
        self.assertEqual(amb.cell_backgrounds.get("recognized_project_name"), "#FFF59D")


if __name__ == "__main__":
    unittest.main()
