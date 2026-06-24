"""owner 2026-06-24 大改造守卫: 待发生/预算超支/预算结余 全软件统一公式。

测试覆盖 M1 计划提到的 11 个关键不变量, 防止退化:
  1) test_three_cols_blank_when_equal — budget == dynamic → overrun/surplus 都 None
  2) test_parent_unincurred_eq_sum_of_leaf — 父级 = Σ 叶子 (而非父预算 − 父已发生)
  3) test_overrun_surplus_mutex — 同一码超支与结余严格互斥
  4) test_three_state_cascade_leaf_then_parent — 写叶子再写父级, 叶子被级联清空
  5) test_three_state_cascade_parent_then_leaf — 写父级再写叶子, 父级 override 自动作废
  6) test_compute_three_cols_strict_gt_blank — budget <= incurred 严格 → 待发生 None
  7) test_overrun_strict_gt_blank — dynamic == budget 严格 → 超支 None
  8) test_surplus_strict_gt_blank — budget == dynamic 严格 → 结余 None
  9) test_rollup_three_cols_none_aware — None-aware 父级求和
 10) test_snapshot_persists_three_cols — 快照含 unincurred/overrun/surplus
 11) test_legacy_snapshot_backfill — 旧 schema v2 读取兜底回填三列
"""

from __future__ import annotations

import os
import tempfile
import unittest

from costflow.cost_rollup import compute_three_cols, rollup_three_cols_from_leaves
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
        # budget = incurred → 待发生 None (空白, 严格 >)
        un, _, _ = compute_three_cols(100, 100)
        self.assertIsNone(un)
        # budget < incurred → 待发生 None
        un2, _, _ = compute_three_cols(200, 150)
        self.assertIsNone(un2)
        # budget > incurred → 待发生 = 差
        un3, _, _ = compute_three_cols(100, 150)
        self.assertEqual(un3, 50.0)

    def test_overrun_strict_gt_blank(self):
        # dynamic = budget → 超支 None (动态恰好等于预算, 不显)
        _, ovr, _ = compute_three_cols(100, 100)
        self.assertIsNone(ovr)
        # dynamic > budget → 超支 = 差
        _, ovr2, _ = compute_three_cols(200, 150)
        self.assertEqual(ovr2, 50.0)

    def test_surplus_strict_gt_blank(self):
        # dynamic = budget → 结余 None
        _, _, sur = compute_three_cols(100, 100)
        self.assertIsNone(sur)
        # budget > dynamic → 结余 = 差 (用 override 把 dynamic 压低)
        _, _, sur2 = compute_three_cols(50, 200, override_unincurred="100")
        # dynamic = 50 + 100 = 150, budget=200 → surplus 50
        self.assertEqual(sur2, 50.0)

    def test_overrun_surplus_mutex(self):
        # 任一码同时 overrun>0 与 surplus>0 不可能
        cases = [(100, 50), (50, 100), (100, 100), (0, 0)]
        for inc, bud in cases:
            _, ovr, sur = compute_three_cols(inc, bud)
            self.assertFalse(
                (ovr or 0) > 0 and (sur or 0) > 0,
                f"互斥违反: inc={inc} bud={bud} → ovr={ovr} sur={sur}",
            )


class RollupTest(unittest.TestCase):
    def test_parent_unincurred_eq_sum_of_leaf(self):
        # 叶子 09-02-0010 待发生=300; 09-02-0020=200 → 父级 09-02-0000 = 500 (Σ 叶子)
        leaves = {
            "09-02-0010": (300.0, None, None),
            "09-02-0020": (200.0, None, None),
        }
        rolled = rollup_three_cols_from_leaves(leaves)
        self.assertEqual(rolled["09-02-0000"], (500.0, None, None))
        self.assertEqual(rolled["09-00-0000"], (500.0, None, None))  # L1 也 Σ

    def test_rollup_three_cols_none_aware(self):
        # 全 None 父级保 None; 否则 None 当 0 加, 跟踪 has_any
        leaves = {
            "09-02-0010": (None, None, None),
            "09-02-0020": (None, 30.0, None),
        }
        rolled = rollup_three_cols_from_leaves(leaves)
        u, o, s = rolled["09-02-0000"]
        self.assertIsNone(u)  # 全 None
        self.assertEqual(o, 30.0)  # 只一个 30, Σ = 30
        self.assertIsNone(s)


class ThreeStateCascadeTest(unittest.TestCase):
    """三态切换语义: 叶子手改 / 父级手改 / 自动求和切换正确。"""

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

    def test_three_state_cascade_leaf_then_parent(self):
        # 写两叶子 → 父级时, 两叶子覆盖被级联软删
        self.service.set_leaf("P1", "09-02-0010", "unincurred", "100")
        self.service.set_leaf("P1", "09-02-0020", "unincurred", "200")
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertIn("cc-09-02-0010", snap)
        self.assertIn("cc-09-02-0020", snap)
        # 写父级 → 叶子覆盖清空
        self.service.set_parent(
            "P1",
            "09-02-0000",
            "unincurred",
            "500",
            all_descendants=["09-02-0010", "09-02-0020"],
        )
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertIn("cc-09-02-0000", snap)
        self.assertNotIn("cc-09-02-0010", snap)  # 级联清
        self.assertNotIn("cc-09-02-0020", snap)

    def test_three_state_cascade_parent_then_leaf(self):
        # 写父级 → 再写叶子 → 父级覆盖被祖先反作废
        self.service.set_parent(
            "P1",
            "09-02-0000",
            "unincurred",
            "500",
            all_descendants=["09-02-0010", "09-02-0020"],
        )
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertIn("cc-09-02-0000", snap)
        # 写叶子 → 祖先父级覆盖作废 (set_leaf 内部清祖先链)
        self.service.set_leaf("P1", "09-02-0010", "unincurred", "77")
        snap = self.service.snapshot_overrides_for_project("P1")
        self.assertNotIn("cc-09-02-0000", snap)  # 祖先父级作废
        self.assertIn("cc-09-02-0010", snap)


class SnapshotTest(unittest.TestCase):
    def test_snapshot_persists_three_cols(self):
        amounts = {
            "09-02-0010": {
                "budget": 1000.0,
                "incurred": 300.0,
                "dynamic": 1000.0,
                "has_budget": True,
                "desc": "A",
                "unincurred_display": 700.0,
                "overrun_display": None,
                "surplus_display": None,
            },
            "09-02-0020": {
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
        self.assertEqual(by["09-02-0010"]["unincurred"], 700.0)
        self.assertIsNone(by["09-02-0010"]["overrun"])
        self.assertEqual(by["09-02-0020"]["overrun"], 50.0)
        self.assertIsNone(by["09-02-0020"]["unincurred"])
        # totals
        self.assertEqual(snap["totals"]["unincurred"], 700.0)
        self.assertEqual(snap["totals"]["overrun"], 50.0)
        self.assertEqual(snap["totals"]["surplus"], 0.0)

    def test_legacy_snapshot_backfill(self):
        # 模拟 v2 老快照: 无 unincurred/overrun/surplus 字段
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
                {
                    "code": "09-02-0020",
                    "desc": "Y",
                    "budget": 100.0,
                    "incurred": 150.0,
                    "dynamic": 150.0,
                    "has_budget": True,
                },
            ],
            "totals": {"budget": 1100.0, "incurred": 450.0, "dynamic": 1150.0},
        }
        upgraded = upgrade_snapshot_in_place(legacy)
        self.assertTrue(upgraded.get("schema_upgraded_at_read"))
        by = {c["code"]: c for c in upgraded["codes"]}
        self.assertEqual(by["09-02-0010"]["unincurred"], 700.0)  # 1000-300
        self.assertIsNone(by["09-02-0010"]["overrun"])  # 1000 == 1000
        self.assertIsNone(by["09-02-0010"]["surplus"])  # 严格 > 不成立
        self.assertIsNone(by["09-02-0020"]["unincurred"])  # 100 < 150 → 待发生空
        self.assertEqual(by["09-02-0020"]["overrun"], 50.0)  # 150 > 100
        self.assertIsNone(by["09-02-0020"]["surplus"])
        # totals 回填
        self.assertEqual(upgraded["totals"]["unincurred"], 700.0)
        self.assertEqual(upgraded["totals"]["overrun"], 50.0)


if __name__ == "__main__":
    unittest.main()
