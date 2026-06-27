"""增补12 修守卫: 重构(改项目/raw 码触发 rebuild_record_structure)**跨格保住** state='user' 手改识别码。

narrow 场景(非 owner 当前报障, owner 顺手做): 用户在某叶子手改了「识别 Cost Code」(state='user'),
之后对**同一流程**改项目/raw 码 → 旧版 rebuild 生成全新 SplitRow(识别字段清空)→ 手改识别码丢 → 下次
重识别按 raw 码自动覆盖 = owner「识别码自己还原」。修=rebuild 前按 (项目key, 裸码) 快照 state='user'
识别码 mark, rebuild 后**仅对逐字精确命中**的新叶子 restamp(保守, 项目或裸码任一变即不套用→交回重识别)。

双 oracle:
  ① 财务字节: 修只动识别 mark 两列, split_amount 逐叶子/合计**零变化**。
  ② mark 守恒 + 不张冠李戴: (项目,裸码) survive 的叶子保 user; 项目变 / 裸码变 的叶子**不**误套旧 mark。
flag OFF(COSTFLOW_PRESERVE_USER_RECOG_ACROSS_REBUILD=0)→ 复现旧 bug(mark 丢), 证修真起作用。
"""

from __future__ import annotations

import unittest

import costflow.split_engine as se
from costflow.cost_code import CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.split_engine import SplitEngine, SplitRow

RECOG = "03-99-9999"  # 用户手改的识别码


def _engine_with_user_marked_l0(rid=7, proj="ProjA", code="C1", amount=100.0):
    """一条流程 = 单 L0 取数叶子, 其「识别 Cost Code」已被用户手改成 RECOG(state='user')。"""
    eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    l0 = SplitRow(
        f"{rid}-L1", rid, None, 0, 0, project_name=proj, cost_code=code, split_amount=amount
    )
    l0.recognized_cost_code = RECOG
    l0.recognized_cost_code_state = "user"
    l0.is_user_modified = True
    eng.rows_by_record[rid] = [l0]
    eng.all_rows = {l0.row_id: l0}
    return eng


def _leaves(eng, rid):
    return [r for r in eng.rows_by_record.get(rid, []) if r.level in (0, 3)]


class RebuildPreservesUserRecogTest(unittest.TestCase):
    def setUp(self):
        # 每个用例独立保存/还原 flag(默认开)。
        self._saved = se._PRESERVE_USER_RECOG_ACROSS_REBUILD
        se._PRESERVE_USER_RECOG_ACROSS_REBUILD = True

    def tearDown(self):
        se._PRESERVE_USER_RECOG_ACROSS_REBUILD = self._saved

    # ---- ① 加项目(同叶子 项目/裸码不变)→ 旧手改识别码 survive ----
    def test_add_project_preserves_unchanged_leaf_mark(self):
        eng = _engine_with_user_marked_l0()
        # 加第二个项目: 重构成两条共享码叶子(ProjA-C1 / ProjB-C1), 金额平分。
        branches = [
            {"name": "ProjA", "pick": "ProjA", "codes": [("C1", 50.0, "", [])]},
            {"name": "ProjB", "pick": "ProjB", "codes": [("C1", 50.0, "", [])]},
        ]
        eng.rebuild_record_structure(7, branches)
        leaves = _leaves(eng, 7)
        # (ProjA, C1) 叶子 = 同一片 → 保住 user 识别码; (ProjB, C1) = 新分支 → 识别码空(交回重识别)。
        a = next(r for r in leaves if r.project_name == "ProjA" and r.cost_code == "C1")
        b = next(r for r in leaves if r.project_name == "ProjB" and r.cost_code == "C1")
        self.assertEqual(a.recognized_cost_code, RECOG)
        self.assertEqual(a.recognized_cost_code_state, "user")
        self.assertNotEqual(b.recognized_cost_code, RECOG)
        self.assertNotEqual(b.recognized_cost_code_state, "user")

    # ---- ② flag OFF → 复现旧 bug(手改识别码被清, 证修真起作用) ----
    def test_flag_off_reproduces_lost_mark(self):
        se._PRESERVE_USER_RECOG_ACROSS_REBUILD = False
        eng = _engine_with_user_marked_l0()
        branches = [
            {"name": "ProjA", "pick": "ProjA", "codes": [("C1", 50.0, "", [])]},
            {"name": "ProjB", "pick": "ProjB", "codes": [("C1", 50.0, "", [])]},
        ]
        eng.rebuild_record_structure(7, branches)
        a = next(r for r in _leaves(eng, 7) if r.project_name == "ProjA" and r.cost_code == "C1")
        # 旧行为: 全新叶子, 手改识别码丢了。
        self.assertNotEqual(a.recognized_cost_code, RECOG)
        self.assertNotEqual(a.recognized_cost_code_state, "user")

    # ---- ③ 不张冠李戴: 项目变了 → 不套用旧 mark ----
    def test_project_changed_does_not_carry_mark(self):
        eng = _engine_with_user_marked_l0(proj="ProjA", code="C1")
        # 改成另一个项目(裸码不变): 单叶子 L0。
        eng.rebuild_record_structure(
            7, [{"name": "ProjZ", "pick": "ProjZ", "codes": [("C1", 100.0, "", [])]}]
        )
        leaf = _leaves(eng, 7)[0]
        self.assertEqual(leaf.project_name, "ProjZ")
        self.assertNotEqual(leaf.recognized_cost_code, RECOG)  # 项目变 → 交回重识别
        self.assertNotEqual(leaf.recognized_cost_code_state, "user")

    # ---- ④ 不张冠李戴: 裸码变了 → 不套用旧 mark ----
    def test_raw_code_changed_does_not_carry_mark(self):
        eng = _engine_with_user_marked_l0(proj="ProjA", code="C1")
        eng.rebuild_record_structure(
            7, [{"name": "ProjA", "pick": "ProjA", "codes": [("C2", 100.0, "", [])]}]
        )
        leaf = _leaves(eng, 7)[0]
        self.assertEqual(leaf.cost_code, "C2")
        self.assertNotEqual(leaf.recognized_cost_code, RECOG)  # 裸码变 → 交回重识别
        self.assertNotEqual(leaf.recognized_cost_code_state, "user")

    # ---- ⑤ 财务字节 oracle: 修只动识别 mark, split_amount 零变化 ----
    def test_financial_amounts_unchanged(self):
        for preserve in (True, False):
            se._PRESERVE_USER_RECOG_ACROSS_REBUILD = preserve
            eng = _engine_with_user_marked_l0(amount=100.0)
            branches = [
                {"name": "ProjA", "pick": "ProjA", "codes": [("C1", 50.0, "", [])]},
                {"name": "ProjB", "pick": "ProjB", "codes": [("C1", 50.0, "", [])]},
            ]
            eng.rebuild_record_structure(7, branches)
            leaves = _leaves(eng, 7)
            total = round(sum(r.split_amount for r in leaves), 2)
            self.assertEqual(total, 100.0, f"preserve={preserve}: 合计金额必守恒")
            self.assertEqual(sorted(round(r.split_amount, 2) for r in leaves), [50.0, 50.0])

    # ---- ⑦ 冲突保守(对抗审查 Finding#1): 同 (项目,裸码) 两片叶子手改成**不同**码 → 歧义 → 整键丢弃 ----
    def test_ambiguous_collision_dropped_not_guessed(self):
        eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        a = SplitRow(
            "9-L3-0", 9, "9-L1", 3, 1, project_name="ProjA", cost_code="C1", split_amount=50.0
        )
        a.recognized_cost_code, a.recognized_cost_code_state = "AA", "user"
        b = SplitRow(
            "9-L3-1", 9, "9-L1", 3, 2, project_name="ProjA", cost_code="C1", split_amount=50.0
        )
        b.recognized_cost_code, b.recognized_cost_code_state = "BB", "user"  # 同键不同码 = 歧义
        l1 = SplitRow("9-L1", 9, None, 1, 0)
        eng.rows_by_record[9] = [l1, a, b]
        eng.all_rows = {r.row_id: r for r in (l1, a, b)}
        # 快照该键应被判歧义丢弃 → restamp 不会凭歧义猜任何一个码。
        snap = eng._snapshot_user_recog_marks(9)
        self.assertNotIn(("proja", "C1"), snap)
        # 同键同码则保留(无歧义)。
        b.recognized_cost_code = "AA"
        snap2 = eng._snapshot_user_recog_marks(9)
        self.assertEqual(snap2.get(("proja", "C1")), "AA")

    # ---- ⑥ 没有任何手改识别码 → 快照空 → restamp 全程 no-op(不凭空造 user 态) ----
    def test_no_user_mark_no_restamp(self):
        eng = _engine_with_user_marked_l0()
        # 把唯一叶子的手改态去掉(模拟纯自动行)。
        eng.rows_by_record[7][0].recognized_cost_code_state = "confirmed"
        eng.rebuild_record_structure(
            7, [{"name": "ProjA", "pick": "ProjA", "codes": [("C1", 100.0, "", [])]}]
        )
        leaf = _leaves(eng, 7)[0]
        self.assertNotEqual(leaf.recognized_cost_code_state, "user")


if __name__ == "__main__":
    unittest.main()
