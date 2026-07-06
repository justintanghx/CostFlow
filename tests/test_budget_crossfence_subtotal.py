"""预算识别根治·第三验收批 (owner 2026-06-13, Q2「校验复核统计」): 跨围栏后一级/二级科目小计校正。

owner: 「你只顾着跨围栏正确识别科目了……但是一级科目合计是错的(被移走科目09的一级求和错误、移入
的07科目一级求和也是错误的), 所以你需要在科目视角对项目预算进行校验复核统计(不要动项目预算)。」

Stucco 09-24→07-24 后: 09-00-0000 应 = Excel段值 − Stucco, 07-00-0000 应 = Excel段值 + Stucco。
真实库 S0042: 09=136,625−43,008=93,616 / 07=75,406+43,008=118,415(与 owner 期望一致)。

关键护栏(本测重点): 「码归并到自己的上级」(Grading 31-22-0030→31-22-0000 / Basement
03-30-0000→03-00-0000)**不是**跨围栏移动 → 不得产生任何校正(否则会把整段预算错误抵消, 见
开发时 S0054 误报 33-80-0000 −2,609,978 的 bug)。display-only, 不动存储预算。
"""

import unittest

import pytest

from costflow.views.presenter import (
    _cc_strict_under,
    _cc_under,
    _crossfence_budget_adjustments,
)

pytestmark = pytest.mark.unit


def _row(budget, explicit, is_breakdown=False):
    return {
        "budget": budget,
        "explicit": explicit,
        "is_breakdown": is_breakdown,
        "quantity": "",
        "unit_price": "",
        "is_rolled": explicit != "",
    }


class UnderHelpersTest(unittest.TestCase):
    def test_strict_under_division(self):
        self.assertTrue(_cc_strict_under("07-24-0000", "07-00-0000"))  # 段在分部下
        self.assertTrue(_cc_strict_under("07-24-0010", "07-00-0000"))  # 叶子在分部下
        self.assertFalse(_cc_strict_under("07-00-0000", "07-00-0000"))  # 自身非严格下级
        self.assertFalse(_cc_strict_under("09-24-0000", "07-00-0000"))  # 别分部

    def test_strict_under_section(self):
        self.assertTrue(_cc_strict_under("07-24-0010", "07-24-0000"))
        self.assertFalse(_cc_strict_under("07-24-0000", "07-24-0000"))
        self.assertFalse(_cc_strict_under("07-21-0000", "07-24-0000"))  # 别段

    def test_under_nonstrict_includes_self(self):
        self.assertTrue(_cc_under("07-00-0000", "07-00-0000"))
        self.assertTrue(_cc_under("07-24-0000", "07-00-0000"))
        self.assertFalse(_cc_under("09-24-0000", "07-00-0000"))


class CrossFenceMoveTest(unittest.TestCase):
    def test_stucco_moves_09_to_07(self):
        # 09 段头(含 Stucco 的 Excel 小计) + 07 段头 + Stucco 已识别到 07-24-0000(写明码 09-24-0000)。
        pbc = {
            "09-00-0000": [_row("136625.06", "09-00-0000")],
            "07-00-0000": [_row("75406.94", "07-00-0000")],
            "07-24-0000": [_row("43008.75", "09-24-0000")],  # 移入 07
        }
        adj = _crossfence_budget_adjustments(pbc)
        self.assertAlmostEqual(adj.get("09-00-0000", 0.0), -43008.75, places=2)
        self.assertAlmostEqual(adj.get("07-00-0000", 0.0), 43008.75, places=2)
        # 校正后小计 = Excel 段值 ± Δ
        self.assertAlmostEqual(136625.06 + adj["09-00-0000"], 93616.31, places=2)
        self.assertAlmostEqual(75406.94 + adj["07-00-0000"], 118415.69, places=2)

    def test_stucco_family_with_breakdowns(self):
        # Stucco 父 + 成本类型子(都识别到 07-24-0000, 写明码都在 09-24 段)→ 整族移入 07、移出 09。
        pbc = {
            "09-00-0000": [_row("100000", "09-00-0000")],
            "07-24-0000": [
                _row("1000", "09-24-0000"),
                _row("600", "09-24-0010"),
                _row("400", "09-24-0020"),
            ],
        }
        adj = _crossfence_budget_adjustments(pbc)
        self.assertAlmostEqual(adj.get("07-00-0000", 0.0), 2000.0, places=2)
        self.assertAlmostEqual(adj.get("09-00-0000", 0.0), -2000.0, places=2)


class RolledToAncestorNoFalsePositiveTest(unittest.TestCase):
    """归并到自己上级 ≠ 跨围栏 → 零校正(防 33-80-0000 −2.6M 那种整段误抵消)。"""

    def test_grading_rolled_to_own_l2_no_adjustment(self):
        pbc = {"31-22-0000": [_row("5000", "31-22-0030")]}  # Grading 三级归到自己二级
        adj = _crossfence_budget_adjustments(pbc)
        self.assertEqual({k: v for k, v in adj.items() if abs(v) > 1e-9}, {})

    def test_basement_rolled_to_own_l1_no_adjustment(self):
        pbc = {"03-00-0000": [_row("312150", "03-30-0000")]}  # Basement 二级归到自己一级
        adj = _crossfence_budget_adjustments(pbc)
        self.assertEqual({k: v for k, v in adj.items() if abs(v) > 1e-9}, {})

    def test_non_rolled_section_line_no_adjustment(self):
        pbc = {"09-00-0000": [_row("136625.06", "09-00-0000")]}  # 写明码==识别码
        adj = _crossfence_budget_adjustments(pbc)
        self.assertEqual({k: v for k, v in adj.items() if abs(v) > 1e-9}, {})

    def test_zero_budget_move_no_adjustment(self):
        # 跨围栏但预算为 0(S0054 的 Stucco)→ 无金额变化。
        pbc = {"07-24-0000": [_row("0", "09-24-0000")]}
        adj = _crossfence_budget_adjustments(pbc)
        self.assertEqual({k: v for k, v in adj.items() if abs(v) > 1e-9}, {})


if __name__ == "__main__":
    unittest.main()
