"""owner #1: 合同台账导入识别(sheet 表头/列/解析行)纯函数测试。"""

import unittest

from costflow.services.contract_ledger_import import (
    detect_contract_columns,
    detect_header_row,
    parse_amount,
    parse_contract_rows,
)


def test_award_status_uses_exact_labels_and_requires_legacy_evidence():
    from costflow.services.contract_award_status import ledger_award_category
    from costflow.services.contract_ledger_import import classify_award_status

    assert classify_award_status("未中标") == "lost"
    assert classify_award_status("Not Awarded") == "lost"
    assert classify_award_status("Previously Awarded") == "unknown"
    assert classify_award_status(True) == "won"
    assert classify_award_status(False) == "lost"
    assert ledger_award_category("won") == "unknown"
    assert ledger_award_category("won", {
        "award_status": "won", "raw": {"award_status": "Not Awarded"},
    }) == "lost"
    assert ledger_award_category("won", {
        "award_status": "won", "raw": {"award_status": "Awarded"},
    }) == "won"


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
        # 显式供应商列优先；Parent items 只作为缺显式供应商时的兜底。
        from costflow.services.contract_ledger_import import resolve_vendor

        self.assertEqual(resolve_vendor({"vendor": "老王", "_parents": ["父甲", "父乙"]}), "老王")
        self.assertEqual(resolve_vendor({"vendor": "", "_parents": ["父甲", "父乙"]}), "父乙")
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


class ApexHomeFormatTest(unittest.TestCase):
    """条2: 第二种合同台账格式 Apex Home(Awarded 1/0 + Awarded Bidder)。"""

    APEX_HEADER = ["Project", "Scope of Work", "Vendor", "Awarded", "Awarded Bidder", "Amount"]

    def test_detect_format_apex_vs_al(self):
        from costflow.services.contract_ledger_import import detect_contract_format

        self.assertEqual(detect_contract_format(self.APEX_HEADER), "apex_home")
        # AL homes(文字状态, 无 Awarded Bidder)→ al_homes。
        self.assertEqual(
            detect_contract_format(["项目", "合同范围", "供应商", "Award Status"]), "al_homes"
        )

    def test_awarded_flag_not_grabbing_bidder_column(self):
        # 护栏: "Awarded"(旗标)→列3, "Awarded Bidder"(中标供应商)→列4, 不混。
        cm = detect_contract_columns(self.APEX_HEADER)
        self.assertEqual(cm["awarded_flag"], 3)
        self.assertEqual(cm["awarded_bidder"], 4)

    def test_resolve_award_category_apex(self):
        from costflow.services.contract_ledger_import import resolve_award_category

        won = {"awarded_flag": "1", "awarded_bidder": "ABC 公司"}
        self.assertEqual(resolve_award_category(won, "apex_home"), "won")
        # 1 但无中标供应商 → 未确认中标 → reviewing(不算中标)。
        self.assertEqual(
            resolve_award_category({"awarded_flag": "1", "awarded_bidder": ""}, "apex_home"),
            "reviewing",
        )
        # 0 → 未中标。
        self.assertEqual(
            resolve_award_category({"awarded_flag": "0", "awarded_bidder": ""}, "apex_home"), "lost"
        )
        # 空白 → 投标中。
        self.assertEqual(
            resolve_award_category({"awarded_flag": "", "awarded_bidder": ""}, "apex_home"),
            "reviewing",
        )
        # Excel 把 1 读成数字 1.0 也认。
        self.assertEqual(
            resolve_award_category({"awarded_flag": 1.0, "awarded_bidder": "X"}, "apex_home"), "won"
        )

    def test_resolve_award_category_al_homes_delegates(self):
        from costflow.services.contract_ledger_import import resolve_award_category

        self.assertEqual(resolve_award_category({"award_status": "Awarded"}, "al_homes"), "won")
        self.assertEqual(
            resolve_award_category({"award_status": "Awarded to Other Bidder"}, "al_homes"), "lost"
        )

    def test_resolve_vendor_falls_back_to_awarded_bidder(self):
        from costflow.services.contract_ledger_import import resolve_vendor

        # Apex 无独立供应商列 → 用中标供应商兜底。
        self.assertEqual(resolve_vendor({"vendor": "", "awarded_bidder": "ABC 公司"}), "ABC 公司")
        # 有独立供应商列时仍以它为准。
        self.assertEqual(resolve_vendor({"vendor": "老王", "awarded_bidder": "ABC"}), "老王")


if __name__ == "__main__":
    unittest.main()
