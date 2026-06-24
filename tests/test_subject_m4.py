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
        # ★Owner 2026-06-24 改造: 合同金额列从单值 Σ承诺 → 按合同分行 X/Y(合同金额/已付)。
        # 无流程合同已付=0 → 显「—」。需通过 dicts_by_code 上行完整合同 dict。
        cdict = {
            "contract_id": "C-A",
            "name": "合同甲",
            "amount": 500.0,
            "total_amount": 500.0,
            "vendor": "",
            "contract_method": "",
            "splits": [("06-11-0010", 500.0)],
            "cost_code": "06-11-0010",
        }
        set_contract_match_context(
            {"06-11-0010": ["合同甲"]},
            set(),
            {"06-11-0010": 500.0},
            dicts_by_code={"06-11-0010": [cdict]},
        )
        rows = _build([_rec(70, "ABC", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        # 无流程合同 → "X / —"。
        self.assertEqual(header.cells["subject_contract_amount"], "500.00 / —")
        # J1(owner 2026-06-23): 合同金额/合同范围按合同台账码整块竖向合并(block_shared), 该码一组值。
        self.assertIn("subject_contract_amount", header.shared_columns)

    def test_r6_contract_amount_empty_when_no_contract(self):
        rows = _build([_rec(71, "ABC", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        self.assertEqual(header.cells.get("subject_contract_amount", ""), "")

    def test_task45_contract_block_per_contract_commit_paid(self):
        # Task #45 + J1(owner 2026-06-23): 一个码下 2 合同(甲/乙, 各 1 笔) + 1 笔散付 = 3 流程行。
        # J1 起合同范围/合同金额按**合同台账码**整块竖向合并(block_shared+merge_group), 该码所有
        # 流程行(含散付行)显同一组合同(块共享值), 不再按各流程归属合同分段(旧 span ct-A/ct-none)。
        # 流程详情=流程合计N笔; 动态/预算亦只在块共享值。每流程自身归属合同看「归属合同」列(独立)。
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
        # ★Owner 2026-06-24 改造: 合同金额列从单值 Σ承诺 → 按合同分行 X/Y。
        # dicts_by_code 让无流程合同也显完整 metadata; 这里两合同都有流程 → Branch A 已覆盖。
        cdict_jia = contracts_by_row[rid2row[80]]
        cdict_yi = contracts_by_row[rid2row[81]]
        set_contract_match_context(
            {"06-11-0010": ["甲", "乙"]},
            set(),
            {"06-11-0010": 650.0},
            dicts_by_code={"06-11-0010": [cdict_jia, cdict_yi]},
        )
        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        # 小计行(块共享): 合同范围 = 该码全部合同各自(名+合同金额); 合同金额 = 按合同分行 X/Y; 流程详情 = 笔数。
        names = header.cells["subject_contract_names"]
        self.assertIn("甲", names)
        self.assertIn("乙", names)
        self.assertIn("400", names)  # 甲合同金额(总额)
        self.assertIn("250", names)  # 乙合同金额(总额)
        self.assertEqual(header.cells["flow_detail"], "流程合计3笔")
        # 按合同分行: 甲合同 400 / 已付 300(rec80 的 split_amount); 乙 250 / 200(rec81)。
        amount_lines = header.cells["subject_contract_amount"].split("\n")
        self.assertEqual(len(amount_lines), 2)
        self.assertIn("400.00 / 300.00", amount_lines)
        self.assertIn("250.00 / 200.00", amount_lines)
        by_rid = {r.record_id: r for r in rows if r.record_id >= 0}
        # J1(owner 2026-06-23): 合同范围/合同金额按合同台账码整块竖向合并(block_shared), 该码所有
        # 流程行(含散付行 82)显同一组合同(块共享值)+ 该码 Σ承诺, 不再按各流程归属合同分段(旧 span
        # ct-A/ct-none)。每流程自身归属合同改看「归属合同」(attributed_contract)列, 独立不动。
        for rid in (80, 81, 82):
            self.assertEqual(by_rid[rid].cells["subject_contract_names"], names)
            self.assertEqual(
                by_rid[rid].cells.get("subject_contract_amount", ""),
                header.cells["subject_contract_amount"],
            )
            self.assertIn("subject_contract_names", by_rid[rid].shared_columns)
            self.assertIn("subject_contract_amount", by_rid[rid].shared_columns)
            self.assertEqual(by_rid[rid].merge_group, "cc-06-11-0010")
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
