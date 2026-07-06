"""修复批2·条11-2: 中文工种 → Cost Code 对照表(+字典兜底)。"""

import unittest

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.worker_trade_codes import recognize_trade_code, recognize_worker_code

pytestmark = pytest.mark.unit


def _index() -> CostCodeIndex:
    # 仿真实词典里相关的几条(code / description / desc_zh)。
    rows = [
        ("06-11-0010", "Framing Labor", "框架 人工"),
        ("06-11-0000", "Framing", "框架工程"),
        ("26-00-0000", "Electrical", "电气工程"),
        ("01-74-0000", "Cleaning and Waste Management", "清洁及废弃物管理"),
        ("32-90-0000", "Planting", "绿化种植"),
        ("02-40-0000", "Demolition", "拆除工程"),
        ("07-40-0010", "Roofing Labor", "屋顶人工"),
        ("09-30-0010", "Tiling Labor", "瓷砖铺贴人工"),
        ("09-90-0010", "Painting Labor", "油漆人工"),
        ("07-21-0010", "Insulation Labor", "保温人工"),
    ]
    return CostCodeIndex([CostCodeEntry(code=c, description=d, desc_zh=z) for c, d, z in rows])


class RecognizeTradeCodeTest(unittest.TestCase):
    def setUp(self):
        self.idx = _index()

    def test_common_chinese_trades(self):
        cases = {
            "电工": "26-00-0000",
            "框架工人": "06-11-0010",  # owner 口径: 人工叶子 -0010
            "清洁工人": "01-74-0000",
            "保洁": "01-74-0000",
            "景观工人": "32-90-0000",
            "拆除工": "02-40-0000",
            "屋面工": "07-40-0010",
            "瓦工": "09-30-0010",
            "油漆工": "09-90-0010",
            "保温工": "07-21-0010",
        }
        for trade, code in cases.items():
            self.assertEqual(recognize_trade_code(trade, self.idx), code, trade)

    def test_multi_trade_takes_first_match(self):
        # "场地清洁工人、景观工人" → 列表里 清洁 在 景观 之前 → 清洁码。
        self.assertEqual(recognize_trade_code("场地清洁工人、景观工人", self.idx), "01-74-0000")

    def test_english_frame_not_miscoded(self):
        # 旧字典模糊会把 "Frame" 错配「门框」; 对照表直接给框架人工。
        self.assertEqual(recognize_trade_code("Frame", self.idx), "06-11-0010")
        self.assertEqual(recognize_trade_code("framing", self.idx), "06-11-0010")

    def test_ambiguous_trade_returns_blank(self):
        # 材料配送 / 搬运 无对应 Cost Code → 留空(宁缺毋滥)。
        self.assertEqual(recognize_trade_code("材料配送工人", self.idx), "")
        self.assertEqual(recognize_trade_code("", self.idx), "")

    def test_skip_dead_code_when_missing_in_dict(self):
        # 对照表给的码若字典里没有 → 跳过(不返回死码)。
        thin = CostCodeIndex(
            [CostCodeEntry(code="06-11-0000", description="Framing", desc_zh="框架工程")]
        )
        # 06-11-0010 不在 thin 里 → 框架工人此处无可用人工叶子 → 跳过 → ""(对照表层面)
        self.assertEqual(recognize_trade_code("框架工人", thin), "")

    def test_recognize_worker_code_falls_back_to_dict(self):
        # 对照表没命中(如某不常见工种), 退字典模糊: "Insulation" 子串命中 07-21-0010。
        self.assertEqual(recognize_worker_code("Insulation", self.idx), "07-21-0010")

    def test_recognize_worker_code_map_takes_priority(self):
        self.assertEqual(recognize_worker_code("框架工人", self.idx), "06-11-0010")

    def test_recognize_worker_code_blank_when_nothing(self):
        self.assertEqual(recognize_worker_code("材料配送工人", self.idx), "")


if __name__ == "__main__":
    unittest.main()
