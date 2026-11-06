"""bug 修复(owner 2026-06-23): 「是否计入动态成本=否」的流程必须在**科目/费用类别/指标/成本报告**
也排除(此前只有 状态栏/成本汇总/收款单位/付款 排除, 致这些视角虚高 Recalled/Rejected 等非动态额)。

owner 选择「整行隐去」: 科目视角里「否」的流程行不显示、且不计入动态成本; 流程视角(FLOW)仍显示
(是/否 开关就在那一列改)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.dynamic_cost import INCLUDE_IN_DYNAMIC_COL
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services.i18n import current_language, set_language
from costflow.services.runtime_presentation import flow_display_aliases
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import build_footer_row, build_rows, set_contract_match_context

CODE = "06-11-0010"


def _proj():
    return ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])


def _cc():
    return CostCodeIndex([CostCodeEntry(CODE, "Framing Labor", desc_zh="框架人工", level=3)])


def _rec(rid, amount, deny=False):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
        "sw_cost_code": CODE,
    }
    derived = {INCLUDE_IN_DYNAMIC_COL: "否"} if deny else {}
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived=derived)


def _amt(cell):
    return float((cell or "0").replace(",", ""))


class IncludeInDynamicViewsTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.cc = _cc()
        self.eng = SplitEngine(_proj(), self.cc)
        self.recs = [_rec(1, "100"), _rec(2, "200", deny=True)]  # rec2 改「否」
        for r in self.recs:
            self.eng.rows_by_record[r.record_id] = self.eng.auto_split(r)

    def _rows(self, mode):
        return build_rows(
            self.recs, self.eng, self.cc, view_mode=mode, project_resolver=ProjectResolver(_proj())
        )

    def test_cost_code_excludes_and_hides_deny(self):
        rows = self._rows(ViewMode.COST_CODE)
        # 「否」流程的明细行被隐去: 该码下只剩 1 条明细(rec1), 不是 2 条。
        details = [r for r in rows if not r.is_group]
        self.assertEqual(len(details), 1)
        # 已发生只算「是」的 100, 不含「否」的 200。
        footer = build_footer_row(rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE)
        self.assertEqual(_amt(footer.cells["subject_incurred_dynamic_cost"]), 100.0)

    def test_fee_category_excludes_deny(self):
        rows = self._rows(ViewMode.FEE_CATEGORY)
        footer = build_footer_row(
            rows, visible_columns(ViewMode.FEE_CATEGORY), ViewMode.FEE_CATEGORY
        )
        self.assertEqual(_amt(footer.cells["fee_incurred_dynamic_cost"]), 100.0)

    def test_flow_view_still_shows_deny(self):
        # 流程视角仍显示全部(含「否」), 用户在此切换是/否。
        # owner 2026-06-24: 不计入显「否」(不再留空) → 一条「否」+ 一条「是」。
        previous = current_language()
        try:
            for language, labels in (("zh", ["否", "是"]), ("en", ["No", "Yes"])):
                with self.subTest(language=language):
                    set_language(language)
                    details = [row for row in self._rows(ViewMode.FLOW) if not row.is_group]
                    self.assertEqual(len(details), 2)
                    self.assertEqual(sorted(row.cells["include_in_dynamic"] for row in details), labels)
        finally:
            set_language(previous)

    def test_cloud_flow_uses_effective_rule_when_no_override_is_stored(self):
        rejected = flow_display_aliases(
            {
                "row_kind": "detail",
                "flow_type": "Speed Lark",
                "flow_status": "",
                "status": "Rejected",
                "include_in_dynamic": "",
            }
        )
        approved = flow_display_aliases(
            {
                "row_kind": "detail",
                "flow_type": "Speed Lark",
                "flow_status": "Approved",
                "include_in_dynamic": "",
            }
        )

        self.assertEqual(rejected["include_in_dynamic"], "no")
        self.assertEqual(approved["include_in_dynamic"], "yes")

    def test_cloud_flow_resolved_leaf_flag_precedes_source_without_changing_it(self):
        for resolved, source, status in (("no", "yes", "Approved"), ("yes", "no", "Rejected")):
            with self.subTest(resolved=resolved):
                values = {"row_kind": "detail", "flow_type": "Speed Lark", "status": status,
                    "include_in_dynamic": resolved, "_source_include_in_dynamic": source,
                    "_include_in_dynamic_resolved": True}
                before = dict(values)
                self.assertEqual(flow_display_aliases(values)["include_in_dynamic"], resolved)
                self.assertEqual(values, before)

    def test_cloud_flow_invalid_resolved_flag_does_not_fall_back_to_source(self):
        for invalid in (None, "", "YES", False, []):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                flow_display_aliases({"row_kind": "detail", "flow_type": "Speed Lark", "status": "Approved",
                    "include_in_dynamic": invalid, "_include_in_dynamic_resolved": True})


if __name__ == "__main__":
    unittest.main()
