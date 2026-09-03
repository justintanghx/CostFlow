"""Guard L1/L2/L3 locks, legacy blank compatibility, and explicit numeric zero."""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context

_app = QApplication.instance() or QApplication([])


def _rec(rid, amount, code):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
        "sw_cost_code": code,
    }
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


def _amt(cell):
    return float((cell or "0").replace(",", ""))


class ClearedUnincurredNoRevertTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = CostCodeIndex(
            [
                CostCodeEntry("07-00-0000", "Thermal & Moisture", desc_zh="保温防潮", level=1),
                CostCodeEntry("07-24-0000", "EIFS", desc_zh="外墙抹灰系统", level=2),
                CostCodeEntry("07-24-0010", "EIFS Labor", desc_zh="抹灰人工", level=3),
            ]
        )
        self.proj = ProjectIndex(
            [Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        self.eng = SplitEngine(self.proj, self.idx)
        self.recs = [_rec(90, "300", "07-24-0010")]  # 花费记三级, 预算挂二级
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {"07-24-0000": [{"item": "EIFS", "budget": "1000"}]}

    def _headers(self, overrides=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(self.proj),
            project_budgets_by_code=self.pbc,
            analysis_overrides=overrides or {},
        )
        return {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}

    def test_default_computes_700_on_each_available_scope(self):
        headers = self._headers()
        l1 = headers["07-00-0000"]
        l2 = headers["07-24-0000"]
        self.assertEqual(_amt(l1.cells["subject_unincurred_dynamic_cost"]), 700.0)
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 700.0)
        self.assertIn("subject_unincurred_dynamic_cost", l1.editable_override)
        self.assertIn("subject_unincurred_dynamic_cost", l2.editable_override)
        self.assertIn("subject_incurred_dynamic_cost", l1.readonly_override)

    def test_legacy_blank_l1_override_is_ignored(self):
        ov = {"cc-07-00-0000": {"subject_unincurred_dynamic_cost": ""}}
        h = self._headers(ov)
        self.assertEqual(_amt(h["07-00-0000"].cells["subject_unincurred_dynamic_cost"]), 700.0)
        self.assertEqual(_amt(h["07-00-0000"].cells["subject_dynamic_cost"]), 1000.0)

    def test_explicit_l1_zero_is_honored(self):
        ov = {"cc-07-00-0000": {"subject_unincurred_dynamic_cost": "0"}}
        l1 = self._headers(ov)["07-00-0000"]
        self.assertEqual(_amt(l1.cells["subject_unincurred_dynamic_cost"]), 0.0)
        self.assertEqual(_amt(l1.cells["subject_dynamic_cost"]), 300.0)

    def test_l2_pending_lock_cascades_to_unlocked_l1_while_incurred_is_ignored(self):
        ov = {
            "cc-07-24-0000": {"subject_unincurred_dynamic_cost": "250"},
            "cc-07-00-0000": {"subject_incurred_dynamic_cost": "999"},
        }
        headers = self._headers(ov)
        self.assertEqual(
            _amt(headers["07-24-0000"].cells["subject_unincurred_dynamic_cost"]),
            250.0,
        )
        self.assertEqual(_amt(headers["07-00-0000"].cells["subject_incurred_dynamic_cost"]), 300.0)
        self.assertEqual(_amt(headers["07-00-0000"].cells["subject_unincurred_dynamic_cost"]), 250.0)


if __name__ == "__main__":
    unittest.main()
