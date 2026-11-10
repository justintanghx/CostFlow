import unittest

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.services.i18n import current_language, set_language, t
from costflow.split_engine import SplitEngine, SplitRow
from costflow.views.grid import GridRow
from costflow.views.grid_columns import (
    GridColumn,
    ViewMode,
)
from costflow.views.presenter import build_footer_row, build_rows


class PresenterSmokeTest(unittest.TestCase):
    def setUp(self):
        self.cost_codes = CostCodeIndex(
            [
                CostCodeEntry(
                    code="04-02-0010",
                    description="Concrete",
                    scope_en="Concrete",
                    scope_zh="混凝土",
                    level=3,
                )
            ]
        )
        self.split_engine = SplitEngine(ProjectIndex([]), self.cost_codes)
        self.record = Record(
            record_id=1,
            excel_row=2,
            raw={},
            effective={
                "flow_type": "Payment - Project Expense",
                "request_no": "REQ-001",
                "status": "Approved",
                "amount": "300.00",
                "sw_split_amount": "300.00",
                "sw_project_addr": "Project A",
                "desc_project_addr": "Project A",
                "desc_reason": "Foundation",
                "desc_details": "Concrete work",
                "payee": "Vendor A",
                "payer": "AlphaX",
                "url": "https://example.com/file",
                "attachment_count": "1",
            },
        )
        self.split_row = SplitRow(
            row_id="1-L2-0",
            record_id=1,
            parent_row_id="1-L1",
            level=2,
            sort_order=0,
            project_name="Project A",
            cost_code="04-02-0010",
            split_amount=300.0,
            split_basis="manual",
        )
        self.split_engine.rows_by_record[1] = [self.split_row]
        self.split_engine.all_rows[self.split_row.row_id] = self.split_row

    def test_build_rows_populates_flow_view_basic_cells(self):
        rows = build_rows(
            [self.record], self.split_engine, self.cost_codes, view_mode=ViewMode.FLOW
        )

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.row_id, "1-L2-0")
        self.assertEqual(row.cells["request_no"], "REQ-001")
        self.assertEqual(row.cells["flow_type"], "Payment - Project Expense")
        self.assertEqual(row.cells["project_name"], "Project A")
        self.assertEqual(row.cells["split_amount"], "300.00")

    def test_build_rows_displays_lark_attachment_count_text(self):
        previous_language = current_language()
        self.addCleanup(set_language, previous_language)
        set_language("zh")

        record = Record(
            record_id=2,
            excel_row=3,
            raw={},
            effective={
                **self.record.effective,
                "request_no": "REQ-ATT",
                "has_attachment": "无",
                "attachment_count": "2 attachment(s)",
            },
        )
        split_row = SplitRow(
            row_id="2-L2-0",
            record_id=2,
            parent_row_id="2-L1",
            level=2,
            sort_order=0,
            project_name="Project A",
            cost_code="04-02-0010",
            split_amount=300.0,
            split_basis="manual",
        )
        self.split_engine.rows_by_record[2] = [split_row]
        self.split_engine.all_rows[split_row.row_id] = split_row

        rows = build_rows([record], self.split_engine, self.cost_codes, view_mode=ViewMode.FLOW)

        self.assertEqual(rows[0].cells["attachment"], "有/2")

    def test_uncategorized_split_identity_never_replaces_empty_process_cost_code(self):
        self.split_row.cost_code = UNCATEGORIZED_COST_CODE_BUCKET_ID
        original_language = current_language()
        try:
            for language in ("zh", "en"):
                with self.subTest(language=language):
                    set_language(language)
                    rows = build_rows(
                        [self.record],
                        self.split_engine,
                        self.cost_codes,
                        view_mode=ViewMode.FLOW,
                    )

                    row = rows[0]
                    expected = t("bucket.cost_code.uncategorized")
                    self.assertEqual(row.cells["sw_cost_code"], "")
                    self.assertEqual(row.cells["recognized_cost_code"], expected)
                    self.assertEqual(row.raw_cells["sw_cost_code"], "")
                    self.assertEqual(
                        row.raw_cells["recognized_cost_code"],
                        UNCATEGORIZED_COST_CODE_BUCKET_ID,
                    )
        finally:
            set_language(original_language)

    def test_build_footer_row_does_not_double_count_flow_amount(self):
        rows = [
            GridRow("1-L1", 1, 1, cells={"flow_amount": "300.00", "split_amount": "300.00"}),
            GridRow("1-L2-0", 1, 2, cells={"flow_amount": "300.00", "split_amount": "100.00"}),
            GridRow("1-L2-1", 1, 2, cells={"flow_amount": "300.00", "split_amount": "200.00"}),
        ]
        columns = [
            GridColumn("label", "Label", "g"),
            GridColumn("flow_amount", "Flow", "g", is_amount=True),
            GridColumn("split_amount", "Split", "g", is_amount=True),
        ]

        footer = build_footer_row(rows, columns, ViewMode.FLOW)

        self.assertIsNotNone(footer)
        self.assertEqual(footer.cells["flow_amount"], "300.00")
        # 合计只数叶子行(L2-0 + L2-1)，不把一级汇总行 L1 也加进去 (owner #4)。
        # (此为 mismatch 形态: 拆分项目行 L2 当叶子, 无 L3 → 计入)
        self.assertEqual(footer.cells["split_amount"], "300.00")

    def test_build_footer_counts_l3_leaves_not_l2_subtotals(self):
        # 方案甲: 流程行→拆分项目行→拆分科目行。合计只数最末级(L3), 排除 L1 与有子的 L2。
        rows = [
            GridRow("9-L1", 9, 1, cells={"split_amount": "300.00"}),
            GridRow("9-L2-0", 9, 2, cells={"split_amount": "100.00"}),
            GridRow("9-L3-0-0", 9, 3, cells={"split_amount": "100.00"}),
            GridRow("9-L2-1", 9, 2, cells={"split_amount": "200.00"}),
            GridRow("9-L3-1-0", 9, 3, cells={"split_amount": "200.00"}),
        ]
        columns = [
            GridColumn("label", "Label", "g"),
            GridColumn("split_amount", "Split", "g", is_amount=True),
        ]
        footer = build_footer_row(rows, columns, ViewMode.FLOW)
        self.assertEqual(footer.cells["split_amount"], "300.00")  # 100+200 (仅 L3)


if __name__ == "__main__":
    unittest.main()
