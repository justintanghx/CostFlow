"""大改造III req#7: 工人名单 Excel 导入解析(纯函数)。"""

import unittest

import pytest

from costflow.services.worker_roster_import import WorkerImportRow, parse_worker_rows

pytestmark = pytest.mark.unit


class ParseWorkerRowsTest(unittest.TestCase):
    def test_chinese_headers(self):
        rows = [
            ["工人名单", None, None],
            ["工人姓名", "工种", "日薪"],
            ["张三", "木工", "300"],
            ["李四", "水电", "350"],
        ]
        out = parse_worker_rows(rows)
        self.assertEqual([r.worker_name for r in out], ["张三", "李四"])
        self.assertEqual(out[0].labor_trade, "木工")
        self.assertEqual(out[0].day_rate, 300.0)
        self.assertIsNone(out[0].hour_rate)

    def test_english_headers_and_cost_code(self):
        rows = [
            ["Name", "Trade", "Hour Rate", "Cost Code"],
            ["John", "Framing", "45", "06-11-0010"],
        ]
        out = parse_worker_rows(rows)
        self.assertEqual(out, [WorkerImportRow("John", "Framing", "06-11-0010", None, 45.0)])

    def test_skips_blank_names(self):
        rows = [["姓名", "工种"], ["", "木工"], ["王五", ""], [None, "水电"]]
        out = parse_worker_rows(rows)
        self.assertEqual([r.worker_name for r in out], ["王五"])

    def test_no_name_header_returns_empty(self):
        # 无「姓名」类表头且无 Cost Code 列 → 不乱猜, 返回空(控制器提示用户)。
        self.assertEqual(parse_worker_rows([["金额", "日期"], ["100", "2024"]]), [])

    def test_headerless_roster_with_cost_code(self):
        # 条3: owner 真实「工人名单」首行就是数据(姓名/工种/Cost Code), 无表头 → 按位置兜底解析。
        rows = [
            ["Cesar Ramos", "Frame", "06-11-0010"],
            ["Juan Castro", "Frame", "06-11-0010"],
            ["序号", "项目", "x"],  # 明显非姓名 → 跳过
            ["", "", ""],  # 空行 → 跳过
        ]
        out = parse_worker_rows(rows)
        self.assertEqual([r.worker_name for r in out], ["Cesar Ramos", "Juan Castro"])
        self.assertEqual(out[0].labor_trade, "Frame")
        self.assertEqual(out[0].scope_cost_code, "06-11-0010")

    def test_headerless_code_column_autodetected(self):
        # Cost Code 不在第 2 列也能认出(按内容命中, 不靠固定位置)。
        rows = [["Ana", "06-20-0000", "Drywall"], ["Bob", "06-20-0000", "Drywall"]]
        out = parse_worker_rows(rows)
        self.assertEqual(out[0].scope_cost_code, "06-20-0000")
        self.assertEqual(out[0].labor_trade, "Drywall")

    def test_empty_input(self):
        self.assertEqual(parse_worker_rows([]), [])
        self.assertEqual(parse_worker_rows(None), [])

    def test_currency_rate_parsing(self):
        rows = [["姓名", "日薪"], ["赵六", "$1,200.50"]]
        out = parse_worker_rows(rows)
        self.assertEqual(out[0].day_rate, 1200.5)

    def test_trade_header_aliases(self):
        # 条11-1: owner 真实 Sheet6 表头「工作岗位/职责」不在旧同义词→工种整列被丢。
        # 修后各种叫法都认: 工作岗位/职责、职务、岗位、专业。
        for header in ["工作岗位/职责", "工作单位/职务", "职务", "岗位", "专业", "工作内容"]:
            rows = [
                ["工人姓名", header, "参与项目（若有）"],
                ["Quy Van Nguyen", "电工", "无记录"],
            ]
            out = parse_worker_rows(rows)
            self.assertEqual(len(out), 1, header)
            self.assertEqual(out[0].worker_name, "Quy Van Nguyen", header)
            self.assertEqual(out[0].labor_trade, "电工", header)

    def test_non_trade_columns_not_mistaken_for_trade(self):
        # 「参与项目/其他信息」不含工种关键词 → 不会被误当工种列。
        rows = [
            ["工人姓名", "工作岗位/职责", "参与项目（若有）", "其他相关信息（若有）"],
            ["Raul Parra", "清洁工人", "无记录", "无"],
        ]
        out = parse_worker_rows(rows)
        self.assertEqual(out[0].labor_trade, "清洁工人")


if __name__ == "__main__":
    unittest.main()
