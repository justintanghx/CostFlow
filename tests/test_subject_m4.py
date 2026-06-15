"""动态成本大改造 II — M4: 科目视角 R4(工人归位) + R9(流程Code空行) + R6(合同金额列)。"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context


def _cc_index():
    return CostCodeIndex(
        [
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工"),
            CostCodeEntry("09-91-0010", "Painting", desc_zh="油漆"),
        ]
    )


def _proj():
    return ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])


def _rec(rid, payee, amount="100", **extra):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
        "payee": payee,
    }
    raw.update(extra)
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


def _build(records, **kw):
    eng = SplitEngine(_proj(), _cc_index())
    for r in records:
        eng.auto_split(r)
    return build_rows(
        records,
        eng,
        _cc_index(),
        view_mode=ViewMode.COST_CODE,
        project_resolver=ProjectResolver(_proj()),
        **kw,
    )


class SubjectM4Test(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())  # 重置 handoff(模块级)

    def test_r9_subtotal_row_flow_cost_code_empty(self):
        rows = _build([_rec(60, "ABC", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        # 小计行无流程 → 流程Cost Code 留空(R9 修 bug)
        self.assertEqual(header.cells.get("sw_cost_code", ""), "")

    def test_r6_contract_amount_on_subtotal(self):
        set_contract_match_context({"06-11-0010": ["合同甲"]}, set(), {"06-11-0010": 500.0})
        rows = _build([_rec(70, "ABC", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        # 小计行显该码 Σ承诺(合计)。
        self.assertEqual(float(header.cells["subject_contract_amount"].replace(",", "")), 500.0)
        # Task #45(owner 2026-06-13): 合同金额不再跨整块合并 —— 改为流程行按合同合并显「承诺/已付」。
        self.assertNotIn("subject_contract_amount", header.shared_columns)

    def test_r6_contract_amount_empty_when_no_contract(self):
        rows = _build([_rec(71, "ABC", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        self.assertEqual(header.cells.get("subject_contract_amount", ""), "")

    def test_task45_contract_block_per_contract_commit_paid(self):
        # Task #45(owner 2026-06-13): 一个码下 2 合同(各 1 笔) + 1 笔散付 = 3 流程行。合同金额按
        # 合同合并显「承诺/已付」, 小计行给摘要(合同范围=N合同+M笔散付 / 流程详情=流程合计N笔),
        # 动态/预算不复制到明细行(只在小计行顶部)。
        recs = [
            _rec(80, "v1", "300", sw_cost_code="06-11-0010"),  # 合同 A
            _rec(81, "v2", "200", sw_cost_code="06-11-0010"),  # 合同 B
            _rec(82, "v3", "50", sw_cost_code="06-11-0010"),  # 散付(无合同)
        ]
        # 第一遍拿 sr.row_id, 再据此建 contracts_by_row(仿真实控制层)。
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        contracts_by_row = {
            rid2row[80]: {
                "contract_id": "A",
                "name": "甲",
                "amount": 400.0,
                "total_amount": 400.0,
                "splits": [("06-11-0010", 400.0)],
                "cost_code": "06-11-0010",
            },
            rid2row[81]: {
                "contract_id": "B",
                "name": "乙",
                "amount": 250.0,
                "total_amount": 250.0,
                "splits": [("06-11-0010", 250.0)],
                "cost_code": "06-11-0010",
            },
        }
        set_contract_match_context({"06-11-0010": ["甲", "乙"]}, set(), {"06-11-0010": 650.0})
        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        # 小计行摘要
        self.assertEqual(header.cells["subject_contract_names"], "2合同+1笔散付")
        self.assertEqual(header.cells["flow_detail"], "流程合计3笔")
        self.assertEqual(float(header.cells["subject_contract_amount"].replace(",", "")), 650.0)
        by_rid = {r.record_id: r for r in rows if r.record_id >= 0}
        # 合同 A: 拆分合同额 400 / 已付 300, 合并键 ct-A; 合同范围显合同名。
        amt_a = by_rid[80].cells["subject_contract_amount"]
        self.assertIn("拆分合同额", amt_a)
        self.assertIn("400", amt_a)
        self.assertIn("300", amt_a)
        self.assertEqual(by_rid[80].span_overrides.get("subject_contract_amount"), "ct-A")
        # 合同范围列每合同显 合同范围(名)+合同金额(总额)+供应商+承包方式(Task#45 owner)。
        scope_a = by_rid[80].cells["subject_contract_names"]
        self.assertIn("甲", scope_a)  # 合同范围(名)
        self.assertIn("400", scope_a)  # 合同金额(总额)
        # 散付行: 合同范围=无合同付款, 合同金额留空, 合并键 ct-none。
        self.assertEqual(by_rid[82].cells["subject_contract_names"], "无合同付款")
        self.assertEqual(by_rid[82].cells.get("subject_contract_amount", ""), "")
        self.assertEqual(by_rid[82].span_overrides.get("subject_contract_amount"), "ct-none")
        # owner 2026-06-13 定案: 动态/已发生等 与该码整块竖向合并居中(明细行并入 block_shared)。
        for f in by_rid.values():
            self.assertIn("subject_dynamic_cost", f.shared_columns)
            self.assertIn("subject_incurred_dynamic_cost", f.shared_columns)

    def test_r4_worker_code_groups_uncoded_leaf(self):
        # 流程无 Cost Code, 但收款单位张三是工人(单码 06-11-0010) → 该叶子归入 06-11-0010。
        rows = _build(
            [_rec(50, "张三", "100")],  # 无 sw_cost_code
            worker_codes_by_name={"张三": ["06-11-0010"]},
        )
        header = next((r for r in rows if r.row_id == "cc-06-11-0010"), None)
        self.assertIsNotNone(header)
        self.assertEqual(float(header.cells["split_amount"].replace(",", "")), 100.0)

    def _split(self, rows, code):
        """该码小计行的拆分金额(空串=0); 字典码恒渲染表头, 故按金额而非表头存在判断归位。"""
        header = next((r for r in rows if r.row_id == f"cc-{code}"), None)
        if header is None:
            return 0.0
        return float((header.cells.get("split_amount") or "0").replace(",", ""))

    def test_r4_multi_code_worker_is_ambiguous_not_grouped(self):
        # 工人有多工种(多码)且流程无码 → 歧义, 不强行归码(落 _NO_COST_CODE_LABEL, 不进 06-11-0010)。
        rows = _build(
            [_rec(51, "李四", "100")],
            worker_codes_by_name={"李四": ["06-11-0010", "09-91-0010"]},
        )
        self.assertEqual(self._split(rows, "06-11-0010"), 0.0)

    def test_r4_single_trade_worker_code_overrides_flow_code(self):
        # owner 2026-06-15 改口径: 收款单位是工人的流程, 工人**单工种码覆盖流程自身识别码**
        # (因部分流程源头选的 Cost Code 本身就错)。流程识别 09-91-0010 + 工人码 06-11-0010
        # → 归到 06-11-0010(工人码为准)。
        rows = _build(
            [_rec(52, "张三", "100", sw_cost_code="09-91-0010")],
            worker_codes_by_name={"张三": ["06-11-0010"]},
        )
        self.assertEqual(self._split(rows, "06-11-0010"), 100.0)
        self.assertEqual(self._split(rows, "09-91-0010"), 0.0)


if __name__ == "__main__":
    unittest.main()
