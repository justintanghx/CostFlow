"""合同口径 S3(owner 2026-06-20): 承诺口径 = 每叶子码 max(合同承诺额, 该码实付)。

contract_incurred_amount 第三参 commitment_by_code 不为 None 时走新口径: 已签未付计全额(无流程合同也计)、
流程实付与承诺逐码取大不双计、各码加性(明细==合计)。None ⇒ 旧口径不变。
"""

import unittest

from costflow.cost_rollup import contract_incurred_amount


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


class CommitmentCaliberTest(unittest.TestCase):
    def test_commitment_gt_paid_counts_commitment(self):
        # 承诺 65,660 > 实付 10,000 → 计承诺(已签未付差额也算)。
        got = contract_incurred_amount(
            _bucket(("r1", "06-11-0030", 10000.0)), {}, commitment_by_code={"06-11-0030": 65660.0}
        )
        self.assertEqual(got, 65660.0)

    def test_no_flow_contract_counts_full(self):
        # 无流程合同(实付 0)→ 计全额承诺(Stucco 88万实付$0 也计 88万)。
        got = contract_incurred_amount([], {}, commitment_by_code={"07-24-0000": 33115.0})
        self.assertEqual(got, 33115.0)

    def test_paid_gt_commitment_counts_paid(self):
        # 实付 50,000 > 承诺 40,000 → 取大计实付(超付), 不是相加 90,000。
        got = contract_incurred_amount(
            _bucket(("r1", "X-Y-0030", 50000.0)), {}, commitment_by_code={"X-Y-0030": 40000.0}
        )
        self.assertEqual(got, 50000.0)

    def test_additive_across_codes(self):
        # 各码独立: A 承诺500>实付100→500; B 无承诺实付200→200; C 无流程承诺300→300。Σ=1000。
        got = contract_incurred_amount(
            _bucket(("r1", "A", 100.0), ("r2", "B", 200.0)),
            {},
            commitment_by_code={"A": 500.0, "C": 300.0},
        )
        self.assertEqual(got, 1000.0)

    def test_none_keeps_old_behavior(self):
        # commitment_by_code=None → 旧逐(合同,码)口径: 无合同 → 纯实付求和。
        got = contract_incurred_amount(_bucket(("r1", "A", 100.0), ("r2", "B", 200.0)), {})
        self.assertEqual(got, 300.0)


if __name__ == "__main__":
    unittest.main()
