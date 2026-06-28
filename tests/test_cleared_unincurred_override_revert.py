"""守卫: 科目视角清空「待发生」后绝不被重算还原(owner 2026-06-28 复报「删待发生, 十几秒又变回来」根治)。

根因(presenter 层, 非 cost_rollup 层): `_build_cost_code_view` 构建 `_un_override_by_code` 时把
override_value=""(用户清空)当"无覆盖" `not in (None,"")` 丢弃 → 不传给 three_cols_by_level →
build_rows 重算 预算−已发生 = 旧值回来。修: 仅 None(真没覆盖)跳过, 空串(用户清空)保留 → 经
compute_three_cols honor-empty → 待发生空白。本测走**完整 build_rows 路径**(覆盖 presenter 那层,
test_three_cols_unified_rule 只覆盖 cost_rollup 纯函数, 漏了这条真实读取路)。
"""

import unittest

from PyQt6.QtWidgets import QApplication

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context

_app = QApplication.instance() or QApplication([])


def _rec(rid, amount, code):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
        "sw_cost_code": code,
    }
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


def _amt(cell):
    return float((cell or "0").replace(",", ""))


class ClearedUnincurredNoRevertTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())
        self.idx = CostCodeIndex(
            [
                CostCodeEntry("07-00-0000", "Thermal & Moisture", desc_zh="保温防潮", level=1),
                CostCodeEntry("07-24-0000", "EIFS", desc_zh="外墙抹灰系统", level=2),
                CostCodeEntry("07-24-0010", "EIFS Labor", desc_zh="抹灰人工", level=3),
            ]
        )
        self.proj = ProjectIndex(
            [Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)]
        )
        self.eng = SplitEngine(self.proj, self.idx)
        self.recs = [_rec(90, "300", "07-24-0010")]  # 花费记三级, 预算挂二级
        for r in self.recs:
            self.eng.auto_split(r)
        self.pbc = {"07-24-0000": [{"item": "EIFS", "budget": "1000"}]}

    def _headers(self, overrides=None):
        rows = build_rows(
            self.recs,
            self.eng,
            self.idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(self.proj),
            project_budgets_by_code=self.pbc,
            analysis_overrides=overrides or {},
        )
        return {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}

    def test_default_computes_700(self):
        # 基线(无覆盖): 二级 待发生 = 预算 1000 − 已发生 300 = 700。
        l2 = self._headers()["07-24-0000"]
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 700.0)

    def test_cleared_stays_blank_not_reverted(self):
        # ★核心: 用户清空 L2 待发生(override_value="") → 必须空白, 绝不还原成 700。
        ov = {"cc-07-24-0000": {"subject_unincurred_dynamic_cost": ""}}
        h = self._headers(ov)
        self.assertEqual(h["07-24-0000"].cells["subject_unincurred_dynamic_cost"], "")
        # 动态 = 已发生 + 0 = 300(不含被清空的待发生; 还原前 bug 会是 1000)。
        self.assertEqual(_amt(h["07-24-0000"].cells["subject_dynamic_cost"]), 300.0)
        # 一级汇总二级: 二级空 → 一级也空白。
        self.assertEqual(h["07-00-0000"].cells["subject_unincurred_dynamic_cost"], "")

    def test_explicit_value_still_honored(self):
        # 回归: 明确手改值仍按字面生效(不被"保留空串"逻辑误伤)。
        ov = {"cc-07-24-0000": {"subject_unincurred_dynamic_cost": "250"}}
        l2 = self._headers(ov)["07-24-0000"]
        self.assertEqual(_amt(l2.cells["subject_unincurred_dynamic_cost"]), 250.0)
        self.assertEqual(_amt(l2.cells["subject_dynamic_cost"]), 550.0)  # 300 + 250


if __name__ == "__main__":
    unittest.main()
