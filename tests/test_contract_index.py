"""合同口径 S2(owner 2026-06-20): ContractIndex —— 台账→识别索引(叶子码+识别收款单位+承诺额)。

测: build 识别叶子码 + 仅已签计入 commitment_by_project_code; align 收款单位硬前提/歧义→None/
确定性; commitment_for_project。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.contract_index import ContractIndex, _is_signed
from costflow.services.contract_matching import LedgerContract


def _idx():
    return CostCodeIndex(
        [
            CostCodeEntry("07-21-0000", "Insulation", desc_zh="保温", level=2),
            CostCodeEntry("07-21-0030", "Insulation Subcontractors", desc_zh="保温分包", level=3),
            CostCodeEntry("07-24-0000", "Stucco", desc_zh="拉毛", level=2),  # 无叶子
            CostCodeEntry("06-11-0000", "Framing", desc_zh="框架", level=2),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry("06-11-0030", "Framing Subcontractor", desc_zh="框架分包", level=3),
        ]
    )


class _StubRes:
    def __init__(self, vendor_id, vendor_name, state):
        self.vendor_id, self.vendor_name, self.state = vendor_id, vendor_name, state


class _StubResolver:
    """raw vendor name → (vendor_id, vendor_name, state)。未登记 → unmatched。"""

    def __init__(self, mapping):
        self.mapping = mapping

    def resolve(self, raw):
        if raw in self.mapping:
            vid, vn, st = self.mapping[raw]
            return _StubRes(vid, vn, st)
        return _StubRes("", raw, "unmatched")


def _resolver():
    return _StubResolver(
        {
            "ACME Insulation": ("V1", "ACME Insulation Inc", "confirmed"),
            "Golden Gate Framing": ("V2", "Golden Gate Framing", "confirmed"),
            "Plaster Co": ("V3", "Plaster Co", "confirmed"),
        }
    )


def _contract(cid, name, vendor, scc, amt, method="Labor and Materials", award="中标", proj="P1"):
    return LedgerContract(
        contract_id=cid,
        name=name,
        vendor=vendor,
        project=proj,
        amount=amt,
        contract_method=method,
        award_status=award,
        lines=[(scc, amt)],
    )


class IsSignedTest(unittest.TestCase):
    def test_signed_rule(self):
        self.assertTrue(_is_signed("中标"))
        self.assertTrue(_is_signed("已中标"))
        self.assertFalse(_is_signed("在投标中"))
        self.assertFalse(_is_signed(""))
        self.assertFalse(_is_signed(None))


class ContractIndexBuildTest(unittest.TestCase):
    def setUp(self):
        self.idx = _idx()
        self.res = _resolver()

    def test_recognize_leaf_and_commitment(self):
        ci = ContractIndex.build(
            [_contract("c1", "Insulation", "ACME Insulation", "07-21-0000", 65660.0)],
            self.idx,
            self.res,
        )
        # 07-21-0000 + Labor and Materials → 07-21-0030; 承诺额入桶。
        self.assertEqual(ci.commitment_for_project("P1"), {"07-21-0030": 65660.0})

    def test_stucco_no_leaf_stays_section(self):
        ci = ContractIndex.build(
            [_contract("c2", "Stucco", "Plaster Co", "07-24-0000", 33115.0)], self.idx, self.res
        )
        self.assertEqual(ci.commitment_for_project("P1"), {"07-24-0000": 33115.0})

    def test_unsigned_excluded(self):
        ci = ContractIndex.build(
            [
                _contract(
                    "c3", "Insulation", "ACME Insulation", "07-21-0000", 99999.0, award="在投标中"
                )
            ],
            self.idx,
            self.res,
        )
        self.assertEqual(ci.commitment_for_project("P1"), {})  # 在投标中 不计

    def test_unrecognizable_skipped(self):
        ci = ContractIndex.build(
            [_contract("c4", "Nonsense", "ACME Insulation", "99-99-0000", 5000.0)],
            self.idx,
            self.res,
        )
        self.assertEqual(ci.commitment_for_project("P1"), {})  # 识别不出 → 不入桶(列清单)


class ContractIndexAlignTest(unittest.TestCase):
    def setUp(self):
        self.idx = _idx()
        self.res = _resolver()
        self.ci = ContractIndex.build(
            [
                _contract("c1", "Insulation", "ACME Insulation", "07-21-0000", 65660.0),
                _contract("c2", "Framing", "Golden Gate Framing", "06-11-0000", 90000.0),
            ],
            self.idx,
            self.res,
        )

    def test_align_vendor_match(self):
        # 流程在 section 07-21-0000 + 识别收款单位 V1 → 命中 Insulation 合同(叶子 07-21-0030)。
        hit = self.ci.align("P1", "07-21-0000", "V1")
        self.assertIsNotNone(hit)
        self.assertEqual(hit.leaf_code, "07-21-0030")

    def test_align_vendor_mismatch_none(self):
        # 收款单位不匹配 → None(该流程不属于该合同, 各算各的)。
        self.assertIsNone(self.ci.align("P1", "07-21-0000", "V2"))

    def test_align_no_vendor_none(self):
        self.assertIsNone(self.ci.align("P1", "07-21-0000", ""))

    def test_align_wrong_section_none(self):
        self.assertIsNone(self.ci.align("P1", "06-11-0000", "V1"))  # V1 不在 06-11

    def test_align_ambiguous_none(self):
        # 同(项目,section,收款单位)两张合同 → 歧义 → None。
        ci = ContractIndex.build(
            [
                _contract("cA", "Framing A", "Golden Gate Framing", "06-11-0000", 10.0),
                _contract("cB", "Framing B", "Golden Gate Framing", "06-11-0000", 20.0),
            ],
            self.idx,
            self.res,
        )
        self.assertIsNone(ci.align("P1", "06-11-0000", "V2"))


if __name__ == "__main__":
    unittest.main()
