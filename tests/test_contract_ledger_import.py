"""owner #1: 合同台账导入识别(sheet 表头/列/解析行)纯函数测试。"""

import unittest

from costflow.services.contract_ledger_import import (
    detect_contract_columns,
    detect_header_row,
    parse_amount,
    parse_contract_rows,
)


class ContractLedgerImportTest(unittest.TestCase):
    def test_detect_columns_by_alias(self):
        header = [
            "项目名称",
            "合同范围",
            "供应商名称",
            "承包方式",
            "合同金额",
            "报价/签订日期",
            "备注",
        ]
        cm = detect_contract_columns(header)
        self.assertEqual(cm["project"], 0)
        self.assertEqual(cm["scope"], 1)
        self.assertEqual(cm["vendor"], 2)
        self.assertEqual(cm["method"], 3)
        self.assertEqual(cm["amount"], 4)
        self.assertEqual(cm["signed_date"], 5)
        self.assertEqual(cm["remark"], 6)

    def test_detect_columns_legacy_contract_name_alias(self):
        # 旧表头「合同名称」也能映到 scope(合同范围 = 合同名称改名)。
        cm = detect_contract_columns(["项目", "合同名称", "供应商"])
        self.assertEqual(cm["scope"], 1)
        self.assertEqual(cm["vendor"], 2)

    def test_detect_header_row_skips_title(self):
        values = [["合同台账", None], ["项目", "合同范围", "供应商"], ["A", "板式基础", "老王"]]
        self.assertEqual(detect_header_row(values), 1)

    def test_parse_rows_skips_blank(self):
        values = [
            ["项目", "合同范围", "供应商", "金额"],
            ["560 Madrone", "板式基础 分包商", "老王", "12,300"],
            [None, None, None, None],
            ["", "", "", ""],
        ]
        cm = detect_contract_columns(values[0])
        rows = parse_contract_rows(values, 0, cm)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["scope"], "板式基础 分包商")
        self.assertEqual(rows[0]["vendor"], "老王")
        self.assertEqual(rows[0]["project"], "560 Madrone")

    def test_parse_amount(self):
        self.assertEqual(parse_amount("$12,300.50"), 12300.5)
        self.assertEqual(parse_amount("12300"), 12300.0)
        self.assertIsNone(parse_amount(""))
        self.assertIsNone(parse_amount("abc"))

    def test_classify_award_status(self):
        from costflow.services.contract_ledger_import import award_label, classify_award_status

        self.assertEqual(classify_award_status("Awarded"), "won")
        self.assertEqual(
            classify_award_status("Awarded to Other Bidder"), "lost"
        )  # 含 awarded 但未中标
        self.assertEqual(classify_award_status("Under Review"), "reviewing")
        self.assertEqual(classify_award_status(""), "unknown")
        self.assertEqual(award_label("won"), "中标")
        self.assertEqual(award_label("reviewing"), "在投标中")
        self.assertEqual(award_label("lost"), "")

    def test_resolve_amount_final_price_priority(self):
        # owner #7: Final Contract Price 非空→以它为准, 否则 Proposal Amount。
        from costflow.services.contract_ledger_import import resolve_amount

        self.assertEqual(
            resolve_amount({"final_price": "50000", "proposal_amount": "875000"}), 50000.0
        )
        self.assertEqual(resolve_amount({"final_price": "", "proposal_amount": "875000"}), 875000.0)
        self.assertIsNone(resolve_amount({}))

    def test_resolve_vendor_parent_priority(self):
        # owner #9: 父供应商(最后一个非空 Parent items)优先。
        from costflow.services.contract_ledger_import import resolve_vendor

        self.assertEqual(resolve_vendor({"vendor": "老王", "_parents": ["父甲", "父乙"]}), "父乙")
        self.assertEqual(resolve_vendor({"vendor": "老王", "_parents": []}), "老王")

    def test_detect_parent_items_columns(self):
        from costflow.services.contract_ledger_import import detect_parent_items_columns

        header = [
            "Contractor/Company",
            "Scope",
            "Parent items 5",
            "X",
            "Parent items 6",
            "Parent items",
        ]
        self.assertEqual(detect_parent_items_columns(header), [2, 4, 5])


if __name__ == "__main__":
    unittest.main()
