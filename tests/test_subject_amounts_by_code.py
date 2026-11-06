"""大改造III C2 地基: subject_amounts_by_code(科目口径逐码预算/动态, 付款+指标+报告共用)。

owner 2026-06-12 bug② 修复后: 挂在父级(一/二级)的取数行也要计入(原被丢)。叶子码一律保留;
父级码仅在有 own 数据/预算时加入; 预算用 budget_leaf_codes 去重(段小计不双计)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.presenter import set_contract_match_context, subject_amounts_by_code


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


def _flat(engine, recs):
    out = []
    for rec in recs:
        for sr in engine.rows_by_record.get(rec.record_id, []) or engine.auto_split(rec):
            out.append((rec, sr))
    return out


class SubjectAmountsByCodeTest(unittest.TestCase):
    def test_leaf_codes_zero_when_no_data(self):
        idx = CostCodeIndex(
            [CostCodeEntry("01-11-0010", "钢筋"), CostCodeEntry("02-22-0020", "混凝土")]
        )
        out = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertEqual(set(out), {"01-11-0010", "02-22-0020"})
        row = out["01-11-0010"]
        self.assertEqual(row["budget"], 0)
        self.assertEqual(row["dynamic"], 0)
        self.assertFalse(row["has_budget"])
        self.assertEqual(row["desc"], "钢筋")

        blank = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={("*", "01-11-0010"): {"budget": ""}},
        )
        explicit_zero = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={("*", "01-11-0010"): {"budget": 0}},
        )
        self.assertFalse(blank["01-11-0010"]["has_budget"])
        self.assertTrue(explicit_zero["01-11-0010"]["has_budget"])

    def test_empty_parent_excluded(self):
        # 一级码 01-00-0000 有三级子但本身无 own 数据/预算 → 不灌空父级。
        idx = CostCodeIndex(
            [CostCodeEntry("01-00-0000", "总则"), CostCodeEntry("01-11-0010", "钢筋")]
        )
        out = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertNotIn("01-00-0000", out)
        self.assertIn("01-11-0010", out)

    def test_fee_category_attached(self):
        idx = CostCodeIndex([CostCodeEntry("01-11-0010", "Framing Labor")])
        out = subject_amounts_by_code(
            flat=[],
            cost_codes=idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertEqual(out["01-11-0010"]["fee_category"], "人工费")


class SubjectAmountsParentInclusionTest(unittest.TestCase):
    """bug② 修复: 挂在父级码的取数行计入 + 预算去重。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = CostCodeIndex(
            [
                CostCodeEntry("06-00-0000", "Wood", desc_zh="木作", level=1),
                CostCodeEntry("06-11-0000", "Rough Carpentry", desc_zh="粗木", level=2),
                CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            ]
        )
        self.eng = SplitEngine(_proj(), self.idx)

    def test_parent_with_data_now_included(self):
        # 流程识别在二级父级 06-11-0000 → 现在出现并带其 own 已发生(原被丢)。
        r = _rec(50, "100", "06-11-0000")
        out = subject_amounts_by_code(
            flat=_flat(self.eng, [r]),
            cost_codes=self.idx,
            contracts_by_row={},
            project_budgets_by_code={},
            budgets={},
        )
        self.assertIn("06-11-0000", out)
        self.assertEqual(out["06-11-0000"]["incurred"], 100.0)
        self.assertIn("06-00-0000", out)  # L1 仍显示下级动态成本
        self.assertEqual(out["06-00-0000"]["dynamic_display"], 100.0)
        # 零预算下 L1 动态 100 超支 100；L2/L3 不拥有超支列。
        self.assertEqual(out["06-00-0000"]["overrun_display"], 100.0)

    def test_parent_source_display_and_zero_are_separate_from_additive_contributions(self):
        from decimal import Decimal

        from business_api.financial_authority import calculate_p1_project_financial_facts

        for parent_budget in (600, 0):
            with self.subTest(parent_budget=parent_budget):
                r = _rec(51, "100", "06-11-0000")
                pbc = {"06-11-0000": [{"budget": str(parent_budget)}],
                       "06-11-0010": [{"budget": "400"}]}
                out = subject_amounts_by_code(
                    flat=_flat(self.eng, [r]), cost_codes=self.idx,
                    contracts_by_row={}, project_budgets_by_code=pbc, budgets={},
                )
                self.assertEqual(out["06-11-0000"]["budget"], parent_budget)
                self.assertEqual(out["06-11-0000"]["budget_display"], parent_budget)
                self.assertEqual(out["06-11-0000"]["incurred"], 100.0)
                self.assertEqual(out["06-11-0010"]["budget"], 400.0)
                # Scope displays overlap. Compare them to the same server facts,
                # whose separate own fields define the non-overlapping frontier.
                facts = calculate_p1_project_financial_facts(
                    budget_amount=Decimal(parent_budget),
                    budget_by_code={"06-11-0000": Decimal(parent_budget),
                                    "06-11-0010": Decimal(400)},
                    incurred_by_code={"06-11-0000": Decimal(100)}, paid_by_code={},
                )
                rows = {row["cost_code"]: row for row in facts.cost_codes}
                for code in pbc:
                    self.assertEqual(out[code]["budget_display"], rows[code]["budget_amount"])
                    self.assertTrue(rows[code]["has_source_budget"])
                self.assertEqual(rows["06-11-0000"]["own_budget_amount"], parent_budget)
                self.assertEqual(rows["06-11-0010"]["own_budget_amount"], 0.0)
                self.assertEqual(sum(row["own_budget_amount"] for row in rows.values()), parent_budget)

    def test_legacy_blank_pending_override_is_ignored_by_the_formula(self):
        r = _rec(52, "100", "06-11-0000")
        out = subject_amounts_by_code(
            flat=_flat(self.eng, [r]),
            cost_codes=self.idx,
            contracts_by_row={},
            project_budgets_by_code={"06-11-0000": [{"budget": "400"}]},
            budgets={},
            analysis_overrides={
                "cc-06-11-0000": {"subject_unincurred_dynamic_cost": ""}
            },
        )

        row = out["06-11-0000"]
        # ``unincurred``/``dynamic`` are non-overlapping project-total owner
        # values, while display fields are this L2 row's overlapping scope.
        self.assertEqual(row["unincurred"], 0.0)
        self.assertEqual(row["unincurred_display"], 300.0)
        self.assertEqual(row["dynamic"], 100.0)
        self.assertEqual(row["dynamic_display"], 400.0)


if __name__ == "__main__":
    unittest.main()
