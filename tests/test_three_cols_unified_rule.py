"""Financial contract guards for overlapping Cost Code scope facts.

Pending defaults to ``max(scope budget - scope incurred, 0)`` on L1/L2.
Current L3 pending, overrun and surplus display blank under the existing rule
in docs/FORECAST_LEVELS.md; historical L3 locks do not enter live forecasts.
L2 locks cascade only to unlocked L1; a manual L1 remains locked. Only L1
owns project footer totals, so overlapping levels are not counted again.
This file does not redefine editing permissions or historical write behavior.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from costflow.cost_rollup import (
    code_level,
    compute_three_cols,
    sum_three_cols,
    three_cols_by_level,
)
from costflow.db import Database
from costflow.services.cost_code_override_service import CostCodeOverrideService
from costflow.services.cost_snapshot import (
    SNAPSHOT_SCHEMA,
    build_cost_snapshot,
    upgrade_snapshot_in_place,
)


class ThreeColsFormulaTest(unittest.TestCase):
    def test_pending_is_numeric_zero_when_equal(self):
        un, ovr, sur = compute_three_cols(100, 100)
        self.assertEqual(un, 0.0)
        self.assertIsNone(ovr)
        self.assertIsNone(sur)

    def test_default_pending_is_never_negative(self):
        self.assertEqual(compute_three_cols(100, 100)[0], 0.0)
        self.assertEqual(compute_three_cols(200, 150)[0], 0.0)
        self.assertEqual(compute_three_cols(100, 150)[0], 50.0)  # budget > incurred

    def test_overrun_strict_gt_blank(self):
        self.assertIsNone(compute_three_cols(100, 100)[1])
        self.assertEqual(compute_three_cols(200, 150)[1], 50.0)  # dynamic 200 > budget 150

    def test_surplus_only_with_override(self):
        # 自动场景: 待发生填到预算 → dynamic=budget → 结余空(560 surplus=0 之因)。
        self.assertIsNone(compute_three_cols(50, 200)[2])  # budget 200 > incurred 50, 但待发生填满
        # 手改待发生压低 → dynamic 50+100=150 < budget 200 → 结余 50。
        self.assertEqual(compute_three_cols(50, 200, override_unincurred="100")[2], 50.0)

    def test_zero_budget_has_zero_pending_and_formula_overrun(self):
        un, ovr, sur = compute_three_cols(24016.01, 0)
        self.assertEqual(un, 0.0)
        self.assertEqual(ovr, 24016.01)
        self.assertIsNone(sur)

    def test_overrun_surplus_mutex(self):
        for inc, bud in [(100, 50), (50, 100), (100, 100), (0, 0)]:
            _, ovr, sur = compute_three_cols(inc, bud)
            self.assertFalse((ovr or 0) > 0 and (sur or 0) > 0)

    def test_legacy_blank_unincurred_override_restores_default(self):
        un, ovr, sur = compute_three_cols(50, 200, override_unincurred="")
        self.assertEqual(un, 150.0)
        self.assertIsNone(ovr)
        self.assertIsNone(sur)

    def test_legacy_blank_unincurred_with_zero_budget_restores_default(self):
        self.assertEqual(compute_three_cols(50, 0, override_unincurred=""), (0.0, 50.0, None))

    def test_explicit_zero_override_is_zero_not_blank(self):
        # 显式 0 是覆盖；这里只对比历史遗留的空串输入。
        un, ovr, sur = compute_three_cols(50, 200, override_unincurred="0")
        self.assertEqual(un, 0.0)
        self.assertEqual(sur, 150.0)


class CodeLevelTest(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(code_level("06-00-0000"), 1)
        self.assertEqual(code_level("06-11-0000"), 2)
        self.assertEqual(code_level("06-11-0010"), 3)
        self.assertEqual(code_level("04-1400"), 0)  # 非标准
        self.assertEqual(code_level("(未分类)"), 0)


class SumThreeColsTest(unittest.TestCase):
    def test_none_aware(self):
        # 全 None 该列保 None; 否则 None 当 0 加。
        u, o, s = sum_three_cols([(None, None, None), (None, 30.0, None)])
        self.assertIsNone(u)
        self.assertEqual(o, 30.0)
        self.assertIsNone(s)
        u2, _, _ = sum_three_cols([(300.0, None, None), (200.0, None, None)])
        self.assertEqual(u2, 500.0)


class LevelRollupTest(unittest.TestCase):
    """L1/L2 own scope forecasts; L3 keeps incurred without forecast values."""

    def test_screenshot_leaf_shows_400_overrun_and_parent_uses_net_balance(self):
        result = three_cols_by_level(
            {"01-45-0020": 17442.30},
            {"01-45-0020": 24360.00},
            unincurred_override_by_code={"01-45-0020": 7317.70},
        )
        self.assertEqual(result["01-45-0020"], (None, None, None, 17442.30))
        result = three_cols_by_level(
            {"01-45-0020": 1400, "01-45-0030": 700, "01-45-0000": 2100},
            {"01-45-0020": 1000, "01-45-0030": 1000, "01-45-0000": 2000},
            unincurred_override_by_code={"01-45-0030": 0},
        )
        self.assertEqual(result["01-45-0020"][1:3], (None, None))
        self.assertEqual(result["01-45-0030"][1:3], (None, None))
        self.assertEqual(result["01-45-0000"][1:3], (100, None))

    def test_same_budget_envelope_is_not_recounted_across_levels(self):
        # One approved 2,000 budget envelope is displayed at every hierarchy
        # scope.  Direct costs at L2/L1 consume that same envelope; they must
        # never be added together. L3 retains its incurred cost without a
        # pending-cost forecast.
        out = three_cols_by_level(
            {
                "01-10-0010": 1200.0,
                "01-10-0000": 1500.0,
                "01-00-0000": 1900.0,
            },
            {
                "01-10-0010": 2000.0,
                "01-10-0000": 2000.0,
                "01-00-0000": 2000.0,
            },
        )

        self.assertEqual(out["01-10-0010"], (None, None, None, 1200.0))
        self.assertEqual(out["01-10-0000"], (500.0, None, None, 2000.0))
        self.assertEqual(out["01-00-0000"], (100.0, None, None, 2000.0))

    def test_manual_pending_cascades_up_until_a_manual_lock(self):
        incurred = {
            "01-10-0010": 1200.0,
            "01-10-0000": 1500.0,
            "01-00-0000": 1900.0,
        }
        budget = {code: 2000.0 for code in incurred}

        leaf_edit = three_cols_by_level(
            incurred,
            budget,
            unincurred_override_by_code={"01-10-0010": "900"},
        )
        # Old L3 history must not change its parent or the project forecast.
        self.assertIsNone(leaf_edit["01-10-0010"][0])
        self.assertEqual(leaf_edit["01-10-0000"][0], 500.0)
        self.assertEqual(leaf_edit["01-00-0000"][0], 100.0)

        middle_lock = three_cols_by_level(
            incurred,
            budget,
            unincurred_override_by_code={
                "01-10-0010": "900",
                "01-10-0000": "700",
            },
        )
        self.assertIsNone(middle_lock["01-10-0010"][0])
        self.assertEqual(middle_lock["01-10-0000"][0], 700.0)
        self.assertEqual(middle_lock["01-00-0000"][0], 300.0)

        root_lock = three_cols_by_level(
            incurred,
            budget,
            unincurred_override_by_code={
                "01-10-0010": "900",
                "01-10-0000": "700",
                "01-00-0000": "150",
            },
        )
        self.assertIsNone(root_lock["01-10-0010"][0])
        self.assertEqual(root_lock["01-10-0000"][0], 700.0)
        self.assertEqual(root_lock["01-00-0000"][0], 150.0)

        root_unlocked = three_cols_by_level(
            incurred,
            budget,
            unincurred_override_by_code={
                "01-10-0010": "900",
                "01-10-0000": "700",
                "01-00-0000": "",
            },
        )
        self.assertEqual(root_unlocked["01-00-0000"][0], 300.0)

    def test_l2_override_cascades_to_unlocked_l1_and_blank_restores_formula(self):
        out = three_cols_by_level(
            {
                "01-00-0000": 40.0,
                "01-10-0000": 40.0,
                "01-10-0010": 40.0,
            },
            {
                "01-00-0000": 100.0,
                "01-10-0000": 100.0,
                "01-10-0010": 100.0,
            },
            unincurred_override_by_code={
                "01-00-0000": "",
                "01-10-0000": "25",
            },
        )

        self.assertEqual(out["01-00-0000"], (25.0, None, 35.0, 65.0))
        self.assertEqual(out["01-10-0000"], (25.0, None, 35.0, 65.0))
        self.assertEqual(out["01-10-0010"], (None, None, None, 40.0))

    def test_each_standard_level_computes_its_scope_pending(self):
        out = three_cols_by_level(
            {"03-32-0000": 102425.65, "03-00-0000": 217905.65},
            {"03-32-0000": 115480.0, "03-00-0000": 250000.0},
            target_codes=["03-00-0000", "03-32-0000", "03-32-0010"],
        )
        self.assertEqual(out["03-32-0000"], (13054.35, None, None, 115480.0))
        self.assertEqual(out["03-00-0000"], (32094.35, None, None, 250000.0))
        self.assertEqual(out["03-32-0010"], (None, None, None, 0.0))

    def test_overrun_surfaces_at_each_subject_level(self):
        out = three_cols_by_level(
            {"07-40-0000": 36794.83, "07-00-0000": 36794.83},
            {"07-40-0000": 31539.75, "07-00-0000": 31539.75},
            target_codes=["07-00-0000"],
        )
        self.assertEqual(out["07-40-0000"], (0.0, 5255.08, None, 36794.83))
        self.assertEqual(out["07-00-0000"], (0.0, 5255.08, None, 36794.83))

    def test_zero_budget_l1_reports_formula_overrun(self):
        out = three_cols_by_level(
            {"09-60-0000": 24016.01, "09-00-0000": 24016.01},
            {},
            target_codes=["09-00-0000"],
        )
        self.assertEqual(out["09-60-0000"], (0.0, 24016.01, None, 24016.01))
        self.assertEqual(out["09-00-0000"], (0.0, 24016.01, None, 24016.01))

    def test_distinct_l1_categories_preserve_both_overrun_and_surplus(self):
        out = three_cols_by_level(
            {
                "01-10-0000": 150.0,
                "01-00-0000": 150.0,
                "06-10-0000": 50.0,
                "06-00-0000": 50.0,
            },
            {
                "01-10-0000": 100.0,
                "01-00-0000": 100.0,
                "06-10-0000": 100.0,
                "06-00-0000": 100.0,
            },
            unincurred_override_by_code={"06-00-0000": "0"},
        )

        self.assertEqual(out["01-00-0000"][1:3], (50.0, None))
        self.assertEqual(out["06-00-0000"][1:3], (None, 50.0))
        self.assertEqual(out["01-10-0000"][1:3], (50.0, None))
        self.assertEqual(out["06-10-0000"][1:3], (None, None))

    def test_l1_surplus_uses_own_budget_and_dynamic_not_child_sum(self):
        out = three_cols_by_level(
            {"03-00-0000": 115480.0, "03-32-0000": 0.0},
            {"03-00-0000": 115480.0, "03-32-0000": 115480.0},
            unincurred_override_by_code={"03-32-0000": ""},
            target_codes=["03-00-0000", "03-32-0000"],
        )
        self.assertEqual(out["03-32-0000"], (115480.0, None, None, 115480.0))
        self.assertEqual(out["03-00-0000"], (0.0, None, None, 115480.0))

    def test_missing_l1_budget_is_numeric_zero(self):
        out = three_cols_by_level({"09-00-0000": 62.0}, {}, target_codes=["09-00-0000"])
        self.assertEqual(out["09-00-0000"], (0.0, 62.0, None, 62.0))

    def test_explicit_zero_l1_budget_can_show_overrun(self):
        out = three_cols_by_level(
            {"09-00-0000": 62.0},
            {"09-00-0000": 0.0},
            budget_presence_by_code={"09-00-0000": True},
            target_codes=["09-00-0000"],
        )
        self.assertEqual(out["09-00-0000"], (0.0, 62.0, None, 62.0))

    def test_direct_l1_budget_uses_descendant_incurred_when_l2_has_no_budget(self):
        out = three_cols_by_level(
            {"09-00-0000": 20.0, "09-60-0000": 20.0},
            {"09-00-0000": 100.0, "09-60-0000": 0.0},
            budget_presence_by_code={
                "09-00-0000": True,
                "09-60-0000": False,
            },
            target_codes=["09-00-0000", "09-60-0000"],
        )
        self.assertEqual(out["09-60-0000"], (0.0, 20.0, None, 20.0))
        self.assertEqual(out["09-00-0000"], (80.0, None, None, 100.0))

    def test_l1_and_l2_display_the_same_scope_without_summing_each_other(self):
        out = three_cols_by_level(
            {"07-00-0000": 300.0, "07-24-0000": 300.0},
            {"07-00-0000": 1000.0, "07-24-0000": 1000.0},
            target_codes=["07-00-0000", "07-24-0010"],
        )
        self.assertEqual(out["07-24-0000"], (700.0, None, None, 1000.0))
        self.assertEqual(out["07-00-0000"], (700.0, None, None, 1000.0))
        self.assertEqual(out["07-24-0010"], (None, None, None, 0.0))

    def test_l1_override_locks_only_l1_and_does_not_push_down(self):
        # 一级手改待发生只锁定一级；二级仍显示自己的范围公式，绝不向下反推。
        out = three_cols_by_level(
            {"06-11-0000": 100.0, "06-00-0000": 100.0},
            {"06-11-0000": 1000.0, "06-00-0000": 1000.0},
            unincurred_override_by_code={"06-00-0000": "250"},
            target_codes=["06-00-0000", "06-11-0000"],
        )
        self.assertEqual(out["06-00-0000"][0], 250.0)  # 一级用 override
        self.assertEqual(out["06-11-0000"], (900.0, None, None, 1000.0))


class ThreeStateCascadeTest(unittest.TestCase):
    """Local override service preserves independent hierarchy locks."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = Database(self.path)
        self.service = CostCodeOverrideService(self.db)

    def tearDown(self):
        try:
            self.db.close()
        except Exception:
            pass
        try:
            os.unlink(self.path)
        except (OSError, PermissionError):
            pass

    def test_l1_pending_override_is_persisted(self):
        self.service.set_parent(
            "P1", "09-00-0000", "unincurred", "500", all_descendants=["09-02-0000", "09-29-0000"]
        )
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertEqual(snap["cc-09-00-0000"]["subject_unincurred_dynamic_cost"], "500")

    def test_l2_pending_is_active_and_l3_history_is_retained_but_not_editable(self):
        self.service.set_leaf("P1", "09-02-0000", "unincurred", "77")
        # Seed a historical row through the storage layer, not the current editor.
        self.service.dao.upsert("local", "P1", "09-02-0010", "unincurred", override_value="33")
        historical = dict(self.service.dao.get("local", "P1", "09-02-0010", "unincurred"))
        with self.assertRaisesRegex(ValueError, "only on a standard L1/L2"):
            self.service.set_leaf("P1", "09-02-0010", "unincurred", "99")
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertEqual(
            snap["cc-09-02-0000"]["subject_unincurred_dynamic_cost"], "77"
        )
        self.assertNotIn("cc-09-02-0010", snap)
        self.assertEqual(self.service.dao.get("local", "P1", "09-02-0010", "unincurred"), historical)
        with self.assertRaisesRegex(ValueError, "formula output"):
            self.service.set_parent(
                "P1", "09-00-0000", "incurred", "10", all_descendants=[]
            )

    def test_numeric_zero_is_a_pending_override_not_a_clear(self):
        self.service.set_parent(
            "P1",
            "09-00-0000",
            "unincurred",
            0,
            all_descendants=["09-02-0000"],
        )

        stored = self.service.get("P1", "09-00-0000", "unincurred")
        self.assertIsNotNone(stored)
        self.assertEqual(float(stored), 0.0)


class SnapshotTest(unittest.TestCase):
    def test_snapshot_totals_sum_l1_once(self):
        # 两二级码: 09-02-0000 在预算内(待发生 700); 09-29-0000 超支(超支 50)。合计 = Σ二级。
        amounts = {
            "09-00-0000": {
                "budget": 0.0,
                "incurred": 0.0,
                "dynamic": 0.0,
                "has_budget": False,
                "desc": "All 09",
                "unincurred_display": 700.0,
                "overrun_display": 50.0,
                "surplus_display": None,
            },
            "09-02-0000": {
                "budget": 1000.0,
                "incurred": 300.0,
                "dynamic": 1000.0,
                "has_budget": True,
                "desc": "A",
                "unincurred_display": 700.0,
                "overrun_display": None,
                "surplus_display": None,
            },
            "09-29-0000": {
                "budget": 100.0,
                "incurred": 150.0,
                "dynamic": 150.0,
                "has_budget": True,
                "desc": "B",
                "unincurred_display": None,
                "overrun_display": 50.0,
                "surplus_display": None,
            },
        }
        snap = build_cost_snapshot("P1", "Demo", amounts)
        self.assertEqual(snap["schema"], SNAPSHOT_SCHEMA)
        by = {c["code"]: c for c in snap["codes"]}
        self.assertEqual(by["09-02-0000"]["unincurred"], 700.0)
        self.assertEqual(by["09-29-0000"]["overrun"], 50.0)
        self.assertIsNone(by["09-00-0000"]["overrun"])
        self.assertEqual(snap["totals"]["unincurred"], 650.0)
        self.assertEqual(snap["totals"]["overrun"], 0.0)
        self.assertEqual(snap["totals"]["dynamic"], 1100.0)

    def test_legacy_snapshot_backfill(self):
        legacy = {
            "schema": 2,
            "project_id": "P1",
            "project_name": "Old",
            "codes": [
                {
                    "code": "09-02-0010",
                    "desc": "X",
                    "budget": 1000.0,
                    "incurred": 300.0,
                    "dynamic": 1000.0,
                    "has_budget": True,
                },
            ],
            "totals": {
                "budget": 1000.0,
                "incurred": 300.0,
                "dynamic": 1000.0,
                "unincurred": 999.0,
            },
        }
        upgraded = upgrade_snapshot_in_place(legacy)
        self.assertTrue(upgraded.get("schema_upgraded_at_read"))
        # Pre-v4 history retains its former formula in schema5, rather than
        # being relabelled as a new schema7 snapshot (BUDGET_SOURCE_AUTHORITY).
        self.assertEqual(upgraded["schema"], 5)
        by = {c["code"]: c for c in upgraded["codes"]}
        self.assertEqual(by["09-00-0000"]["unincurred"], 700.0)
        self.assertEqual(by["09-02-0000"]["unincurred"], 700.0)
        self.assertEqual(by["09-02-0010"]["unincurred"], 700.0)
        self.assertEqual(upgraded["totals"]["unincurred"], 700.0)
        stable = repr(upgraded)
        self.assertIs(upgrade_snapshot_in_place(upgraded), upgraded)
        self.assertEqual(repr(upgraded), stable)

    def test_legacy_explicit_zero_budget_builds_l1_overrun_owner(self):
        legacy = {
            "schema": 3,
            "codes": [
                {
                    "code": "01-10-0010",
                    "budget": 0.0,
                    "incurred": 25.0,
                    "dynamic": 25.0,
                    "has_budget": True,
                }
            ],
            "totals": {"budget": 0.0, "incurred": 25.0, "dynamic": 25.0},
        }

        upgraded = upgrade_snapshot_in_place(legacy)
        by = {c["code"]: c for c in upgraded["codes"]}

        self.assertEqual(by["01-00-0000"]["overrun"], 25.0)
        self.assertIsNone(by["01-10-0000"]["overrun"])
        self.assertIsNone(by["01-10-0010"]["overrun"])
        self.assertEqual(upgraded["totals"]["overrun"], 25.0)


class Real560RegressionTest(unittest.TestCase):
    """Use worked 560 rows to verify scope displays and L1-only totals."""

    def test_grand_totals_match(self):
        # (二级码, rolled预算, rolled已发生) —— 取自 560 真实导出(预算列/已发生列)。代表性子集即可验合计公式。
        rows = [
            ("01-51-0000", 4186.18, 1205.11),
            ("01-52-0000", 1350.0, 1843.64),  # 超支 493.64
            ("03-32-0000", 115480.0, 102425.65),  # 待发生 13054.35
            ("06-11-0000", 81854.61, 57114.56),  # 待发生 24740.05
            ("07-40-0000", 31539.75, 36794.83),  # 超支 5255.08
            ("09-02-0000", 94619.25, 66210.99),
            ("11-31-0000", 29750.0, 19994.25),
            ("26-05-0000", 34407.0, 4823.81),
        ]
        rolled_inc = {c: i for c, _b, i in rows}
        rolled_bud = {c: b for c, b, _i in rows}
        for code, budget, incurred in rows:
            l1 = f"{code[:2]}-00-0000"
            rolled_inc[l1] = round(rolled_inc.get(l1, 0.0) + incurred, 2)
            rolled_bud[l1] = round(rolled_bud.get(l1, 0.0) + budget, 2)
        out = three_cols_by_level(rolled_inc, rolled_bud, target_codes=list(rolled_inc))
        self.assertEqual(out["03-32-0000"][0], 13054.35)
        self.assertEqual(out["06-11-0000"][0], 24740.05)
        self.assertEqual(out["03-00-0000"][0], 13054.35)
        self.assertEqual(out["06-00-0000"][0], 24740.05)
        self.assertEqual(out["07-40-0000"][1], 5255.08)
        self.assertEqual(out["01-52-0000"][1], 493.64)
        self.assertEqual(out["07-00-0000"][1], 5255.08)  # Roofing L1 超支
        self.assertIsNone(out["01-00-0000"][1])
        # 项目合计分别汇总一级超支与结余。
        l1_codes = [code for code in rolled_inc if code.endswith("-00-0000")]
        un, ovr, _sur = sum_three_cols(
            [(out[c][0], out[c][1], out[c][2]) for c in l1_codes]
        )
        self.assertEqual(
            un, round(2487.43 + 13054.35 + 24740.05 + 28408.26 + 9755.75 + 29583.19, 2)
        )
        self.assertEqual(ovr, 5255.08)


if __name__ == "__main__":
    unittest.main()
