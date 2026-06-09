"""动态成本大改造 II — M2: contract_incurred_amount 每(合同,Code)取大口径 (R16)。"""

import unittest

from costflow.cost_rollup import contract_incurred_amount


class _SR:
    """最小 SplitRow 替身(leaf_items 只读 row_id/parent_row_id/split_amount)。"""

    def __init__(self, row_id, split_amount, parent_row_id=None):
        self.row_id = row_id
        self.split_amount = split_amount
        self.parent_row_id = parent_row_id


def _bucket(*rows):
    return [(None, r) for r in rows]


def _contract(cid, amount, code):
    return {"contract_id": cid, "amount": amount, "cost_code": code}


class ContractIncurredMaxTest(unittest.TestCase):
    def test_ledger_greater_than_flow_uses_ledger(self):
        bucket = _bucket(_SR("r1", 300), _SR("r2", 300))
        cbr = {"r1": _contract("C1", 1000, "X"), "r2": _contract("C1", 1000, "X")}
        # 台账 1000 > 流程 600 → 取 1000
        self.assertEqual(contract_incurred_amount(bucket, cbr), 1000.0)

    def test_flow_greater_than_ledger_uses_flow(self):
        bucket = _bucket(_SR("r1", 300), _SR("r2", 300))
        cbr = {"r1": _contract("C1", 400, "X"), "r2": _contract("C1", 400, "X")}
        # 流程 600 > 台账 400 → 取 600(实际超付以流程为准)
        self.assertEqual(contract_incurred_amount(bucket, cbr), 600.0)

    def test_two_contracts_same_code_each_max_then_sum(self):
        bucket = _bucket(_SR("r1", 50), _SR("r2", 80))
        cbr = {"r1": _contract("C1", 100, "X"), "r2": _contract("C2", 30, "X")}
        # max(100,50) + max(30,80) = 100 + 80 = 180
        self.assertEqual(contract_incurred_amount(bucket, cbr), 180.0)

    def test_uncontracted_only_sums_leaf_splits(self):
        bucket = _bucket(_SR("r1", 100), _SR("r2", 50))
        self.assertEqual(contract_incurred_amount(bucket, {}), 150.0)

    def test_mix_contract_and_uncontracted(self):
        bucket = _bucket(_SR("r1", 200), _SR("r2", 70))
        cbr = {"r1": _contract("C1", 500, "X")}
        # max(500,200) + 70(无合同) = 570
        self.assertEqual(contract_incurred_amount(bucket, cbr), 570.0)

    def test_rollup_same_contract_different_codes_keyed_separately(self):
        # 父码 rollup: 同一合同覆盖两个子码, 各 (合同,码) 分别取大。
        bucket = _bucket(_SR("r1", 40), _SR("r2", 90))
        cbr = {
            "r1": _contract("C1", 100, "A"),  # max(100,40)=100
            "r2": _contract("C1", 50, "B"),  # max(50,90)=90
        }
        self.assertEqual(contract_incurred_amount(bucket, cbr), 190.0)


if __name__ == "__main__":
    unittest.main()
