"""大改造III D-M1a: 成本快照装配(完整定格) + 成本预警(动态>预算)。"""

import unittest

from costflow.services.cost_snapshot import build_cost_snapshot, snapshot_overrun_rows


def _amounts():
    return {
        "06-11-0010": {
            "budget": 100.0,
            "incurred": 60.0,
            "unincurred": 40.0,
            "dynamic": 100.0,
            "has_budget": True,
            "desc": "钢筋",
        },
        "33-70-0000": {
            "budget": 50.0,
            "incurred": 70.0,
            "unincurred": 0.0,
            "dynamic": 70.0,
            "has_budget": True,
            "desc": "电气",  # 动态70 > 预算50 → 超支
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
        self.assertEqual(snap["schema"], 1)
        self.assertEqual(snap["project_id"], "P1")
        self.assertEqual(snap["project_name"], "560 Madrone")
        self.assertEqual(snap["author"], "alice@x.com")
        self.assertEqual(snap["budget_version_id"], "V3")
        self.assertEqual(snap["project_info"]["building_area"], 2000)  # 项目信息冻结
        # codes 升序稳定
        self.assertEqual(
            [c["code"] for c in snap["codes"]], ["06-11-0010", "33-70-0000", "99-00-0000"]
        )
        # totals = 各码合计
        self.assertEqual(snap["totals"]["budget"], 150.0)  # 100+50+0
        self.assertEqual(snap["totals"]["incurred"], 160.0)  # 60+70+30
        self.assertEqual(snap["totals"]["dynamic"], 200.0)  # 100+70+30

    def test_empty_amounts(self):
        snap = build_cost_snapshot("P1", "x", {})
        self.assertEqual(snap["codes"], [])
        self.assertEqual(snap["totals"], {"budget": 0.0, "incurred": 0.0, "dynamic": 0.0})
        self.assertEqual(snap["project_info"], {})


class SnapshotOverrunTest(unittest.TestCase):
    def test_overrun_only_budgeted_codes_sorted(self):
        snap = build_cost_snapshot("P1", "x", _amounts())
        over = snapshot_overrun_rows(snap)
        # 仅 33-70-0000 超支(70>50); 钢筋 100==100 不算超; 无预算项不预警
        self.assertEqual([r["code"] for r in over], ["33-70-0000"])
        self.assertEqual(over[0]["overrun"], 20.0)

    def test_multiple_overruns_sorted_desc(self):
        amounts = {
            "A": {"budget": 100.0, "dynamic": 130.0, "has_budget": True, "desc": "a"},
            "B": {"budget": 100.0, "dynamic": 250.0, "has_budget": True, "desc": "b"},
        }
        over = snapshot_overrun_rows(build_cost_snapshot("P1", "x", amounts))
        self.assertEqual([r["code"] for r in over], ["B", "A"])  # 超支额降序
        self.assertEqual(over[0]["overrun"], 150.0)
        self.assertEqual(over[1]["overrun"], 30.0)


if __name__ == "__main__":
    unittest.main()
