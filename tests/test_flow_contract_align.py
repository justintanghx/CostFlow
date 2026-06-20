"""合同口径 S4(owner 2026-06-20): split 引擎 流程识别码「向合同对齐」。

流程码=真叶子 + 同二级有已签合同 + 识别收款单位匹配 → 调成合同叶子码。手改/无收款单位/不匹配/非叶子/
contract_index=None → 不动(零改变)。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.split_engine import SplitEngine


def _engine():
    idx = CostCodeIndex(
        [
            CostCodeEntry("06-11-0020", "Framing Material", desc_zh="框架材料", level=3),
            CostCodeEntry("06-11-0030", "Framing Subcontractor", desc_zh="框架分包", level=3),
        ]
    )
    return SplitEngine(ProjectIndex([]), idx)


class _Hit:
    def __init__(self, leaf_code):
        self.leaf_code = leaf_code


class _StubCI:
    """(project, flow_code, vendor_key) → 命中合同(_Hit) 或 None。"""

    def __init__(self, mapping):
        self.mapping = mapping

    def align(self, project, flow_code, vk):
        return self.mapping.get((project, flow_code, vk))


class _Row:
    def __init__(self, code, state="confirmed", user=False, proj="P1"):
        self.recognized_cost_code = code
        self.recognized_cost_code_state = state
        self.recognized_cost_code_desc = ""
        self.is_user_modified = user
        self.recognized_project_name = proj
        self.level = 3


class _Rec:
    def __init__(self, vid="", vname=""):
        self.derived = {"recognized_vendor_id": vid, "recognized_vendor_name": vname}

    def get(self, _k):
        return ""


class FlowContractAlignTest(unittest.TestCase):
    def setUp(self):
        self.eng = _engine()
        self.eng.set_contract_index(_StubCI({("P1", "06-11-0020", "V1"): _Hit("06-11-0030")}))

    def test_aligns_on_vendor_match(self):
        row = _Row("06-11-0020")
        self.eng._align_to_contract(row, _Rec(vid="V1"))
        self.assertEqual(row.recognized_cost_code, "06-11-0030")  # 调到合同叶子码
        self.assertEqual(row.recognized_cost_code_desc, "框架分包")
        self.assertNotEqual(row.recognized_cost_code_state, "user")  # 不戳 user, 仍可重算

    def test_no_change_on_vendor_mismatch(self):
        row = _Row("06-11-0020")
        self.eng._align_to_contract(row, _Rec(vid="V2"))  # 收款单位不匹配
        self.assertEqual(row.recognized_cost_code, "06-11-0020")

    def test_no_change_without_vendor(self):
        row = _Row("06-11-0020")
        self.eng._align_to_contract(row, _Rec())  # 无收款单位
        self.assertEqual(row.recognized_cost_code, "06-11-0020")

    def test_safety_valve_user_modified(self):
        row = _Row("06-11-0020", user=True)
        self.eng._align_to_contract(row, _Rec(vid="V1"))
        self.assertEqual(row.recognized_cost_code, "06-11-0020")  # 手改 → 不动

    def test_safety_valve_user_state(self):
        row = _Row("06-11-0020", state="user")
        self.eng._align_to_contract(row, _Rec(vid="V1"))
        self.assertEqual(row.recognized_cost_code, "06-11-0020")

    def test_no_change_non_leaf(self):
        row = _Row("06-11-0000")  # section 非真叶子
        self.eng._align_to_contract(row, _Rec(vid="V1"))
        self.assertEqual(row.recognized_cost_code, "06-11-0000")

    def test_none_index_no_change(self):
        eng = _engine()  # contract_index 默认 None
        row = _Row("06-11-0020")
        eng._align_to_contract(row, _Rec(vid="V1"))
        self.assertEqual(row.recognized_cost_code, "06-11-0020")

    def test_vendor_key_by_normalized_name_when_no_id(self):
        from costflow.services.contract_matching import _norm

        eng = _engine()
        eng.set_contract_index(
            _StubCI({("P1", "06-11-0020", _norm("ACME Co")): _Hit("06-11-0030")})
        )
        row = _Row("06-11-0020")
        eng._align_to_contract(row, _Rec(vname="ACME Co"))  # 无 id, 用归一名
        self.assertEqual(row.recognized_cost_code, "06-11-0030")


if __name__ == "__main__":
    unittest.main()
