"""合同口径 S2: ContractIndex —— 台账→识别索引(归属码+识别供应商名称+承诺额)。

测: build 识别**登记码**(owner 2026-06-21「显性所算」: 不按承包方式换码)+ 仅已签计入
commitment_by_project_code; align 收款单位硬前提/歧义→None/确定性; commitment_for_project。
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
            CostCodeEntry(
                "22-00-0000", "Plumbing", desc_zh="水管", level=1
            ),  # 一级 division, 无叶子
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
            "Plumbing Co": ("VP", "Plumbing Co", "confirmed"),
            "Material Supplier": ("VM", "Material Supplier", "confirmed"),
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
        # 登记段码 07-21-0000 原样入桶, 不按承包方式挪到 -0030; 承诺额入桶。
        self.assertEqual(ci.commitment_for_project("P1"), {"07-21-0000": 65660.0})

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

    def test_align_section_vendor_match(self):
        # 流程码 07-21-0010(人工, 同二级 07-21)+ 收款单位 V1 → 命中 Insulation 合同(登记码 07-21-0000)。
        hit = self.ci.align("P1", "07-21-0010", "V1")
        self.assertIsNotNone(hit)
        self.assertEqual(hit.leaf_code, "07-21-0000")

    def test_align_section_excludes_material_flow(self):
        # owner 2026-06-20 统一规则: 二级码合同也排材料流程 —— 07-21-0020(材料)+ V1,
        # 合同承包方式=L&M(0030 非材料)→ 不归(独立材料采购)。
        self.assertIsNone(self.ci.align("P1", "07-21-0020", "V1"))

    def test_align_section_material_contract_aligns_material_flow(self):
        # 二级码材料合同(承包方式=Materials Only→0020)→ 同二级的材料流程归它。
        ci = ContractIndex.build(
            [
                _contract(
                    "cm",
                    "Framing Material",
                    "Material Supplier",
                    "06-11-0000",
                    8000.0,
                    method="Materials Only",
                )
            ],
            self.idx,
            self.res,
        )
        self.assertIsNotNone(ci.align("P1", "06-11-0020", "VM"))  # 材料流程归材料合同

    def test_align_vendor_mismatch_none(self):
        self.assertIsNone(self.ci.align("P1", "07-21-0010", "V2"))  # 收款单位不匹配

    def test_align_no_vendor_none(self):
        self.assertIsNone(self.ci.align("P1", "07-21-0010", ""))

    def test_align_wrong_family_none(self):
        self.assertIsNone(self.ci.align("P1", "06-11-0010", "V1"))  # V1 不在 06-11

    def test_align_same_target_two_contracts_not_ambiguous(self):
        # 审计 A3: 同(项目,section,供应商)两张合同但**目标 leaf_code 相同**(都 06-11-0000)→ 对齐目标唯一,
        # 不是歧义 → 照常归该统一码(否则伪歧义返 None, 流程停兄弟码致双计)。
        ci = ContractIndex.build(
            [
                _contract("cA", "Framing A", "Golden Gate Framing", "06-11-0000", 10.0),
                _contract("cB", "Framing B", "Golden Gate Framing", "06-11-0000", 20.0),
            ],
            self.idx,
            self.res,
        )
        hit = ci.align("P1", "06-11-0010", "V2")
        self.assertIsNotNone(hit)
        self.assertEqual(hit.leaf_code, "06-11-0000")

    def test_align_ambiguous_different_targets_none(self):
        # 真歧义: 同(项目,section,供应商)两张合同**目标码不同**(0010 vs 0030)→ None, 各算各的。
        ci = ContractIndex.build(
            [
                _contract("cA", "Framing A", "Golden Gate Framing", "06-11-0010", 10.0),
                _contract("cB", "Framing B", "Golden Gate Framing", "06-11-0030", 20.0),
            ],
            self.idx,
            self.res,
        )
        self.assertIsNone(ci.align("P1", "06-11-0020", "V2"))  # 两个不同目标码 → 真歧义


class ContractIndexDivisionAlignTest(unittest.TestCase):
    """一级码(division)合同归集规则(owner 2026-06-20): 00/10/30 归集; 20 不归(除非合同本身材料)。"""

    def setUp(self):
        self.idx = _idx()
        self.res = _resolver()
        # Plumbing 记在一级码 22-00-0000(L&M→method 0030, 非材料合同)。
        self.ci = ContractIndex.build(
            [_contract("p1", "Plumbing", "Plumbing Co", "22-00-0000", 875000.0)],
            self.idx,
            self.res,
        )

    def test_division_aligns_subcontractor_flow(self):
        # 22-01-0030(分包, 同大类 22)→ 归一级合同(叶子=22-00-0000)。
        hit = self.ci.align("P1", "22-01-0030", "VP")
        self.assertIsNotNone(hit)
        self.assertEqual(hit.leaf_code, "22-00-0000")

    def test_division_aligns_section_zero_flow(self):
        # 22-05-0000(尾段 00)→ 归。
        self.assertIsNotNone(self.ci.align("P1", "22-05-0000", "VP"))

    def test_division_excludes_material_flow(self):
        # 22-05-0020(材料)+ 合同非材料 → 不归(独立材料采购)。
        self.assertIsNone(self.ci.align("P1", "22-05-0020", "VP"))

    def test_division_material_contract_aligns_material_flow(self):
        # 合同本身是材料合同(承包方式=Materials Only→0020)→ 20 流程归它。
        ci = ContractIndex.build(
            [
                _contract(
                    "pm",
                    "Plumbing Materials",
                    "Material Supplier",
                    "22-00-0000",
                    5000.0,
                    method="Materials Only",
                )
            ],
            self.idx,
            self.res,
        )
        hit = ci.align("P1", "22-05-0020", "VM")
        self.assertIsNotNone(hit)
        self.assertEqual(hit.leaf_code, "22-00-0000")


class DedupLedgerContractsTest(unittest.TestCase):
    """owner 2026-06-21「项目名唯一索引」: 同一合同因项目名两种拼写录多份 → 按(规范项目名+合同名+
    供应商+金额)去重只留一份; 不同真实项目(不同地址)绝不误并。归一(project_canon)在上游做, 这里测签名。"""

    def test_same_canon_project_name_vendor_amount_deduped(self):
        from costflow.services.contract_index import _dedup_ledger_contracts

        # 两份: 项目名已归一为同一标准名(上游 project_canon 所为), 合同名/供应商/金额全同 → 并成一份。
        a = _contract("zzz", "Foundation", "Green Bee", "03-32-0000", 851382.0, proj="MILLER-STD")
        b = _contract("aaa", "Foundation", "Green Bee", "03-32-0000", 851382.0, proj="MILLER-STD")
        out = _dedup_ledger_contracts([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].contract_id, "aaa")  # 确定性: contract_id 最小者留存

    def test_different_project_address_kept_both(self):
        from costflow.services.contract_index import _dedup_ledger_contracts

        # 同供应商+同工种+同金额但**不同地址**(归一后规范名不同)→ 合法两份合同, 绝不并。
        a = _contract("a", "Foundation", "Valnor", "03-30-0000", 426000.0, proj="63 Irving Ave")
        b = _contract("b", "Foundation", "Valnor", "03-30-0000", 426000.0, proj="61 Irving Ave")
        out = _dedup_ledger_contracts([a, b])
        self.assertEqual(len(out), 2)


if __name__ == "__main__":
    unittest.main()
