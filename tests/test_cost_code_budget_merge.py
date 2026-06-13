"""科目视角重做 Step 2(owner 2026-06-13): 严格「一行一码一预算一动态」+ Q1 预算列聚合。

owner: 预算/动态是该码一个值, 纵向合并跨该码的多行流程显示。逐条预算明细**不再进表身**,
改右键弹窗(全部明细存到小计行 ``raw_cells["__budget_detail"]``, 见 budget_detail_dialog)。
合计行不受影响(仍按小计行 own 求和)。

Q1 小计行预算列聚合规则:
  * 预算金额 = Σ 计入行金额;
  * 工程量   = 各计入行单位一致(且都非空)才求和, 否则留空;
  * 单位     = 一致时的公共单位, 否则留空;
  * 单价     = 预算金额 ÷ 工程量合计(派生, 仅工程量可加时), 绝不相加各行单价;
  * 清单项/说明/备注 = 单条透传, 多条留空(详情走右键弹窗)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import (
    _build_cost_code_view,
    build_footer_row,
    build_rows,
    set_contract_match_context,
)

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


def _single_header(code, pbc_rows, level=3):
    """直接构科目视角(无流程), 取该码小计行——用于纯 Q1 聚合断言。"""
    idx = CostCodeIndex([CostCodeEntry(code, "X", desc_zh="x", level=level)])
    rows = _build_cost_code_view([], idx, {}, {}, {}, project_budgets_by_code={code: pbc_rows})
    return next(r for r in rows if r.row_id == f"cc-{code}")


class StrictOneRowPerCodeTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = _cc_index()
        self.eng = SplitEngine(_proj(), self.idx)
        # 06-11-0010 两条流程 + 两条预算(40000 / 80000); 06-11-0020 单条预算。
        self.recs = [_rec(80, "200", "06-11-0010"), _rec(81, "150", "06-11-0010")]
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {
            "06-11-0010": [
                {"item": "1F", "budget": "40000"},
                {"item": "2F", "budget": "80000"},
            ],
            "06-11-0020": [{"item": "Mat", "budget": "50000"}],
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

    def test_no_inline_budget_detail_rows(self):
        # Step 2: 表里不再有任何「预算明细」开关行 / 逐行明细行。
        ids = [r.row_id for r in self._rows()]
        self.assertFalse([i for i in ids if "-bgtoggle" in i or "-bg-" in i])
        # 每个字典码恰好一条小计行(含无预算/无流程的父级码也各出一行, 不重复)。
        headers = [i for i in ids if i.startswith("cc-") and "-bg" not in i]
        self.assertEqual(
            sorted(headers),
            ["cc-06-00-0000", "cc-06-11-0000", "cc-06-11-0010", "cc-06-11-0020"],
        )
        self.assertEqual(headers.count("cc-06-11-0010"), 1)
        self.assertEqual(headers.count("cc-06-11-0020"), 1)

    def test_budget_detail_stashed_on_header_for_popup(self):
        hdr = next(r for r in self._rows() if r.row_id == "cc-06-11-0010")
        detail = hdr.raw_cells.get("__budget_detail")
        self.assertEqual(len(detail), 2)
        self.assertEqual(detail[0].get("item"), "1F")
        self.assertEqual(detail[1].get("item"), "2F")

    def test_budget_merged_across_header_and_flow(self):
        # Task #45(owner 2026-06-13 定案): 预算各列与该码整块竖向合并、垂直居中(一行一码),
        # 故小计行 + 流程明细行 bg_* 同走 span bgcc-{code}。
        rows = self._rows()
        by_id = {r.row_id: r for r in rows}
        hdr = by_id["cc-06-11-0010"]
        self.assertEqual(hdr.span_overrides.get("bg_amount"), "bgcc-06-11-0010")
        flows = [r for r in rows if r.record_id >= 0 and r.raw_cells.get("cc_code") == "06-11-0010"]
        self.assertTrue(flows)
        for f in flows:
            self.assertEqual(f.span_overrides.get("bg_amount"), "bgcc-06-11-0010")

    def test_footer_not_polluted_by_detail(self):
        # 合计仍按小计行 own 预算去重求和: 06-11-0010=120000 + 06-11-0020=50000 = 170000。
        footer = build_footer_row(
            self._rows(), visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE
        )
        self.assertEqual(_amt(footer.cells["bg_amount"]), 170000.0)


class BudgetColumnAggregationQ1Test(unittest.TestCase):
    def test_single_budget_passthrough(self):
        hdr = _single_header(
            "07-10-0010",
            [
                {
                    "item": "Mat",
                    "description": "屋面",
                    "quantity": "5",
                    "unit": "LS",
                    "unit_price": "200",
                    "budget": "1000",
                    "remark": "note",
                }
            ],
        )
        self.assertEqual(hdr.cells["bg_item"], "Mat")
        self.assertEqual(hdr.cells["bg_desc"], "屋面")
        self.assertEqual(hdr.cells["bg_qty"], "5.0")
        self.assertEqual(hdr.cells["bg_unit"], "LS")
        self.assertEqual(hdr.cells["bg_price"], "200.00")
        self.assertEqual(_amt(hdr.cells["bg_amount"]), 1000.0)
        self.assertEqual(hdr.cells["bg_remark"], "note")

    def test_qty_summed_and_price_derived_when_same_unit(self):
        # 两条计入行同单位 EA → 工程量求和(10), 单价 = 1000/10 = 100 派生(不相加 100+100)。
        hdr = _single_header(
            "07-20-0010",
            [
                {"item": "A", "quantity": "3", "unit": "EA", "unit_price": "100", "budget": "300"},
                {"item": "B", "quantity": "7", "unit": "EA", "unit_price": "100", "budget": "700"},
            ],
        )
        self.assertEqual(hdr.cells["bg_item"], "")  # 多条 → 清单项留空
        self.assertEqual(hdr.cells["bg_desc"], "")
        self.assertEqual(hdr.cells["bg_qty"], "10.0")
        self.assertEqual(hdr.cells["bg_unit"], "EA")
        self.assertEqual(hdr.cells["bg_price"], "100.00")  # 派生, 非 200
        self.assertEqual(_amt(hdr.cells["bg_amount"]), 1000.0)

    def test_qty_and_price_blank_when_mixed_unit(self):
        # 单位不同(EA / SF) → 工程量相加无意义 → 留空; 单价无法派生 → 留空; 金额照样求和。
        hdr = _single_header(
            "07-30-0010",
            [
                {"item": "A", "quantity": "3", "unit": "EA", "unit_price": "100", "budget": "300"},
                {"item": "B", "quantity": "50", "unit": "SF", "unit_price": "14", "budget": "700"},
            ],
        )
        self.assertEqual(hdr.cells["bg_qty"], "")
        self.assertEqual(hdr.cells["bg_unit"], "")
        self.assertEqual(hdr.cells["bg_price"], "")
        self.assertEqual(_amt(hdr.cells["bg_amount"]), 1000.0)

    def test_zero_budget_all_blank(self):
        hdr = _single_header("07-40-0010", [{"item": "x", "budget": ""}])
        # 单条但金额空 → 透传清单项, 金额留空(不显 0)。
        self.assertEqual(hdr.cells["bg_amount"], "")


if __name__ == "__main__":
    unittest.main()
