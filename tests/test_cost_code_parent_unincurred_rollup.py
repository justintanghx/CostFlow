"""科目视角财务契约：层级金额不得泄漏到流程/拆分明细行。"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import build_footer_row, build_rows, set_contract_match_context

_app = QApplication.instance() or QApplication([])


def _cc_index():
    return CostCodeIndex(
        [
            CostCodeEntry("06-00-0000", "Wood", desc_zh="木作", level=1),
            CostCodeEntry("06-11-0000", "Rough Carpentry", desc_zh="粗木", level=2),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry("06-11-0020", "Framing Material", desc_zh="框架材料", level=3),
        ]
    )


def _proj():
    return ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])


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


class ParentUnincurredRollupTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())  # 无合同 → 已发生 = 无合同叶子拆分
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 两叶子: 06-11-0010 流程 100 / 预算 1000; 06-11-0020 流程 50 / 预算 500。预算挂叶子, 父级无 own 预算。
        self.recs = [_rec(80, "100", "06-11-0010"), _rec(81, "50", "06-11-0020")]
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {
            "06-11-0010": [{"item": "L", "budget": "1000"}],
            "06-11-0020": [{"item": "M", "budget": "500"}],
        }

    def _rows(self):
        return build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=self.pbc,
        )

    def _headers(self):
        return {r.raw_cells.get("cc_code"): r for r in self._rows() if r.is_group}

    def test_leaf_pending_and_dynamic_use_leaf_scope(self):
        by = self._headers()
        self.assertEqual(_amt(by["06-11-0010"].cells["subject_incurred_dynamic_cost"]), 100.0)
        self.assertEqual(_amt(by["06-11-0010"].cells["subject_unincurred_dynamic_cost"]), 900.0)
        self.assertEqual(_amt(by["06-11-0010"].cells["subject_dynamic_cost"]), 1000.0)
        self.assertEqual(_amt(by["06-11-0020"].cells["subject_unincurred_dynamic_cost"]), 450.0)
        self.assertEqual(_amt(by["06-11-0020"].cells["subject_dynamic_cost"]), 500.0)

    def test_l2_parent_displays_its_complete_scope(self):
        l2 = self._headers()["06-11-0000"]
        self.assertEqual(_amt(l2.cells["subject_incurred_dynamic_cost"]), 150.0)
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 1350.0)
        self.assertEqual(_amt(l2.cells["subject_dynamic_cost"]), 1500.0)

    def test_l1_pending_defaults_to_budget_minus_incurred(self):
        l1 = self._headers()["06-00-0000"]
        self.assertEqual(_amt(l1.cells["subject_unincurred_dynamic_cost"]), 1350.0)
        self.assertEqual(_amt(l1.cells["subject_dynamic_cost"]), 1500.0)

    def test_footer_still_sums_own_no_double_count(self):
        # 合计行仍按各码 own 求和(=Σ叶子), 不因父级 rolled 显示而把 L1/L2/L3 重复相加。
        footer = build_footer_row(
            self._rows(), visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE
        )
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 150.0)
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 1350.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 1500.0)

    def test_flow_and_split_detail_rows_do_not_repeat_forecast_or_variance(self):
        details = [row for row in self._rows() if not row.is_group]
        self.assertTrue(details)
        for row in details:
            self.assertEqual(row.cells.get("subject_unincurred_dynamic_cost", ""), "")
            self.assertEqual(row.cells.get("subject_budget_overrun", ""), "")
            self.assertEqual(row.cells.get("subject_budget_surplus", ""), "")


class ParentBudgetChildIncurredTest(unittest.TestCase):
    """owner 2026-06-26 (560 报障 Bug1+3): 预算直接写在父级行(二级)时, 待发生**直接在二级行算**
    (= 二级 rolled 预算 − rolled 已发生)。三级仍计算自己的完整范围；本场景没有三级预算，
    所以三级待发生为数值 0 并按零值显示规则渲染为空。本场景: 预算挂二级 07-24-0000
    (1000), 花费记三级 07-24-0010 (300) → 二级 待发生 = 1000 − 300 = 700(Bug1 修复, 旧叶子模型错为 0);
    一级完整范围待发生 = 700; 三级待发生 = 0（显示为空）。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = CostCodeIndex(
            [
                CostCodeEntry("07-00-0000", "Thermal & Moisture", desc_zh="保温防潮", level=1),
                CostCodeEntry("07-24-0000", "EIFS", desc_zh="外墙抹灰系统", level=2),
                CostCodeEntry("07-24-0010", "EIFS Labor", desc_zh="抹灰人工", level=3),
            ]
        )
        self.eng = SplitEngine(_proj(), self.idx)
        self.recs = [_rec(90, "300", "07-24-0010")]  # 花费记在子级 L3
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {"07-24-0000": [{"item": "EIFS", "budget": "1000"}]}  # 预算挂父级 L2

    def _headers(self):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=self.pbc,
        )
        return {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}

    def test_child_leaf_three_cols_blank(self):
        # 三级完整范围待发生为 0，按零值显示规则渲染为空；动态仍为已发生 + 0。
        leaf = self._headers()["07-24-0010"]
        self.assertEqual(_amt(leaf.cells["subject_incurred_dynamic_cost"]), 300.0)
        self.assertEqual(leaf.cells["subject_unincurred_dynamic_cost"], "")
        self.assertEqual(_amt(leaf.cells["subject_dynamic_cost"]), 300.0)

    def test_parent_budget_creates_l2_scope_pending(self):
        l2 = self._headers()["07-24-0000"]
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 700.0)
        self.assertEqual(_amt(l2.cells["subject_incurred_dynamic_cost"]), 300.0)
        self.assertEqual(_amt(l2.cells["subject_dynamic_cost"]), 1000.0)

    def test_l1_unincurred_uses_rolled_budget_and_incurred(self):
        l1 = self._headers()["07-00-0000"]
        self.assertEqual(_amt(l1.cells["subject_unincurred_dynamic_cost"]), 700.0)

    def test_zero_pending_is_numeric_but_renders_blank(self):
        self.pbc = {"07-24-0000": [{"item": "EIFS", "budget": "300"}]}
        l1 = self._headers()["07-00-0000"]

        self.assertEqual(l1.cells["subject_unincurred_dynamic_cost"], "")
        self.assertEqual(
            l1.raw_cells["__footer_own"]["subject_unincurred_dynamic_cost"],
            0.0,
        )


class SharedBudgetEnvelopeRegressionTest(unittest.TestCase):
    """A repeated hierarchy subtotal is one budget envelope, never three."""

    def test_direct_parent_costs_consume_the_same_two_thousand_budget(self):
        set_contract_match_context({}, set())
        idx = CostCodeIndex(
            [
                CostCodeEntry("01-00-0000", "General", level=1),
                CostCodeEntry("01-10-0000", "General Requirements", level=2),
                CostCodeEntry("01-10-0010", "Site Labor", level=3),
            ]
        )
        engine = SplitEngine(_proj(), idx)
        records = [
            _rec(101, "1200", "01-10-0010"),
            _rec(102, "300", "01-10-0000"),
            _rec(103, "400", "01-00-0000"),
        ]
        for record in records:
            engine.auto_split(record)

        rows = build_rows(
            records,
            engine,
            idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj()),
            # These are imported hierarchy subtotals of the same envelope.
            # budget_leaf_codes keeps the deepest declaration once, then rolls
            # that 2,000 back up for each scope display.
            project_budgets_by_code={
                "01-00-0000": [{"budget": "2000"}],
                "01-10-0000": [{"budget": "2000"}],
                "01-10-0010": [{"budget": "2000"}],
            },
        )
        headers = {row.raw_cells.get("cc_code"): row for row in rows if row.is_group}

        expected = {
            "01-10-0010": (1200.0, 800.0, 2000.0),
            "01-10-0000": (1500.0, 500.0, 2000.0),
            "01-00-0000": (1900.0, 100.0, 2000.0),
        }
        for code, (incurred, pending, dynamic) in expected.items():
            self.assertEqual(
                _amt(headers[code].cells["subject_incurred_dynamic_cost"]), incurred
            )
            self.assertEqual(
                _amt(headers[code].cells["subject_unincurred_dynamic_cost"]), pending
            )
            self.assertEqual(_amt(headers[code].cells["subject_dynamic_cost"]), dynamic)

        footer = build_footer_row(
            rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE
        )
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 1900.0)
        self.assertEqual(_amt(footer.cells["subject_unincurred_dynamic_cost"]), 100.0)
        self.assertEqual(_amt(footer.cells["subject_dynamic_cost"]), 2000.0)
        self.assertEqual(_amt(footer.cells["subject_budget_overrun"]), 0.0)


if __name__ == "__main__":
    unittest.main()
