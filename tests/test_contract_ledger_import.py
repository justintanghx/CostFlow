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


if __name__ == "__main__":
    unittest.main()
