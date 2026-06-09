"""动态成本大改造 II — M1: 合同台账两层嵌套拆分纯函数。

``recognize_contract_scope`` 多码识别 + ``rebuild_contract_lines`` 平均预填/保留用户编辑/
项目增删联动。无 Qt / 无 DB。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_contract_scope
from costflow.services.contract_ledger_split import (
    equal_split,
    rebuild_contract_lines,
)


def _index():
    return CostCodeIndex(
        [
            CostCodeEntry("03-31-0010", "Slab on grade Labor", desc_zh="板式基础 人工"),
            CostCodeEntry("03-31-0020", "Slab on grade Material", desc_zh="板式基础 材料"),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架 人工"),
        ]
    )


class RecognizeContractScopeTest(unittest.TestCase):
    def test_multiple_codes_from_comma_separated_scope(self):
        idx = _index()
        out = recognize_contract_scope("Slab on grade Labor, Slab on grade Material", idx)
        self.assertEqual([c for c, _ in out], ["03-31-0010", "03-31-0020"])

    def test_plus_separated_scope(self):
        idx = _index()
        out = recognize_contract_scope("Framing Labor + Slab on grade Labor", idx)
        self.assertEqual({c for c, _ in out}, {"06-11-0010", "03-31-0010"})

    def test_single_scope_one_code(self):
        idx = _index()
        out = recognize_contract_scope("Framing Labor", idx)
        self.assertEqual([c for c, _ in out], ["06-11-0010"])

    def test_unrecognized_scope_returns_empty(self):
        idx = _index()
        self.assertEqual(recognize_contract_scope("完全不相关的描述xyz", idx), [])
        self.assertEqual(recognize_contract_scope("", idx), [])

    def test_dedupes_repeated_codes(self):
        idx = _index()
        out = recognize_contract_scope("Framing Labor, Framing Labor", idx)
        self.assertEqual([c for c, _ in out], ["06-11-0010"])


class EqualSplitTest(unittest.TestCase):
    def test_exact_sum_with_remainder_on_last(self):
        parts = equal_split(100.0, 3)
        self.assertEqual(len(parts), 3)
        self.assertAlmostEqual(sum(parts), 100.0, places=2)
        self.assertEqual(parts[0], 33.33)
        self.assertEqual(parts[-1], round(100.0 - 33.33 * 2, 2))

    def test_none_amount(self):
        self.assertEqual(equal_split(None, 2), [None, None])

    def test_zero_n(self):
        self.assertEqual(equal_split(100.0, 0), [])


class RebuildContractLinesTest(unittest.TestCase):
    def test_one_contract_three_projects_two_codes_six_leaves_equal_split(self):
        specs = rebuild_contract_lines(
            ["S0001", "S0002", "S0003"], ["03-31-0010", "03-31-0020"], 600.0, []
        )
        self.assertEqual(len(specs), 6)
        # 每个项目两码
        keys = {(s.project_id, s.scope_cost_code) for s in specs}
        self.assertEqual(
            keys,
            {(p, c) for p in ("S0001", "S0002", "S0003") for c in ("03-31-0010", "03-31-0020")},
        )
        self.assertAlmostEqual(sum(s.split_amount for s in specs), 600.0, places=2)
        self.assertTrue(all(not s.user_edited for s in specs))

    def test_no_codes_one_empty_row_per_project(self):
        specs = rebuild_contract_lines(["S0001", "S0002"], [], 300.0, [])
        self.assertEqual(len(specs), 2)
        self.assertEqual({s.project_id for s in specs}, {"S0001", "S0002"})
        self.assertTrue(all(s.scope_cost_code == "" for s in specs))
        self.assertAlmostEqual(sum(s.split_amount for s in specs), 300.0, places=2)

    def test_preserves_user_edited_line(self):
        existing = [
            {
                "id": "L1",
                "project_id": "S0001",
                "scope_cost_code": "03-31-0010",
                "split_amount": 999.0,
                "user_edited": True,
            }
        ]
        specs = rebuild_contract_lines(["S0001"], ["03-31-0010", "03-31-0020"], 400.0, existing)
        kept = [s for s in specs if s.line_id == "L1"]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].split_amount, 999.0)  # 用户值不被重算覆盖
        self.assertTrue(kept[0].user_edited)
        # 另一码自动补一行
        autos = [s for s in specs if not s.user_edited]
        self.assertEqual(len(autos), 1)
        self.assertEqual(autos[0].scope_cost_code, "03-31-0020")

    def test_no_codes_does_not_duplicate_user_line_for_same_project(self):
        existing = [
            {
                "id": "L1",
                "project_id": "S0001",
                "scope_cost_code": "06-11-0010",
                "split_amount": 100.0,
                "user_edited": True,
            }
        ]
        specs = rebuild_contract_lines(["S0001", "S0002"], [], 300.0, existing)
        # S0001 已有用户行 → 不再补空行; S0002 补一空行。
        self.assertEqual(len(specs), 2)
        s1 = [s for s in specs if s.project_id == "S0001"]
        s2 = [s for s in specs if s.project_id == "S0002"]
        self.assertEqual(len(s1), 1)
        self.assertEqual(s1[0].scope_cost_code, "06-11-0010")
        self.assertEqual(len(s2), 1)
        self.assertEqual(s2[0].scope_cost_code, "")

    def test_removing_project_drops_its_lines_including_user(self):
        existing = [
            {
                "id": "L1",
                "project_id": "S0003",
                "scope_cost_code": "03-31-0010",
                "split_amount": 50.0,
                "user_edited": True,
            }
        ]
        # S0003 不再被选 → 其行(连用户行)一并移除。
        specs = rebuild_contract_lines(["S0001"], ["03-31-0010"], 100.0, existing)
        self.assertEqual({s.project_id for s in specs}, {"S0001"})
        self.assertTrue(all(s.line_id != "L1" for s in specs))

    def test_reuses_existing_auto_line_id(self):
        existing = [
            {
                "id": "A1",
                "project_id": "S0001",
                "scope_cost_code": "03-31-0010",
                "split_amount": 10.0,
                "user_edited": False,
            }
        ]
        specs = rebuild_contract_lines(["S0001"], ["03-31-0010"], 100.0, existing)
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0].line_id, "A1")  # 复用既有自动行 id
        self.assertEqual(specs[0].split_amount, 100.0)  # 但金额按新平均刷新


if __name__ == "__main__":
    unittest.main()
