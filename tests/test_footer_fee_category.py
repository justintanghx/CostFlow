"""费用类别视角合计只统计可直接归类的 own 预算/已发生，不发明待发生分配。

修前: build_footer_row 无 FEE_CATEGORY 分支 → 类别小计行(is_group, =Σ其明细)与明细行都被加进合计
→ 翻倍。修后: FEE_CATEGORY 跳过 is_group 类别行, Σ 明细 = 权威总额。
"""

import unittest

from business_api.financial_consistency import build_financial_contract
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services.cloud_financial_display import build_cloud_financial_display
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import GridRow, ViewMode, visible_columns
from costflow.views.presenter import build_footer_row, build_rows, set_contract_match_context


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


class FeeCategoryFooterTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 三个码: 0010=200(人工), 0020=150(材料), 0000=100(父级 own)。叶子合计 = 450。
        self.recs = [
            _rec(60, "200", "06-11-0010"),
            _rec(61, "150", "06-11-0020"),
            _rec(62, "100", "06-11-0000"),
        ]
        for r in self.recs:
            self.eng.auto_split(r)

    def _rows_and_footer(self, pbc=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.FEE_CATEGORY,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=pbc or {},
        )
        footer = build_footer_row(
            rows, visible_columns(ViewMode.FEE_CATEGORY), ViewMode.FEE_CATEGORY
        )
        return rows, footer

    def test_has_category_subtotal_and_leaf_rows(self):
        # 前置: 确实存在类别小计行(is_group)+ 明细叶子行, 否则测不到去重。
        rows, _ = self._rows_and_footer()
        self.assertTrue(any(r.is_group for r in rows))  # 类别小计行
        self.assertTrue(any(not r.is_group for r in rows))  # 明细叶子行

    def test_incurred_footer_not_doubled(self):
        _rows, footer = self._rows_and_footer()
        # 已发生合计 = Σ 明细 = 200+150+100 = 450(不是含类别小计的翻倍 900)。
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 450.0)

    def test_forecast_columns_are_blank_and_not_in_footer(self):
        _rows, footer = self._rows_and_footer()
        for field in (
            "fee_unincurred_dynamic_cost",
            "fee_dynamic_cost",
            "fee_budget_overrun",
            "fee_budget_surplus",
        ):
            self.assertEqual(footer.cells.get(field, ""), "")

    def test_footer_equals_sum_of_leaf_rows(self):
        # 通用守护: 合计 == Σ 明细叶子行(类别小计行不计)。
        rows, footer = self._rows_and_footer()
        leaf_sum = sum(
            _amt(r.cells.get("fee_incurred_dynamic_cost"))
            for r in rows
            if not r.is_group and r.row_id != "__totals__"
        )
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), leaf_sum)

    def test_budget_footer_deduped_and_not_doubled(self):
        # 段小计预算 600(下有明细 400+200)→ 明细去重后叶子预算 = 400+200+0 = 600;
        # 合计取明细 600, 不再加类别小计(否则 1200)。
        pbc = {
            "06-11-0000": [{"budget": "600"}],
            "06-11-0010": [{"budget": "400"}],
            "06-11-0020": [{"budget": "200"}],
        }
        _rows, footer = self._rows_and_footer(pbc)
        self.assertEqual(_amt(footer.cells["fee_budget_amount"]), 600.0)


class FeeCategoryFooterReconcileTest(unittest.TestCase):
    """费用类别保留 own 预算/已发生；待发生及派生值不做类别分配。"""

    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        # 已发生落**父级** 06-11-0000(100); 预算挂**叶子** 06-11-0010(400)。
        # 旧逻辑: 叶子待发生 own=400(那笔 100 没抵减)→ Σown=400 虚高。
        self.recs = [_rec(70, "100", "06-11-0000")]
        self.eng = SplitEngine(_proj(), self.idx)
        for r in self.recs:
            self.eng.auto_split(r)

    def _footer(self, budget_grand_total=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.FEE_CATEGORY,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code={"06-11-0010": [{"budget": "400"}]},
        )
        return build_footer_row(
            rows,
            visible_columns(ViewMode.FEE_CATEGORY),
            ViewMode.FEE_CATEGORY,
            budget_grand_total=budget_grand_total,
        )

    def test_footer_is_sum_of_per_code_rows(self):
        # owner 2026-06-24 大改造: 旧 G3/P1 唯一口径 + #10 锚定对账已退役。
        # 新铁律: 合计 = Σ 各码 own (本测试中: 父级 06-11-0000 own incurred=100, 叶子 06-11-0010
        # own budget=400 → 各 fee_* 列按 row.cells 自然 Σ)。父级 own 无 budget → 待发生显空白
        # (严格 > 规则), 故 Σ 不计入。预算列仍可锚定 Excel 合计 (求和身份证, 保留)。
        footer = self._footer()
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 100.0)
        self.assertEqual(_amt(footer.cells["fee_budget_amount"]), 400.0)
        self.assertEqual(footer.cells.get("fee_unincurred_dynamic_cost", ""), "")
        self.assertEqual(footer.cells.get("fee_dynamic_cost", ""), "")

    def test_budget_anchored_to_grand_total_keeps_excel_total(self):
        # 预算列仍锚 Excel 合计 (owner 第6条「求和身份证」保留)。其它 fee_* 列依 row 自然求和。
        footer = self._footer(budget_grand_total=1000.0)
        self.assertEqual(_amt(footer.cells["fee_budget_amount"]), 1000.0)
        self.assertEqual(footer.cells.get("fee_unincurred_dynamic_cost", ""), "")
        self.assertEqual(footer.cells.get("fee_dynamic_cost", ""), "")

    def test_l1_overrun_and_surplus_remain_separate(self):
        idx = CostCodeIndex(
            [
                CostCodeEntry("01-00-0000", "Framing Labor", level=1),
                CostCodeEntry("06-00-0000", "Framing Material", level=1),
            ]
        )
        recs = [
            _rec(71, "150", "01-00-0000"),
            _rec(72, "50", "06-00-0000"),
        ]
        engine = SplitEngine(_proj(), idx)
        for rec in recs:
            engine.auto_split(rec)
        rows = build_rows(
            recs,
            engine,
            idx,
            view_mode=ViewMode.FEE_CATEGORY,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code={
                "01-00-0000": [{"budget": "100"}],
                "06-00-0000": [{"budget": "100"}],
            },
            analysis_overrides={
                "cc-06-00-0000": {"subject_unincurred_dynamic_cost": "0"}
            },
        )
        footer = build_footer_row(
            rows,
            visible_columns(ViewMode.FEE_CATEGORY),
            ViewMode.FEE_CATEGORY,
        )

        self.assertEqual(footer.cells.get("fee_budget_overrun", ""), "")
        self.assertEqual(footer.cells.get("fee_budget_surplus", ""), "")


class FeeCategoryCloudFooterTest(unittest.TestCase):
    def test_cloud_footer_excludes_unallocated_forecast_columns(self):
        contract = build_financial_contract(
            [
                {
                    "project_id": "project",
                    "output_revision": 1,
                    "values": {
                        "summary_budget_amount": 40,
                        "summary_incurred_cost": 25,
                        "summary_pending_cost": 15,
                        "summary_dynamic_cost": 40,
                        "summary_budget_overrun": 0,
                        "summary_budget_surplus": 0,
                    },
                }
            ],
            scope_key="project",
        )
        row = GridRow(
            row_id="fee-labor-01-00-0000",
            record_id=-1,
            level=0,
            raw_cells={
                "fee_budget_amount": 40,
                "fee_incurred_dynamic_cost": 25,
                "fee_unincurred_dynamic_cost": 15,
                "fee_dynamic_cost": 40,
                "fee_budget_overrun": 0,
                "fee_budget_surplus": 0,
            },
        )

        display = build_cloud_financial_display(
            rows=[row],
            columns=visible_columns(ViewMode.FEE_CATEGORY),
            view_key="fee_category",
            scope_key="project",
            snapshot_revision="fee-category:r1",
            financial_contract=contract,
        )

        self.assertEqual(
            display.footer_raw_cells,
            {
                "fee_budget_amount": 40.0,
                "fee_incurred_dynamic_cost": 25.0,
            },
        )
        self.assertEqual(display.detail_amount_key, "fee_incurred_dynamic_cost")
        self.assertEqual(display.detail_amount_total, 25.0)


if __name__ == "__main__":
    unittest.main()
