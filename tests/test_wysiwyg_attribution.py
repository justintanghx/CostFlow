"""显性所算守卫(owner 2026-06-21): 没合同没流程的码 → 已发生 = 0; 合同算在台账**登记码本身**,
绝不按承包方式换码到别的叶子。

坐实真实库 560 Madrone 的 bug 与修复 —— Foundation 合同登记在段码 03-32-0000(承包方式 Labor and
Materials), 旧规则偷偷把它挪到末端码 03-32-0030:
- bug: 03-32-0030 这行没合同没流程, 却凭空显示已发生 115,480(被挪来的合同);
- bug: 承诺挪到 0030、真实付款(Cem-tech 102,425.65)留在 0000, 两码对不上无法取大 → 段合计双计
  成 217,905.65(应为取大 = 115,480)。
修复后承诺归登记码 03-32-0000, 与付款同码取大 = 115,480; 03-32-0030 = 0。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.cost_rollup import contract_incurred_amount
from costflow.services.budget_recognition import recognize_contract_leaf_code
from costflow.services.contract_index import ContractIndex
from costflow.services.contract_matching import LedgerContract


class _SR:
    """最小叶子拆分行(leaf_items 用 parent_row_id/row_id 判叶子; 这里都是叶子)。"""

    def __init__(self, row_id, code, amt):
        self.row_id = row_id
        self.recognized_cost_code = code
        self.cost_code = code
        self.split_amount = amt
        self.parent_row_id = None
        self.level = 3


def _bucket(*triples):
    return [(None, _SR(rid, code, amt)) for rid, code, amt in triples]


class _StubRes:
    def __init__(self, vendor_id, vendor_name, state):
        self.vendor_id, self.vendor_name, self.state = vendor_id, vendor_name, state


class _StubResolver:
    def resolve(self, raw):
        return _StubRes("", raw, "unmatched")  # 承诺归码与供应商识别无关, 一律兜底归一名


def _idx():
    return CostCodeIndex(
        [
            CostCodeEntry("03-32-0000", "Crawl Space", desc_zh="爬行空间", level=2),
            CostCodeEntry(
                "03-32-0030", "Crawl space Subcontractor", desc_zh="爬行空间分包商", level=3
            ),
        ]
    )


def _foundation():
    return LedgerContract(
        contract_id="c1",
        name="Foundation",
        vendor="Foundation Sub",
        project="560",
        amount=115480.0,
        contract_method="Labor and Materials",  # 旧规则据此挪到 -0030
        award_status="中标",
        lines=[("03-32-0000", 115480.0)],
    )


def _scoped(global_commitment, codes):
    """模拟 presenter._scope_commitment: 给定码集合的承诺子集(缺省 0)。"""
    return {c: float(global_commitment.get(c, 0.0)) for c in codes}


class WysiwygAttributionTest(unittest.TestCase):
    def setUp(self):
        self.idx = _idx()

    def test_section_contract_keeps_entered_code_not_relocated(self):
        # 铁律: Foundation 登记段码 03-32-0000(L&M)→ 原样 03-32-0000, 绝不挪到 03-32-0030。
        code, _desc = recognize_contract_leaf_code(
            "03-32-0000", "Labor and Materials", "Foundation", self.idx
        )
        self.assertEqual(code, "03-32-0000")

    def test_commitment_indexed_at_entered_section_code(self):
        ci = ContractIndex.build([_foundation()], self.idx, _StubResolver())
        self.assertEqual(ci.commitment_for_project("560"), {"03-32-0000": 115480.0})

    def test_section_row_incurred_is_max_not_double_count(self):
        # 段码 03-32-0000 承诺 115,480 + 同码真实付款 102,425.65 → 取大 = 115,480(非相加 217,905.65)。
        commitment = {"03-32-0000": 115480.0}
        got = contract_incurred_amount(
            _bucket(("p1", "03-32-0000", 60425.65), ("p2", "03-32-0000", 42000.0)),
            {},
            commitment_by_code=_scoped(commitment, ["03-32-0000"]),
        )
        self.assertEqual(got, 115480.0)

    def test_leaf_row_with_no_contract_no_flow_is_zero(self):
        # 03-32-0030 这行没合同(承诺在 0000)没流程(空 bucket)→ 已发生 = 0(不再凭空 115,480)。
        commitment = {"03-32-0000": 115480.0}
        got = contract_incurred_amount(
            [], {}, commitment_by_code=_scoped(commitment, ["03-32-0030"])
        )
        self.assertEqual(got, 0.0)

    def test_arbitrary_empty_code_is_zero(self):
        # 任意没合同没流程的码 → 0。
        got = contract_incurred_amount([], {}, commitment_by_code=_scoped({}, ["99-99-0099"]))
        self.assertEqual(got, 0.0)


if __name__ == "__main__":
    unittest.main()
