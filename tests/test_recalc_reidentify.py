"""#6 真重算: SplitEngine.re_recognize_flows —— 用当前字典就地重识别流程 Cost Code(跳过手改)。

owner 2026-06-18: 旧快速重算不重识别流程 → 工人/科目 识别 CostCode 恒空、重算无效。
新方法对现存叶子行用当前字典就地重识别, 秒级生效; 但**手改行冻结不覆盖**(安全阀)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine


def make_record(record_id=1, **values):
    raw = {k: str(v) for k, v in values.items()}
    return Record(
        record_id=record_id,
        excel_row=record_id + 1,
        raw=dict(raw),
        effective=dict(raw),
        record_key=f"k{record_id}",
    )


class ReRecognizeFlowsTest(unittest.TestCase):
    def _engine(self, codes):
        return SplitEngine(ProjectIndex([]), CostCodeIndex(codes))

    def _leaves(self, rows):
        return [r for r in rows if r.level in (0, 3)]

    def test_flow_reidentifies_after_dict_gains_code(self):
        # 字典一开始没有这个码 → 识别不出。
        eng = self._engine([])
        rec = make_record(sw_cost_code="12-30-0020", amount="100")
        rows = eng.auto_split(rec)
        leaf = self._leaves(rows)[0]
        self.assertNotEqual(leaf.recognized_cost_code_state, "matched")
        # owner 现在字典里有了这个码(等价重导/补了科目释义) → 刷新引擎字典 + 真重算。
        eng.cost_code_index = CostCodeIndex(
            [CostCodeEntry("12-30-0020", "Cabinet Materials", desc_zh="橱柜材料")]
        )
        changed = eng.re_recognize_flows({rec.record_id: rec})
        self.assertGreaterEqual(changed, 1)
        self.assertEqual(leaf.recognized_cost_code, "12-30-0020")
        self.assertEqual(leaf.recognized_cost_code_desc, "橱柜材料")

    def test_user_modified_row_is_frozen(self):
        eng = self._engine([])
        rec = make_record(sw_cost_code="12-30-0020", amount="100")
        rows = eng.auto_split(rec)
        leaf = self._leaves(rows)[0]
        leaf.is_user_modified = True  # 手改 → 冻结
        leaf.recognized_cost_code = "MANUAL"
        eng.cost_code_index = CostCodeIndex(
            [CostCodeEntry("12-30-0020", "Cabinet Materials", desc_zh="橱柜材料")]
        )
        changed = eng.re_recognize_flows({rec.record_id: rec})
        self.assertEqual(changed, 0)
        self.assertEqual(leaf.recognized_cost_code, "MANUAL")  # 没被覆盖

    def test_user_state_row_is_frozen(self):
        eng = self._engine([])
        rec = make_record(sw_cost_code="12-30-0020", amount="100")
        rows = eng.auto_split(rec)
        leaf = self._leaves(rows)[0]
        leaf.recognized_cost_code_state = "user"  # 人工确认识别 → 冻结
        leaf.recognized_cost_code = "PICKED"
        eng.cost_code_index = CostCodeIndex(
            [CostCodeEntry("12-30-0020", "Cabinet Materials", desc_zh="橱柜材料")]
        )
        eng.re_recognize_flows({rec.record_id: rec})
        self.assertEqual(leaf.recognized_cost_code, "PICKED")


if __name__ == "__main__":
    unittest.main()
