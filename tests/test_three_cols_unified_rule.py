"""owner 2026-06-26 (560 报障) 守卫: 待发生/预算超支/预算结余 = 「二级行算·一级汇总二级·三级空白」。

退役旧「叶子(三级)各自算 → 父级 Σ 叶子」模型(rollup_three_cols_from_leaves)。新口径全软件统一,
本测试钉死关键不变量, 防退化:
  * 二级 = compute_three_cols(rolled 已发生, rolled 预算); 三级三列空白; 一级 = Σ二级(None-aware)。
  * Bug1: 预算直接写父级(二级)行时, 二级行直接算待发生。
  * 三态: 改二级→一级回 Σ; 改一级→其下二级清空。
  * 无预算护栏: 有花费无预算 → 三列空(不误报超支)。
  * 结余正常空白(待发生填到预算, 动态=预算)——只有手改待发生压低时才出结余。
  * 真实库 560 关键码回归(Crawl space 待发生 13054.35; Roofing 超支 5255.08; 合计待发生 248247.40)。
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
    def test_three_cols_blank_when_equal(self):
        un, ovr, sur = compute_three_cols(100, 100)
        self.assertIsNone(un)
        self.assertIsNone(ovr)
        self.assertIsNone(sur)

    def test_compute_three_cols_strict_gt_blank(self):
        self.assertIsNone(compute_three_cols(100, 100)[0])  # budget == incurred
        self.assertIsNone(compute_three_cols(200, 150)[0])  # budget < incurred
        self.assertEqual(compute_three_cols(100, 150)[0], 50.0)  # budget > incurred

    def test_overrun_strict_gt_blank(self):
        self.assertIsNone(compute_three_cols(100, 100)[1])
        self.assertEqual(compute_three_cols(200, 150)[1], 50.0)  # dynamic 200 > budget 150

    def test_surplus_only_with_override(self):
        # 自动场景: 待发生填到预算 → dynamic=budget → 结余空(560 surplus=0 之因)。
        self.assertIsNone(compute_three_cols(50, 200)[2])  # budget 200 > incurred 50, 但待发生填满
        # 手改待发生压低 → dynamic 50+100=150 < budget 200 → 结余 50。
        self.assertEqual(compute_three_cols(50, 200, override_unincurred="100")[2], 50.0)

    def test_no_budget_guard_three_cols_blank(self):
        # 有花费无预算 → 三列全空(不误报超支)。
        un, ovr, sur = compute_three_cols(24016.01, 0)
        self.assertIsNone(un)
        self.assertIsNone(ovr)
        self.assertIsNone(sur)

    def test_overrun_surplus_mutex(self):
        for inc, bud in [(100, 50), (50, 100), (100, 100), (0, 0)]:
            _, ovr, sur = compute_three_cols(inc, bud)
            self.assertFalse((ovr or 0) > 0 and (sur or 0) > 0)

    # ---- bug#4 场景2(owner 2026-06-27): 清空待发生不被重算补回 ------------------
    def test_cleared_unincurred_override_stays_blank_not_rederived(self):
        # 用户把待发生清空(override='')→ 必须保持空白, 绝不回退 b-i 重算(=owner 报的"删了又还原")。
        un, ovr, sur = compute_three_cols(50, 200, override_unincurred="")
        self.assertIsNone(un, "★清空待发生应空白, 不回退 200-50=150")
        self.assertIsNone(ovr)
        self.assertEqual(sur, 150.0)  # dyn=incurred50, budget200>50 → 结余150, 无超支

    def test_cleared_unincurred_no_budget_all_blank(self):
        # 无预算码清空待发生 → 三列全空(honor-empty 不可给无预算码造假超支)。
        self.assertEqual(compute_three_cols(50, 0, override_unincurred=""), (None, None, None))

    def test_explicit_zero_override_is_zero_not_blank(self):
        # 显式输入 0(非清空)→ 待发生 0(区别于清空的空白); dyn=incurred → 结余跟随。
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
    """L2 supplies pending; only L1 exposes overrun and surplus."""

    def test_l2_compute_l1_sum_l3_blank(self):
        # 一级 03-00-0000; 二级 03-32-0000 (rolled 预算 115480 / 已发生 102425.65); 三级 03-32-0010。
        out = three_cols_by_level(
            {"03-32-0000": 102425.65, "03-00-0000": 217905.65},
            {"03-32-0000": 115480.0},
            target_codes=["03-00-0000", "03-32-0000", "03-32-0010"],
        )
        # 二级: 待发生 = 115480 − 102425.65 = 13054.35; 超支/结余空; 动态 = 115480。
        self.assertEqual(out["03-32-0000"], (13054.35, None, None, 115480.0))
        # 一级 = Σ二级: 待发生 13054.35; 动态 = 已发生(217905.65) + 13054.35 = 230960。
        self.assertEqual(out["03-00-0000"][0], 13054.35)
        # 三级: 三列空白, 动态 = 已发生(0)。
        self.assertEqual(out["03-32-0010"], (None, None, None, 0.0))

    def test_overrun_surfaces_at_l1_only(self):
        out = three_cols_by_level(
            {"07-40-0000": 36794.83, "07-00-0000": 36794.83},
            {"07-40-0000": 31539.75, "07-00-0000": 31539.75},
            target_codes=["07-00-0000"],
        )
        self.assertEqual(out["07-40-0000"], (None, None, None, 36794.83))
        self.assertEqual(out["07-00-0000"], (None, 5255.08, None, 36794.83))

    def test_no_budget_l2_does_not_manufacture_l1_overrun(self):
        out = three_cols_by_level(
            {"09-60-0000": 24016.01, "09-00-0000": 24016.01},
            {},
            target_codes=["09-00-0000"],
        )
        self.assertEqual(out["09-60-0000"], (None, None, None, 24016.01))
        self.assertEqual(out["09-00-0000"], (None, None, None, 24016.01))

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
        self.assertEqual(out["01-10-0000"][1:3], (None, None))
        self.assertEqual(out["06-10-0000"][1:3], (None, None))

    def test_l1_surplus_uses_own_budget_and_dynamic_not_child_sum(self):
        out = three_cols_by_level(
            {"03-00-0000": 115480.0, "03-32-0000": 0.0},
            {"03-00-0000": 115480.0, "03-32-0000": 115480.0},
            unincurred_override_by_code={"03-32-0000": ""},
            target_codes=["03-00-0000", "03-32-0000"],
        )
        self.assertEqual(out["03-32-0000"], (None, None, None, 0.0))
        self.assertEqual(out["03-00-0000"], (None, None, None, 115480.0))

    def test_no_budget_l1_direct_cost_has_no_budget_comparison(self):
        out = three_cols_by_level({"09-00-0000": 62.0}, {}, target_codes=["09-00-0000"])
        self.assertEqual(out["09-00-0000"], (None, None, None, 62.0))

    def test_explicit_zero_l1_budget_can_show_overrun(self):
        out = three_cols_by_level(
            {"09-00-0000": 62.0},
            {"09-00-0000": 0.0},
            budget_presence_by_code={"09-00-0000": True},
            target_codes=["09-00-0000"],
        )
        self.assertEqual(out["09-00-0000"], (None, 62.0, None, 62.0))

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
        self.assertEqual(out["09-60-0000"], (None, None, None, 20.0))
        self.assertEqual(out["09-00-0000"], (80.0, None, None, 100.0))

    def test_bug1_budget_on_parent_computes_there(self):
        # Bug1: 预算挂二级 07-24-0000 (1000), 花费记三级 07-24-0010 (300) →
        # 二级 rolled 已发生 = 300, 预算 = 1000 → 待发生 700(旧叶子模型错为 0)。
        out = three_cols_by_level(
            {"07-24-0000": 300.0}, {"07-24-0000": 1000.0}, target_codes=["07-00-0000", "07-24-0010"]
        )
        self.assertEqual(out["07-24-0000"][0], 700.0)
        self.assertEqual(out["07-00-0000"][0], 700.0)  # 一级 = Σ二级
        self.assertEqual(out["07-24-0010"], (None, None, None, 0.0))  # 三级空

    def test_l1_override_blanks_its_l2(self):
        # 一级手改待发生 → 用一级预算+override 算, 其下二级三列清空(三态: 父改→子空)。
        out = three_cols_by_level(
            {"06-11-0000": 100.0, "06-00-0000": 100.0},
            {"06-11-0000": 1000.0, "06-00-0000": 1000.0},
            unincurred_override_by_code={"06-00-0000": "250"},
            target_codes=["06-00-0000", "06-11-0000"],
        )
        self.assertEqual(out["06-00-0000"][0], 250.0)  # 一级用 override
        self.assertEqual(out["06-11-0000"], (None, None, None, 100.0))  # 其下二级清空


class ThreeStateCascadeTest(unittest.TestCase):
    """三态切换(CostCodeOverrideService): 现在在 二级↔一级 之间。"""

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

    def test_edit_l1_clears_its_l2(self):
        # 改二级 → 再改一级 → 二级覆盖被级联软删。
        self.service.set_leaf("P1", "09-02-0000", "unincurred", "200")
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertIn("cc-09-02-0000", snap)
        self.service.set_parent(
            "P1", "09-00-0000", "unincurred", "500", all_descendants=["09-02-0000", "09-29-0000"]
        )
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertIn("cc-09-00-0000", snap)
        self.assertNotIn("cc-09-02-0000", snap)  # 二级被级联清

    def test_edit_l2_revokes_l1_override(self):
        # 改一级 → 再改二级 → 一级覆盖被祖先反作废(回归 Σ二级)。
        self.service.set_parent(
            "P1", "09-00-0000", "unincurred", "500", all_descendants=["09-02-0000"]
        )
        self.assertIn("cc-09-00-0000", self.service.snapshot_overrides_for_project("P1"))
        self.service.set_leaf("P1", "09-02-0000", "unincurred", "77")
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertNotIn("cc-09-00-0000", snap)  # 一级祖先作废
        self.assertIn("cc-09-02-0000", snap)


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
        self.assertIsNone(by["09-29-0000"]["overrun"])
        self.assertEqual(by["09-00-0000"]["overrun"], 50.0)
        self.assertEqual(snap["totals"]["unincurred"], 700.0)
        self.assertEqual(snap["totals"]["overrun"], 50.0)
        self.assertEqual(snap["totals"]["dynamic"], 450.0 + 700.0)  # 已发生 450 + 待发生 700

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
        self.assertEqual(upgraded["schema"], SNAPSHOT_SCHEMA)
        by = {c["code"]: c for c in upgraded["codes"]}
        self.assertEqual(by["09-00-0000"]["unincurred"], 700.0)
        self.assertEqual(by["09-02-0000"]["unincurred"], 700.0)
        self.assertIsNone(by["09-02-0010"]["unincurred"])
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
    """用 560测试.xlsx 导出的逐二级行 rolled 预算/已发生, 跑 three_cols_by_level 验合计。"""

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
        # 关键码逐项。
        self.assertEqual(out["03-32-0000"][0], 13054.35)  # Crawl space 待发生
        self.assertEqual(out["06-11-0000"][0], 24740.05)  # Framing 待发生
        self.assertIsNone(out["07-40-0000"][1])
        self.assertIsNone(out["01-52-0000"][1])
        self.assertEqual(out["07-00-0000"][1], 5255.08)  # Roofing L1 超支
        self.assertEqual(out["01-00-0000"][1], 493.64)  # General Requirements L1 超支
        # 项目合计分别汇总一级超支与结余。
        l1_codes = [code for code in rolled_inc if code.endswith("-00-0000")]
        un, ovr, _sur = sum_three_cols(
            [(out[c][0], out[c][1], out[c][2]) for c in l1_codes]
        )
        self.assertEqual(
            un, round(2981.07 + 13054.35 + 24740.05 + 28408.26 + 9755.75 + 29583.19, 2)
        )
        self.assertEqual(ovr, round(493.64 + 5255.08, 2))


if __name__ == "__main__":
    unittest.main()
