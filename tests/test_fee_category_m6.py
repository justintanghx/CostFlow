"""动态成本大改造 II — M6: 费用类别视角 (R8) 金额对齐科目 + 叶子去重 + 合并码 + 空行隐藏。"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context


def _cc_index():
    return CostCodeIndex(
        [
            CostCodeEntry("06-00-0000", "Wood", desc_zh="木作", level=1),
            CostCodeEntry("06-11-0000", "Rough Carpentry", desc_zh="粗木", level=2),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry("09-91-0010", "Painting", desc_zh="油漆", level=3),
        ]
    )


def _proj():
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


class FeeCategoryM6Test(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.eng = SplitEngine(_proj(), _cc_index())
        self.r = _rec(40, "100", sw_cost_code="06-11-0010")
        self.eng.auto_split(self.r)
        self.pbc = {"06-11-0010": [{"budget": "1000"}]}

    def _rows(self, mode):
        return build_rows(
            [self.r],
            self.eng,
            _cc_index(),
            view_mode=mode,
            project_resolver=ProjectResolver(_proj()),
            project_budgets_by_code=self.pbc,
        )

    def test_amounts_match_subject_view(self):
        subj = self._rows(ViewMode.COST_CODE)
        fee = self._rows(ViewMode.FEE_CATEGORY)
        sh = next(r for r in subj if r.row_id == "cc-06-11-0010")
        fd = next(r for r in fee if r.raw_cells.get("fee_cc_code") == "06-11-0010")

        def amt(cell):
            return float((cell or "0").replace(",", ""))

        self.assertEqual(amt(fd.cells["fee_budget_amount"]), amt(sh.cells["bg_amount"]))
        self.assertEqual(
            amt(fd.cells["fee_incurred_dynamic_cost"]),
            amt(sh.cells["subject_incurred_dynamic_cost"]),
        )
        self.assertEqual(
            amt(fd.cells["fee_unincurred_dynamic_cost"]),
            amt(sh.cells["subject_unincurred_dynamic_cost"]),
        )
        self.assertEqual(amt(fd.cells["fee_dynamic_cost"]), amt(sh.cells["subject_dynamic_cost"]))
        # owner 2026-06-26 (560 报障): 三级行 06-11-0010 待发生**空白**(逐码与科目视角一致); 待发生 900
        # 在其二级行 06-11-0000 算。这里验「逐码一致」(上面 fd==sh 各列已断言)+ 三级行已发生/待发生口径。
        self.assertEqual(amt(fd.cells["fee_incurred_dynamic_cost"]), 100.0)
        self.assertEqual(fd.cells["fee_unincurred_dynamic_cost"], "")  # 三级空白
        self.assertEqual(sh.cells["subject_unincurred_dynamic_cost"], "")  # 科目视角同(逐码一致)

    def test_leaf_only_hides_parent_codes(self):
        fee = self._rows(ViewMode.FEE_CATEGORY)
        shown = {r.raw_cells.get("fee_cc_code") for r in fee if r.raw_cells.get("fee_cc_code")}
        # 一级 06-00-0000 / 有子二级 06-11-0000 隐藏; 三级叶子 06-11-0010 显示。
        self.assertIn("06-11-0010", shown)
        self.assertNotIn("06-00-0000", shown)
        self.assertNotIn("06-11-0000", shown)

    def test_merged_code_column_shows_combined(self):
        fee = self._rows(ViewMode.FEE_CATEGORY)
        fd = next(r for r in fee if r.raw_cells.get("fee_cc_code") == "06-11-0010")
        self.assertEqual(fd.cells["fee_cc_code"], "06-11-0010 Framing Labor")

    def test_empty_amount_codes_hidden(self):
        fee = self._rows(ViewMode.FEE_CATEGORY)
        shown = {r.raw_cells.get("fee_cc_code") for r in fee if r.raw_cells.get("fee_cc_code")}
        # 09-91-0010 无流程无预算 → 金额全空 → 默认隐藏。
        self.assertNotIn("09-91-0010", shown)


if __name__ == "__main__":
    unittest.main()
