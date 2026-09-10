"""动态成本大改造 II — M1: 合同台账两层嵌套拆分纯函数。

``recognize_contract_scope`` 多码识别 + ``rebuild_contract_lines`` 平均预填/保留用户编辑/
项目增删联动。无 Qt / 无 DB。
"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_contract_scope
from costflow.services.contract_ledger_split import (
    area_weighted_amounts,
    equal_split,
    rebuild_contract_lines,
    reconcile_effective_contract_line_amounts,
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
        self.assertEqual(autos[0].split_amount, 0.0)

    def test_manual_override_only_leaves_residual_for_automatic_rows(self):
        existing = [
            {
                "id": "L1",
                "project_id": "S0001",
                "scope_cost_code": "22-05-0030",
                "split_amount": 300.0,
                "user_edited": True,
            }
        ]
        specs = rebuild_contract_lines(
            ["S0001"], ["22-00-0000", "22-10-0000"], 500.0, existing
        )
        self.assertEqual(sum(s.split_amount for s in specs), 500.0)
        self.assertEqual(
            [s.split_amount for s in specs if not s.user_edited],
            [100.0, 100.0],
        )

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

    def test_allow_auto_false_keeps_only_user_lines(self):
        existing = [
            {
                "id": "U1",
                "project_id": "S0001",
                "scope_cost_code": "03-31-0010",
                "split_amount": 250.0,
                "user_edited": True,
            },
            {
                "id": "A1",
                "project_id": "S0001",
                "scope_cost_code": "03-31-0020",
                "split_amount": 100.0,
                "user_edited": False,
            },
        ]
        specs = rebuild_contract_lines(
            ["S0001"], ["03-31-0010", "03-31-0020"], 500.0, existing, allow_auto=False
        )
        self.assertEqual([s.line_id for s in specs], ["U1"])


class AreaWeightedAmountsTest(unittest.TestCase):
    """owner 反馈4 决策①: 多项目合同金额按建筑面积比例分摊。"""

    def test_split_by_area_proportion(self):
        out = area_weighted_amounts(1000.0, ["A", "B"], {"A": 3000, "B": 1000})
        self.assertEqual(out["A"], 750.0)  # 3000/4000
        self.assertEqual(out["B"], 250.0)  # 末项吸收余数
        self.assertAlmostEqual(out["A"] + out["B"], 1000.0, places=2)

    def test_missing_area_falls_back_to_equal(self):
        out = area_weighted_amounts(100.0, ["A", "B"], {})  # 面积全缺 → 平均
        self.assertEqual(out["A"], 50.0)
        self.assertEqual(out["B"], 50.0)

    def test_partial_missing_area_falls_back_to_equal(self):
        # item23: 只要有任一项目缺面积就整体平均(不让缺面积项目按比例得 0)。
        out = area_weighted_amounts(1000.0, ["A", "B"], {"A": 3000, "B": 0})
        self.assertEqual(out["A"], 500.0)
        self.assertEqual(out["B"], 500.0)

    def test_none_amount_gives_none(self):
        out = area_weighted_amounts(None, ["A", "B"], {"A": 1, "B": 1})
        self.assertEqual(out, {"A": None, "B": None})


class RebuildWithAreaWeightTest(unittest.TestCase):
    def test_area_weighted_two_projects_one_code(self):
        # 1 码, 2 项目, 面积 3:1 → 金额按 3:1 分到各项目(组内单码=全额)。
        specs = rebuild_contract_lines(
            ["P1", "P2"],
            ["06-11-0010"],
            800.0,
            [],
            area_by_project={"P1": 3000, "P2": 1000},
        )
        by_p = {s.project_id: s.split_amount for s in specs}
        self.assertEqual(by_p["P1"], 600.0)  # 800*3/4
        self.assertEqual(by_p["P2"], 200.0)

    def test_area_weighted_within_project_equal_across_codes(self):
        # 2 码 × 2 项目, 面积 1:1 → 各项目 400, 项目内两码各 200。
        specs = rebuild_contract_lines(
            ["P1", "P2"],
            ["03-31-0010", "03-31-0020"],
            800.0,
            [],
            area_by_project={"P1": 1000, "P2": 1000},
        )
        self.assertAlmostEqual(sum(s.split_amount for s in specs), 800.0, places=2)
        p1 = [s.split_amount for s in specs if s.project_id == "P1"]
        self.assertEqual(sorted(p1), [200.0, 200.0])

    def test_none_area_param_keeps_equal_behaviour(self):
        # 不传 area_by_project → 旧平均行为(回归保护)。
        specs = rebuild_contract_lines(["P1", "P2"], ["06-11-0010"], 800.0, [])
        self.assertEqual(sorted(s.split_amount for s in specs), [400.0, 400.0])

    def test_area_weighted_automatic_rows_only_receive_project_residual(self):
        specs = rebuild_contract_lines(
            ["P1", "P2"],
            ["06-11-0010"],
            800.0,
            [
                {
                    "id": "U1",
                    "project_id": "P1",
                    "scope_cost_code": "06-11-0099",
                    "split_amount": 500.0,
                    "user_edited": True,
                }
            ],
            area_by_project={"P1": 3000, "P2": 1000},
        )
        by_project = {}
        for spec in specs:
            by_project.setdefault(spec.project_id, 0.0)
            by_project[spec.project_id] += spec.split_amount
        self.assertEqual(by_project, {"P1": 600.0, "P2": 200.0})


class EffectiveContractLineAmountsTest(unittest.TestCase):
    def test_mixed_persisted_rows_preserve_explicit_overallocation(self):
        rows = reconcile_effective_contract_line_amounts(
            [
                {
                    "contract_id": "C1",
                    "contract_amount": 52000,
                    "line_id": "manual",
                    "split_amount": 52000,
                    "line_raw_json": '{"user_edited": true}',
                },
                {
                    "contract_id": "C1",
                    "contract_amount": 52000,
                    "line_id": "auto",
                    "split_amount": 52000,
                    "line_raw_json": '{"user_edited": false}',
                },
            ]
        )
        by_id = {row["line_id"]: row for row in rows}
        self.assertEqual(by_id["manual"]["split_amount"], 52000)
        self.assertEqual(by_id["auto"]["split_amount"], 52000)
        self.assertNotIn("source_split_amount", by_id["auto"])
        self.assertNotIn("split_amount_reconciled", by_id["auto"])

    def test_mixed_persisted_rows_preserve_explicit_underallocation(self):
        rows = reconcile_effective_contract_line_amounts(
            [
                {
                    "contract_id": "C1",
                    "contract_amount": 1000,
                    "line_id": "manual",
                    "split_amount": 400,
                    "line_raw_json": {"user_edited": True},
                },
                {
                    "contract_id": "C1",
                    "contract_amount": 1000,
                    "line_id": "auto-1",
                    "split_amount": 300,
                    "line_raw_json": {},
                },
                {
                    "contract_id": "C1",
                    "contract_amount": 1000,
                    "line_id": "auto-2",
                    "split_amount": 100,
                    "line_raw_json": {},
                },
            ]
        )
        by_id = {row["line_id"]: row for row in rows}
        self.assertEqual(by_id["auto-1"]["split_amount"], 300.0)
        self.assertEqual(by_id["auto-2"]["split_amount"], 100.0)
        self.assertEqual(sum(row["split_amount"] for row in rows), 800.0)


if __name__ == "__main__":
    unittest.main()
