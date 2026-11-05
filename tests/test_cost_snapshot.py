"""大改造III D-M1a/D-M2a: 成本快照装配(完整定格) + 成本预警(动态>预算) + 上期对比。"""

import unittest

from costflow.services.cost_snapshot import (
    SNAPSHOT_SCHEMA,
    build_cost_snapshot,
    compare_snapshots,
    patch_snapshot_budget,
    snapshot_overrun_rows,
    upgrade_snapshot_in_place,
)


def _amounts():
    # owner 2026-06-26 (560 报障): display 三列 = subject_amounts_by_code 的层级口径(二级算·三级空)。
    # 二级 06-11-0000 在预算内(待发生 40); 二级 33-70-0000 超支(超支 20); 一级 99-00-0000 无预算。
    return {
        "06-00-0000": {
            "budget": 0.0,
            "budget_display": 100.0,
            "incurred": 0.0,
            "unincurred_display": 40.0,
            "overrun_display": None,
            "surplus_display": None,
            "dynamic": 0.0,
            "dynamic_display": 100.0,
            "has_budget": False,
            "has_budget_display": True,
            "desc": "06 汇总",
        },
        "06-11-0000": {
            "budget": 100.0,
            "incurred": 60.0,
            "unincurred": 40.0,
            "unincurred_display": 40.0,
            "overrun_display": None,
            "surplus_display": None,
            "dynamic": 100.0,
            "has_budget": True,
            "desc": "钢筋",
        },
        "33-70-0000": {
            "budget": 50.0,
            "incurred": 70.0,
            "unincurred": 0.0,
            "unincurred_display": None,
            "overrun_display": 20.0,
            "surplus_display": None,
            "dynamic": 70.0,
            "has_budget": True,
            "desc": "电气",  # 动态70 > 预算50 → 超支 20
        },
        "33-00-0000": {
            "budget": 0.0,
            "budget_display": 50.0,
            "incurred": 0.0,
            "unincurred_display": None,
            "overrun_display": 20.0,
            "surplus_display": None,
            "dynamic": 0.0,
            "dynamic_display": 70.0,
            "has_budget": False,
            "has_budget_display": True,
            "desc": "33 汇总",
        },
        "99-00-0000": {
            "budget": 0.0,
            "incurred": 30.0,
            "dynamic": 30.0,
            "has_budget": False,
            "desc": "无预算项",  # 无预算 → 不预警
        },
    }


class BuildCostSnapshotTest(unittest.TestCase):
    def test_full_freeze_structure(self):
        snap = build_cost_snapshot(
            "P1",
            "560 Madrone",
            _amounts(),
            project_info={"building_area": 2000, "living_area": 1800},
            budget_version_id="V3",
            author="alice@x.com",
            captured_at="1700000000",
        )
        self.assertEqual(snap["schema"], SNAPSHOT_SCHEMA)
        self.assertEqual(snap["project_id"], "P1")
        self.assertEqual(snap["project_name"], "560 Madrone")
        self.assertEqual(snap["author"], "alice@x.com")
        self.assertEqual(snap["budget_version_id"], "V3")
        self.assertEqual(snap["project_info"]["building_area"], 2000)  # 项目信息冻结
        # codes 升序稳定
        self.assertEqual(
            [c["code"] for c in snap["codes"]],
            ["06-00-0000", "06-11-0000", "33-00-0000", "33-70-0000", "99-00-0000"],
        )
        # 待发生与超支只由 L1 拥有。零预算的 99 类 L1 已发生 30，
        # 因此它也按公式产生超支 30；总超支 = 20 + 30 = 50。
        self.assertEqual(snap["totals"]["budget"], 150.0)  # 100+50+0
        self.assertEqual(snap["totals"]["incurred"], 160.0)  # 60+70+30
        self.assertEqual(snap["totals"]["unincurred"], 40.0)
        self.assertEqual(snap["totals"]["overrun"], 50.0)
        self.assertEqual(snap["totals"]["dynamic"], 200.0)  # 已发生 160 + 待发生 40

    def test_empty_amounts(self):
        snap = build_cost_snapshot("P1", "x", {})
        self.assertEqual(snap["codes"], [])
        # owner 2026-06-24 大改造 v3: totals 含三列 (unincurred/overrun/surplus, 空快照都 0)
        self.assertEqual(
            snap["totals"],
            {
                "budget": 0.0,
                "incurred": 0.0,
                "dynamic": 0.0,
                "unincurred": 0.0,
                "overrun": 0.0,
                "surplus": 0.0,
            },
        )
        self.assertEqual(snap["project_info"], {})

    def test_formula_fields_are_rebuilt_from_l1_facts(self):
        amounts = {
            "01-00-0000": {
                "budget": 0.0,
                "incurred": 0.0,
                "unincurred_display": 100.0,  # 旧 L2 汇总值，不得被信任
                "dynamic": 0.0,
                "dynamic_display": 250.0,
                "has_budget": False,
            },
            "01-10-0000": {
                "budget": 100.0,
                "incurred": 150.0,
                "dynamic": 150.0,
                "has_budget": True,
            },
            "01-20-0000": {
                "budget": 100.0,
                "incurred": 0.0,
                "dynamic": 100.0,
                "has_budget": True,
            },
        }

        snap = build_cost_snapshot("P1", "mixed", amounts)
        by_code = {row["code"]: row for row in snap["codes"]}

        self.assertEqual(by_code["01-00-0000"]["unincurred"], 50.0)
        self.assertEqual(by_code["01-00-0000"]["dynamic"], 50.0)
        self.assertEqual(by_code["01-00-0000"]["dynamic_display"], 200.0)
        self.assertEqual(by_code["01-10-0000"]["dynamic"], 150.0)
        self.assertEqual(by_code["01-20-0000"]["dynamic"], 0.0)
        self.assertEqual(snap["totals"]["dynamic"], 200.0)
        self.assertEqual(
            sum(row["dynamic"] for row in snap["codes"]),
            snap["totals"]["dynamic"],
        )

    def test_schema_four_snapshot_remains_a_frozen_historical_formula(self):
        legacy = {
            "schema": 4,
            "codes": [{"code": "01-00-0000", "unincurred": 100.0, "dynamic": 100.0}],
            "totals": {"incurred": 150.0, "unincurred": 100.0, "dynamic": 250.0},
        }

        normalized = upgrade_snapshot_in_place(legacy)

        self.assertIs(normalized, legacy)
        self.assertEqual(normalized["schema"], 4)
        self.assertEqual(normalized["totals"]["dynamic"], 250.0)


class SnapshotOverrunTest(unittest.TestCase):
    def test_overrun_only_budgeted_codes_sorted(self):
        snap = build_cost_snapshot("P1", "x", _amounts())
        over = snapshot_overrun_rows(snap)
        # 超支只由一级科目拥有；零预算 L1 也按公式预警。
        self.assertEqual([r["code"] for r in over], ["99-00-0000", "33-00-0000"])
        self.assertEqual(over[0]["overrun"], 30.0)
        self.assertEqual(over[1]["overrun"], 20.0)

    def test_multiple_overruns_sorted_desc(self):
        amounts = {
            "01-00-0000": {
                "budget": 100.0,
                "budget_display": 100.0,
                "incurred": 130.0,
                "dynamic": 130.0,
                "dynamic_display": 130.0,
                "has_budget": True,
                "has_budget_display": True,
                "overrun_display": 30.0,
                "desc": "a",
            },
            "02-00-0000": {
                "budget": 100.0,
                "budget_display": 100.0,
                "incurred": 250.0,
                "dynamic": 250.0,
                "dynamic_display": 250.0,
                "has_budget": True,
                "has_budget_display": True,
                "overrun_display": 150.0,
                "desc": "b",
            },
        }
        over = snapshot_overrun_rows(build_cost_snapshot("P1", "x", amounts))
        self.assertEqual(
            [r["code"] for r in over], ["02-00-0000", "01-00-0000"]
        )
        self.assertEqual(over[0]["overrun"], 150.0)
        self.assertEqual(over[1]["overrun"], 30.0)


class PendingOverrideCascadeSnapshotTest(unittest.TestCase):
    def test_l2_override_cascades_until_a_locked_parent_and_l3_is_inert(self):
        base = {
            "01-00-0000": {
                "budget": 0.0,
                "incurred": 400.0,
                "has_budget": False,
            },
            "01-10-0000": {
                "budget": 0.0,
                "incurred": 300.0,
                "has_budget": False,
                "override": "600",
            },
            "01-10-0010": {
                "budget": 2000.0,
                "incurred": 1200.0,
                "has_budget": True,
                "override": "900",
            },
        }
        cascaded = build_cost_snapshot("P1", "x", base)
        by_code = {row["code"]: row for row in cascaded["codes"]}

        self.assertIsNone(by_code["01-10-0010"]["unincurred"])
        self.assertEqual(by_code["01-10-0000"]["unincurred"], 600.0)
        self.assertEqual(by_code["01-00-0000"]["unincurred"], 200.0)
        self.assertEqual(cascaded["totals"]["dynamic"], 2100.0)

        locked = dict(base)
        locked["01-00-0000"] = {**base["01-00-0000"], "override": "150"}
        frozen_parent = build_cost_snapshot("P1", "x", locked)
        frozen_by_code = {row["code"]: row for row in frozen_parent["codes"]}

        self.assertIsNone(frozen_by_code["01-10-0010"]["unincurred"])
        self.assertEqual(frozen_by_code["01-10-0000"]["unincurred"], 600.0)
        self.assertEqual(frozen_by_code["01-00-0000"]["unincurred"], 150.0)
        self.assertEqual(frozen_parent["totals"]["dynamic"], 2050.0)


class CompareSnapshotsTest(unittest.TestCase):
    def _snap(self, dyn_map):
        amounts = {
            c: {
                "budget": 0.0,
                "incurred": v,
                "dynamic": v,
                "has_budget": True,
                "desc": c,
            }
            for c, v in dyn_map.items()
        }
        return build_cost_snapshot("P1", "x", amounts)

    def test_delta_and_totals(self):
        cur = self._snap({"A": 120.0, "B": 50.0})
        prev = self._snap({"A": 100.0, "B": 80.0})
        cmp = compare_snapshots(cur, prev)
        self.assertTrue(cmp["has_previous"])
        by = {r["code"]: r for r in cmp["by_code"]}
        self.assertEqual(by["A"]["delta"], 20.0)  # 120-100
        self.assertEqual(by["B"]["delta"], -30.0)  # 50-80
        self.assertEqual(cmp["totals"]["dynamic_now"], 170.0)
        self.assertEqual(cmp["totals"]["dynamic_prev"], 180.0)
        self.assertEqual(cmp["totals"]["delta"], -10.0)

    def test_new_and_gone_codes(self):
        cur = self._snap({"A": 100.0, "C": 40.0})  # C 新增
        prev = self._snap({"A": 100.0, "B": 70.0})  # B 消失
        cmp = compare_snapshots(cur, prev)
        by = {r["code"]: r for r in cmp["by_code"]}
        self.assertEqual(sorted(by), ["A", "B", "C"])  # 两侧并集
        self.assertEqual(by["C"]["dynamic_prev"], 0.0)  # 新增码上次为0
        self.assertEqual(by["C"]["delta"], 40.0)
        self.assertEqual(by["B"]["dynamic_now"], 0.0)  # 消失码本次为0
        self.assertEqual(by["B"]["delta"], -70.0)

    def test_no_previous(self):
        cur = self._snap({"A": 100.0})
        cmp = compare_snapshots(cur, None)
        self.assertFalse(cmp["has_previous"])
        self.assertEqual(cmp["by_code"][0]["dynamic_prev"], 0.0)
        self.assertEqual(cmp["by_code"][0]["delta"], 100.0)
        self.assertEqual(cmp["totals"]["delta"], 100.0)


class PatchSnapshotBudgetTest(unittest.TestCase):
    """后评估独立选预算版本：冻结已发生，按新预算重算待发生、动态和一级偏差。"""

    def test_budget_replaced_dynamic_kept(self):
        snap = build_cost_snapshot("P1", "x", _amounts())  # 预算 100/50/0, 动态 100/70/30
        # 所选预算版本: 06-11-0000 预算改 999, 33-70-0000 改 0, 新增 07-21-0020 预算 200。
        budget_amounts = {
            "06-11-0000": {
                "budget": 999.0,
                "has_budget": True,
                "desc": "钢筋",
                "fee_category": "材料费",
            },
            "33-70-0000": {
                "budget": 0.0,
                "has_budget": False,
                "desc": "电气",
                "fee_category": "材料费",
            },
            "07-21-0020": {
                "budget": 200.0,
                "has_budget": True,
                "desc": "保温",
                "fee_category": "材料费",
            },
        }
        patched = patch_snapshot_budget(snap, budget_amounts)
        by = {c["code"]: c for c in patched["codes"]}
        # 预算按所选版本；已发生冻结，待发生和动态按新预算重新计算。
        self.assertEqual(by["06-11-0000"]["budget"], 999.0)
        self.assertEqual(by["06-11-0000"]["dynamic"], 60.0)
        self.assertEqual(by["06-00-0000"]["dynamic_display"], 999.0)
        self.assertEqual(by["33-70-0000"]["budget"], 0.0)
        self.assertEqual(by["33-70-0000"]["dynamic"], 70.0)
        # 预算独有码(快照没有)也并入，并补齐一级/二级展示行。
        self.assertEqual(by["07-21-0020"]["budget"], 200.0)
        self.assertEqual(by["07-21-0020"]["dynamic"], 0.0)
        self.assertEqual(by["07-00-0000"]["unincurred"], 200.0)
        self.assertEqual(by["07-00-0000"]["dynamic"], 200.0)
        # totals: 已发生冻结为160；新预算带来 06待发生939 + 07待发生200。
        self.assertEqual(patched["totals"]["budget"], 1199.0)
        self.assertEqual(patched["totals"]["incurred"], 160.0)
        self.assertEqual(patched["totals"]["unincurred"], 1139.0)
        self.assertEqual(patched["totals"]["dynamic"], 1299.0)
        self.assertEqual(
            sum(row["dynamic"] for row in patched["codes"]),
            patched["totals"]["dynamic"],
        )
        # 原快照不被改(返回新 dict)。
        self.assertEqual(snap["totals"]["budget"], 150.0)

    def test_empty_budget_amounts_zeroes_budget_keeps_dynamic(self):
        snap = build_cost_snapshot("P1", "x", _amounts())
        patched = patch_snapshot_budget(snap, {})
        self.assertEqual(patched["totals"]["budget"], 0.0)  # 所选版本无预算 → 预算清零
        self.assertEqual(patched["totals"]["unincurred"], 0.0)
        self.assertEqual(patched["totals"]["dynamic"], 160.0)


if __name__ == "__main__":
    unittest.main()
