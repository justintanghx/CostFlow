"""合同口径 S4(owner 2026-06-20): split 引擎 流程识别码「向合同对齐」。

流程码=真叶子 + 同二级有已签合同 + 识别供应商名称匹配 → 调成合同叶子码。手改/无收款单位/不匹配/非叶子/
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
        # P3: re_recognize_flows 现会按当前字典重标 unknown_cost_code 黄旗(基于裸 cost_code)。
        # Match the real SplitRow fields; empty allocation keeps this legacy alignment path.
        self.warning_flags = []
        self.contract_allocation = {}
        self.cost_code = ""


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

    def test_bound_original_selector_is_independent_of_contract_scope(self):
        row = _Row("06-11-0020")
        row.cost_code = "06-11-0020"
        rec = _Rec(vid="V1")
        rec.raw = {"sw_cost_code": "06-11-0020 Framing Material"}
        self.eng._align_to_contract(row, rec)
        self.assertEqual(row.recognized_cost_code, "06-11-0020")

    def test_no_change_without_vendor(self):
        row = _Row("06-11-0020")
        self.eng._align_to_contract(row, _Rec())  # 无收款单位
        self.assertEqual(row.recognized_cost_code, "06-11-0020")

    def test_aligns_when_modified_but_code_is_auto(self):
        # 审计 #1(2026-06-21): 行因别字段被改而 is_user_modified, 但 Cost Code 仍是 auto(state!='user')
        # → 仍应向合同对齐(否则停在与合同不同的兄弟码上, 承诺与实付落两键被 max 各算一次 = 双计)。
        row = _Row("06-11-0020", state="confirmed", user=True)
        self.eng._align_to_contract(row, _Rec(vid="V1"))
        self.assertEqual(row.recognized_cost_code, "06-11-0030")  # auto 码照常对齐

    def test_safety_valve_user_state(self):
        # 唯独「用户显式设过此码」(state=='user', WYSIWYG)才冻结对齐, 不论 is_user_modified。
        row = _Row("06-11-0020", state="user", user=True)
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


class ReRecognizeAlignsModifiedAutoCodeTest(unittest.TestCase):
    """审计 #1: re_recognize_flows 对 is_user_modified 但 Cost Code 仍 auto 的行**只做向合同对齐**
    (不重识别), 防它停在与合同不同的兄弟码上致已发生双计; 用户显式码(state='user')仍冻结。"""

    def setUp(self):
        self.eng = _engine()
        self.eng.set_contract_index(_StubCI({("P1", "06-11-0020", "V1"): _Hit("06-11-0030")}))

    def _run(self, row):
        self.eng.rows_by_record = {1: [row]}
        return self.eng.re_recognize_flows({1: _Rec(vid="V1")})

    def test_modified_auto_code_gets_aligned(self):
        row = _Row("06-11-0020", state="confirmed", user=True)
        changed = self._run(row)
        self.assertEqual(row.recognized_cost_code, "06-11-0030")  # 对齐到合同叶子码
        self.assertEqual(changed, 1)

    def test_explicit_user_code_frozen(self):
        row = _Row("06-11-0020", state="user", user=True)
        changed = self._run(row)
        self.assertEqual(row.recognized_cost_code, "06-11-0020")  # 显式码 → 不动
        self.assertEqual(changed, 0)


if __name__ == "__main__":
    unittest.main()
