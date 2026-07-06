import unittest

from costflow.services.data_sources import (
    detect_external_cost_columns,
    parse_feishu_link,
    prepare_external_cost_import,
    validate_external_cost_rows,
)


class DataSourcesTest(unittest.TestCase):
    def test_detect_external_cost_columns_matches_aliases(self):
        mapping = detect_external_cost_columns(
            [
                "科目代码",
                "已发生成本",
                "待发生成本",
                "动态成本",
                "Request No.",
            ]
        )

        self.assertEqual(mapping["cost_code"], "科目代码")
        self.assertEqual(mapping["incurred_cost"], "已发生成本")
        self.assertEqual(mapping["pending_cost"], "待发生成本")
        self.assertEqual(mapping["dynamic_cost"], "动态成本")
        self.assertEqual(mapping["request_no"], "Request No.")

    def test_validate_external_cost_rows_cleans_and_computes_dynamic_cost(self):
        rows = [
            {
                "Cost Code": "4-2-10",
                "Incurred Cost": "$1,000.50",
                "Pending Cost": "24.5",
                "Request No.": "REQ-1",
            },
            {"Cost Code": "", "Incurred Cost": "999", "Pending Cost": "1"},
        ]
        mapping = detect_external_cost_columns(
            ["Cost Code", "Incurred Cost", "Pending Cost", "Request No."]
        )

        cleaned, errors, skipped = validate_external_cost_rows(
            rows,
            mapping,
            valid_cost_codes={"04-02-0010"},
        )

        self.assertEqual(errors, [])
        self.assertEqual(skipped, 1)
        self.assertEqual(cleaned[0]["cost_code"], "04-02-0010")
        self.assertEqual(cleaned[0]["incurred_cost"], 1000.5)
        self.assertEqual(cleaned[0]["pending_cost"], 24.5)
        self.assertEqual(cleaned[0]["dynamic_cost"], 1025.0)
        self.assertEqual(cleaned[0]["request_no"], "REQ-1")

    def test_validate_external_cost_rows_reports_invariants(self):
        mapping = detect_external_cost_columns(
            ["Cost Code", "Incurred Cost", "Pending Cost", "Dynamic Cost"]
        )
        rows = [
            {
                "Cost Code": "01-00-0000",
                "Incurred Cost": "10",
                "Pending Cost": "5",
                "Dynamic Cost": "99",
            },
            {
                "Cost Code": "01-00-0000",
                "Incurred Cost": "20",
                "Pending Cost": "1",
                "Dynamic Cost": "21",
            },
        ]

        cleaned, errors, skipped = validate_external_cost_rows(rows, mapping, valid_cost_codes=[])

        self.assertEqual(cleaned, [])
        self.assertEqual(skipped, 0)
        self.assertTrue(any("动态成本不等于" in e for e in errors))
        self.assertTrue(any("重复" in e for e in errors))

    def test_parse_feishu_link_recognizes_supported_link_shapes(self):
        bitable = parse_feishu_link("https://example.feishu.cn/base/appToken?table=tbl1&view=vew1")
        wiki = parse_feishu_link("https://example.feishu.cn/wiki/wikiToken?table=tbl2")
        sheet = parse_feishu_link("https://example.feishu.cn/sheets/shtToken?sheet=Sheet1")

        self.assertEqual(
            (bitable.source_type, bitable.token, bitable.table_id, bitable.view_id),
            ("bitable", "appToken", "tbl1", "vew1"),
        )
        self.assertEqual(
            (wiki.source_type, wiki.token, wiki.table_id), ("bitable", "wikiToken", "tbl2")
        )
        self.assertEqual(
            (sheet.source_type, sheet.token, sheet.sheet_id), ("sheet", "shtToken", "Sheet1")
        )
        with self.assertRaises(ValueError):
            parse_feishu_link("https://example.feishu.cn/docx/not-a-table")

    def test_prepare_external_cost_import_returns_cleaned_rows_and_preview(self):
        prepared = prepare_external_cost_import(
            [
                {
                    "Cost Code": "4-2-10",
                    "Incurred Cost": "100",
                    "Pending Cost": "25",
                    "Request No.": "REQ-1",
                },
                {
                    "Cost Code": "",
                    "Incurred Cost": "50",
                    "Pending Cost": "5",
                },
            ],
            valid_cost_codes={"04-02-0010"},
        )

        self.assertEqual(prepared.report.errors, [])
        self.assertEqual(prepared.report.rows_imported, 1)
        self.assertEqual(prepared.report.rows_skipped, 1)
        self.assertEqual(prepared.report.preview_rows[0]["cost_code"], "04-02-0010")
        self.assertEqual(prepared.cleaned_rows[0]["dynamic_cost"], 125.0)


if __name__ == "__main__":
    unittest.main()
