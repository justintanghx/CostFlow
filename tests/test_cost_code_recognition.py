"""动态成本大改造 M1 — 识别Cost Code.

Recognition is stamped on 取数叶子 (L0 / L3) during ``auto_split`` against the
「科目释义」dictionary, and the 识别Cost Code column is surfaced as
"code␠Description" (live dict lookup) with yellow on unmatched (D3 keeps the
original code).
"""

import unittest

from costflow import ui_colors
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services.budget_recognition import recognize_split_cost_code
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows


def _cc_index():
    return CostCodeIndex(
        [
            CostCodeEntry("04-42-0010", "Framing", desc_zh="框架"),
            CostCodeEntry("26-05-0010", "Electrical Wiring", desc_zh="电气布线"),
        ]
    )


def _proj_index():
    return ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])


def _rec(rid, amount="100", **extra):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
    }
    raw.update(extra)
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


class RecognizeSplitCostCodeFnTest(unittest.TestCase):
    def test_code_first_confirmed(self):
        code, desc_zh, state = recognize_split_cost_code("04-42-0010", "", _cc_index())
        self.assertEqual(code, "04-42-0010")
        self.assertEqual(desc_zh, "框架")
        self.assertEqual(state, "confirmed")

    def test_code_first_accepts_combined_form(self):
        code, _desc, state = recognize_split_cost_code("04-42-0010 Framing", "", _cc_index())
        self.assertEqual(code, "04-42-0010")
        self.assertEqual(state, "confirmed")

    def test_fuzzy_on_detail_suggested(self):
        code, _desc, state = recognize_split_cost_code("", "framing labour for walls", _cc_index())
        self.assertEqual(code, "04-42-0010")
        self.assertEqual(state, "suggested")

    def test_unmatched(self):
        code, desc_zh, state = recognize_split_cost_code(
            "ZZ-99-9999", "totally unrelated xyz", _cc_index()
        )
        self.assertEqual(code, "")
        self.assertEqual(desc_zh, "")
        self.assertEqual(state, "unmatched")


class RecognizeCostCodeStampTest(unittest.TestCase):
    def test_level0_known_code_recognized(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(1, sw_cost_code="04-42-0010"))
        self.assertEqual(rows[0].level, 0)
        self.assertEqual(rows[0].recognized_cost_code, "04-42-0010")
        self.assertEqual(rows[0].recognized_cost_code_state, "confirmed")
        self.assertEqual(rows[0].recognized_cost_code_desc, "框架")

    def test_split_subject_leaves_each_recognized(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(2, sw_cost_code="04-42-0010 | 26-05-0010", amount="200"))
        leaves = {r.cost_code: r for r in rows if r.level == 3}
        self.assertEqual(leaves["04-42-0010"].recognized_cost_code, "04-42-0010")
        self.assertEqual(leaves["26-05-0010"].recognized_cost_code, "26-05-0010")
        self.assertTrue(all(r.recognized_cost_code_state == "confirmed" for r in leaves.values()))

    def test_unknown_code_unmatched(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(3, sw_cost_code="ZZ-99-9999"))
        self.assertEqual(rows[0].recognized_cost_code, "")
        self.assertEqual(rows[0].recognized_cost_code_state, "unmatched")


class RecognizedCostCodeColumnTest(unittest.TestCase):
    def test_cell_shows_combined_and_yellow_on_unmatched(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rec_known = _rec(10, sw_cost_code="04-42-0010")
        rec_unknown = _rec(11, sw_cost_code="ZZ-99-9999")
        eng.auto_split(rec_known)
        eng.auto_split(rec_unknown)
        rows = build_rows(
            [rec_known, rec_unknown],
            eng,
            _cc_index(),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(_proj_index()),
        )
        by_rid = {r.row_id: r for r in rows}
        # L0 row id is "<record_id>-L1"
        known = by_rid["10-L1"]
        self.assertEqual(known.cells["recognized_cost_code"], "04-42-0010 Framing")
        # D3: unmatched keeps the original Cost Code text + yellow
        unknown = by_rid["11-L1"]
        self.assertEqual(unknown.cells["recognized_cost_code"], "ZZ-99-9999")
        self.assertEqual(
            unknown.cell_backgrounds.get("recognized_cost_code"),
            ui_colors.RECOGNITION_UNMATCHED,
        )


if __name__ == "__main__":
    unittest.main()
