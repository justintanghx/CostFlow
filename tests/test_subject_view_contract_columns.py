"""★Owner 2026-06-24 科目视角合同范围/合同金额列两 bug 根治 守卫测试。

Bug1 · 合同范围列 metadata 不全: 有流程合同显「合同金额/供应商/承包方式」, 无流程合同只显 name。
Bug2 · 合同金额列只有 X 没有 X/Y: 列名暗示「拆分合同额/已付」, 实际只显单个数字。

修复后:
- 合同范围列两 branch(有流程/无流程)共用 _format_contract_scope_line, metadata 一致;
- 合同金额列按合同 \\n.join 多行 X/Y; 已付=0 时显「—」(owner 拍板);
- 已付口径 = 「归属合同」最终生效值(手动覆盖 + 自动识别)流程的识别拆分金额之和。
"""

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


def _rec(rid, payee="ABC", amount="100", **extra):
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


def _contract_dict(
    cid, name, total_amount, vendor="", contract_method="", code="06-11-0010", split_amount=None
):
    """造一个与 contract_matching._contract_dict 同形状的 dict。"""
    line_amount = total_amount if split_amount is None else split_amount
    return {
        "contract_id": cid,
        "name": name,
        "amount": line_amount,
        "total_amount": total_amount,
        "vendor": vendor,
        "contract_method": contract_method,
        "splits": [(code, line_amount)],
        "cost_code": code,
    }


class ContractScopeMetadataTest(unittest.TestCase):
    """★Bug1: 无流程合同也必须显「合同金额/供应商/承包方式」完整 metadata, 与有流程合同同款。"""

    def setUp(self):
        set_contract_match_context({}, set())

    def test_no_flow_contract_shows_full_metadata(self):
        # Plastering(无流程)合同进入 dicts_by_code → 合同范围 cell 含金额/供应商/承包方式。
        from costflow.services.i18n import current_language, set_language

        self.addCleanup(set_language, current_language())
        set_language("zh")

        cdict = _contract_dict(
            "C-PLAS",
            "Plastering / Stucco",
            37775.0,
            vendor="Keith Stucco LLC",
            contract_method="Labor and Mat",
        )
        set_contract_match_context(
            {"06-11-0010": ["Plastering / Stucco"]},
            set(),
            {"06-11-0010": 37775.0},
            dicts_by_code={"06-11-0010": [cdict]},
        )
        rows = _build([_rec(101, "X", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        scope = header.cells["subject_contract_names"]
        # 完整 metadata 都在 cell 里。
        self.assertIn("Plastering / Stucco", scope)
        self.assertIn("合同金额", scope)
        self.assertIn("37,775.00", scope)
        self.assertIn("供应商 Keith Stucco LLC", scope)
        self.assertIn("承包方式 Labor and Mat", scope)


class ContractAmountFormatTest(unittest.TestCase):
    """★Bug2: 合同金额列必须按合同分行显 X/Y; 已付=0 时显「—」。"""

    def setUp(self):
        set_contract_match_context({}, set())

    def test_no_flow_contract_amount_shows_x_dash(self):
        # 无流程合同 → 已付=0 → "X / —"。
        cdict = _contract_dict("C1", "Plastering", 37775.0, vendor="V", contract_method="LM")
        set_contract_match_context(
            {"06-11-0010": ["Plastering"]},
            set(),
            {"06-11-0010": 37775.0},
            dicts_by_code={"06-11-0010": [cdict]},
        )
        rows = _build([_rec(201, "X", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        amount = header.cells["subject_contract_amount"]
        self.assertEqual(amount, "37,775.00 / —")

    def test_with_flow_contract_amount_shows_x_y(self):
        # 有流程合同 → X = ledger split amount, Y = sum(split_amount of attributed flows)。
        recs = [_rec(301, "v1", "12000", sw_cost_code="06-11-0010")]
        # 第一遍取 row_id 来对应 contracts_by_row。
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict = _contract_dict(
            "C-ROOF", "Roofing", 32000.0, vendor="Keith Roofing", contract_method="LM"
        )
        contracts_by_row = {rid2row[301]: cdict}
        set_contract_match_context(
            {"06-11-0010": ["Roofing"]},
            set(),
            {"06-11-0010": 32000.0},
            dicts_by_code={"06-11-0010": [cdict]},
        )
        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        amount = header.cells["subject_contract_amount"]
        self.assertEqual(amount, "32,000.00 / 12,000.00")

    def test_contract_amount_uses_ledger_split_not_contract_total(self):
        recs = [_rec(302, "Cailong Li", "490", sw_cost_code="06-11-0010")]
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict = _contract_dict(
            "C-INTERIOR",
            "interior finishes and exterior work",
            61300.0,
            vendor="VEN-0681 Cailong Li",
            contract_method="Labor",
            split_amount=30600.0,
        )
        contracts_by_row = {rid2row[302]: cdict}
        set_contract_match_context(
            {"06-11-0010": ["interior finishes and exterior work"]},
            set(),
            {"06-11-0010": 30600.0},
            dicts_by_code={"06-11-0010": [cdict]},
        )

        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")

        self.assertEqual(header.cells["subject_contract_amount"], "30,600.00 / 490.00")
        self.assertNotIn("61,300.00", header.cells["subject_contract_amount"])

    def test_contract_amount_uses_current_code_split_not_row_contract_amount(self):
        recs = [_rec(303, "Cailong Li", "4500", sw_cost_code="06-11-0010")]
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict = {
            "contract_id": "C-MULTI",
            "name": "multi-code interior contract",
            "amount": 1300.0,  # belongs to another Cost Code, not the displayed row
            "total_amount": 61300.0,
            "vendor": "VEN-0681 Cailong Li",
            "contract_method": "Labor",
            "splits": [("06-11-0010", 4500.0), ("22-01-0010", 1300.0)],
            "cost_code": "22-01-0010",
        }
        contracts_by_row = {rid2row[303]: cdict}
        set_contract_match_context(
            {"06-11-0010": ["multi-code interior contract"]},
            set(),
            {"06-11-0010": 4500.0},
            dicts_by_code={"06-11-0010": [cdict]},
        )

        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")

        self.assertEqual(header.cells["subject_contract_amount"], "4,500.00 / 4,500.00")
        self.assertNotIn("1,300.00", header.cells["subject_contract_amount"])

    def test_paid_is_sum_of_attributed_split_amount(self):
        # 同合同 3 笔流程 split_amount 1000/2000/3000 → Y=6000; 别合同流程 4000 → 不计。
        recs = [
            _rec(401, "v1", "1000", sw_cost_code="06-11-0010"),
            _rec(402, "v2", "2000", sw_cost_code="06-11-0010"),
            _rec(403, "v3", "3000", sw_cost_code="06-11-0010"),
            _rec(404, "v4", "4000", sw_cost_code="06-11-0010"),
        ]
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict_a = _contract_dict("CA", "A", 50000.0, code="06-11-0010")
        cdict_b = _contract_dict("CB", "B", 10000.0, code="06-11-0010")
        contracts_by_row = {
            rid2row[401]: cdict_a,
            rid2row[402]: cdict_a,
            rid2row[403]: cdict_a,
            rid2row[404]: cdict_b,
        }
        set_contract_match_context(
            {"06-11-0010": ["A", "B"]},
            set(),
            {"06-11-0010": 60000.0},
            dicts_by_code={"06-11-0010": [cdict_a, cdict_b]},
        )
        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        amount = header.cells["subject_contract_amount"]
        # 两行: A "50,000.00 / 6,000.00", B "10,000.00 / 4,000.00"。
        lines = amount.split("\n")
        self.assertEqual(len(lines), 2)
        self.assertIn("50,000.00 / 6,000.00", lines)
        self.assertIn("10,000.00 / 4,000.00", lines)

    def test_multi_contract_layout_aligns_scope_and_amount(self):
        # 同 code 2 合同(甲有流程, 乙无流程) → 合同范围 / 合同金额 各 2 行, 第 N 行同合同。
        recs = [_rec(501, "v1", "1500", sw_cost_code="06-11-0010")]
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict_jia = _contract_dict("J", "甲", 5000.0, vendor="VA", contract_method="LM")
        cdict_yi = _contract_dict("Y", "乙", 8000.0, vendor="VB", contract_method="L")
        contracts_by_row = {rid2row[501]: cdict_jia}
        set_contract_match_context(
            {"06-11-0010": ["甲", "乙"]},
            set(),
            {"06-11-0010": 13000.0},
            dicts_by_code={"06-11-0010": [cdict_jia, cdict_yi]},
        )
        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        scope_lines = header.cells["subject_contract_names"].split("\n")
        amount_lines = header.cells["subject_contract_amount"].split("\n")
        # 合同范围分多行(metadata 用 \n), 合同金额每合同 1 行。
        # 这里精确断言: 合同金额 2 行(每合同 1 行), 第 1 行是甲(X/Y), 第 2 行是乙(X/—)。
        self.assertEqual(amount_lines, ["5,000.00 / 1,500.00", "8,000.00 / —"])
        # 合同范围至少 2 段(每合同含 metadata 时可能 1-2 个 \n 子行); 这里断言两合同名都出现。
        self.assertIn("甲", "\n".join(scope_lines))
        self.assertIn("乙", "\n".join(scope_lines))
        # 顺序: 有流程(甲)排前, 无流程(乙)排后, 与 amount 同。
        self.assertLess(
            "\n".join(scope_lines).find("甲"),
            "\n".join(scope_lines).find("乙"),
        )

    def test_no_contract_at_all_amount_is_empty(self):
        # 无任何合同 → 合同金额 cell 留空(回归既有行为)。
        rows = _build([_rec(601, "X", "100", sw_cost_code="06-11-0010")])
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        self.assertEqual(header.cells.get("subject_contract_amount", ""), "")
        self.assertEqual(header.cells.get("subject_contract_names", ""), "")


class ManualOverrideAttributionTest(unittest.TestCase):
    """★Owner 拍板的已付口径: contracts_by_row 已是手动覆盖+自动识别去重后的最终生效值;
    覆盖到合同 B 的流程的 split_amount 计入 B 的已付, 不计入 A。"""

    def setUp(self):
        set_contract_match_context({}, set())

    def test_manual_override_split_amount_counted_in_overridden_contract(self):
        # 该流程的最终归属合同 = B(假设 ProjectController 手动覆盖了); contracts_by_row 反映这值。
        recs = [_rec(701, "v1", "5000", sw_cost_code="06-11-0010")]
        set_contract_match_context({}, set(), {})
        rows0 = _build(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict_a = _contract_dict("CA", "A", 9000.0, code="06-11-0010")
        cdict_b = _contract_dict("CB", "B", 7000.0, code="06-11-0010")
        # 这里 contracts_by_row[701] = B (而非自动识别的 A) → 模拟手动覆盖后的最终生效值。
        contracts_by_row = {rid2row[701]: cdict_b}
        set_contract_match_context(
            {"06-11-0010": ["A", "B"]},
            set(),
            {"06-11-0010": 16000.0},
            dicts_by_code={"06-11-0010": [cdict_a, cdict_b]},
        )
        rows = _build(recs, contracts_by_row=contracts_by_row)
        header = next(r for r in rows if r.row_id == "cc-06-11-0010")
        amount_lines = header.cells["subject_contract_amount"].split("\n")
        # A 未被任何流程归属 → A 显 "9,000.00 / —"; B 被覆盖到的流程归属 → "7,000.00 / 5,000.00"。
        # 但 contracts_by_row 的 _ct_for_code 只含 B(因为只有 B 在 contracts_by_row 里), A 走 Branch B。
        self.assertIn("7,000.00 / 5,000.00", amount_lines)
        self.assertIn("9,000.00 / —", amount_lines)


def _cc_index_nested():
    # 一级 06-00-0000 + 二级 06-11-0000 + 两个三级叶子(_parent_codes 要父码本身在索引里)。
    return CostCodeIndex(
        [
            CostCodeEntry("06-00-0000", "Wood & Plastics", desc_zh="木作", level=1),
            CostCodeEntry("06-11-0000", "Framing", desc_zh="框架", level=2),
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry("06-12-0010", "Sheathing", desc_zh="板材", level=3),
        ]
    )


def _build_nested(records, **kw):
    idx = _cc_index_nested()
    eng = SplitEngine(_proj(), idx)
    for r in records:
        eng.auto_split(r)
    return build_rows(
        records,
        eng,
        idx,
        view_mode=ViewMode.COST_CODE,
        project_resolver=ProjectResolver(_proj()),
        **kw,
    )


def _cc_index_multi_code():
    return CostCodeIndex(
        [
            CostCodeEntry("12-00-0000", "Furnishings", desc_zh="Furnishings", level=1),
            CostCodeEntry("12-30-0000", "Cabinet", desc_zh="Cabinet", level=2),
            CostCodeEntry("12-30-0010", "Cabinet Labor", desc_zh="Cabinet Labor", level=3),
            CostCodeEntry("12-31-0000", "Closet", desc_zh="Closet", level=2),
            CostCodeEntry("12-31-0010", "Closet Labor", desc_zh="Closet Labor", level=3),
            CostCodeEntry("22-00-0000", "Plumbing", desc_zh="Plumbing", level=1),
            CostCodeEntry("22-01-0000", "Finish Plumbing", desc_zh="Finish Plumbing", level=2),
            CostCodeEntry(
                "22-01-0010", "Finish Plumbing Labor", desc_zh="Finish Plumbing Labor", level=3
            ),
        ]
    )


def _build_multi_code(records, **kw):
    idx = _cc_index_multi_code()
    eng = SplitEngine(_proj(), idx)
    for r in records:
        eng.auto_split(r)
    return build_rows(
        records,
        eng,
        idx,
        view_mode=ViewMode.COST_CODE,
        project_resolver=ProjectResolver(_proj()),
        **kw,
    )


class MultiCodeContractSplitDisplayTest(unittest.TestCase):
    def setUp(self):
        set_contract_match_context({}, set())

    def test_parent_rows_display_only_their_matching_contract_split_amounts(self):
        recs = [
            _rec(901, "Cailong Li", "2100", sw_cost_code="12-30-0010"),
            _rec(902, "Cailong Li", "4000", sw_cost_code="12-31-0010"),
            _rec(903, "Cailong Li", "1300", sw_cost_code="22-01-0010"),
        ]
        rows0 = _build_multi_code(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        cdict = {
            "contract_id": "C-INTERIOR",
            "name": "interior finishes and exterior work",
            "amount": 1300.0,
            "total_amount": 61300.0,
            "vendor": "VEN-0681 Cailong Li",
            "contract_method": "Labor",
            "splits": [
                ("12-30-0010", 2100.0),
                ("12-31-0010", 4000.0),
                ("22-01-0010", 1300.0),
            ],
            "cost_code": "22-01-0010",
        }
        contracts_by_row = {rid2row[r.record_id]: cdict for r in recs}
        set_contract_match_context(
            {
                "12-30-0010": ["interior finishes and exterior work"],
                "12-31-0010": ["interior finishes and exterior work"],
                "22-01-0010": ["interior finishes and exterior work"],
            },
            set(),
            {"12-30-0010": 2100.0, "12-31-0010": 4000.0, "22-01-0010": 1300.0},
            dicts_by_code={
                "12-30-0010": [cdict],
                "12-31-0010": [cdict],
                "22-01-0010": [cdict],
            },
        )

        rows = _build_multi_code(recs, contracts_by_row=contracts_by_row)
        by_id = {r.row_id: r for r in rows}

        self.assertEqual(
            by_id["cc-12-30-0000"].cells["subject_contract_amount"],
            "2,100.00 / 2,100.00",
        )
        self.assertEqual(
            by_id["cc-12-31-0000"].cells["subject_contract_amount"],
            "4,000.00 / 4,000.00",
        )
        self.assertEqual(
            by_id["cc-22-01-0000"].cells["subject_contract_amount"],
            "1,300.00 / 1,300.00",
        )
        self.assertEqual(
            by_id["cc-12-00-0000"].cells["subject_contract_amount"],
            "6,100.00 / 6,100.00",
        )
        self.assertNotIn("1,300.00", by_id["cc-12-30-0000"].cells["subject_contract_amount"])
        self.assertNotIn("1,300.00", by_id["cc-12-31-0000"].cells["subject_contract_amount"])


class ParentRowAggregationTest(unittest.TestCase):
    """★Bug1(owner 2026-06-26): 一级行(_cc_level==1)把下属合同的合同额/已付**求和成一行**;
    已付**汇总下级所有已付**(原传本码直接 bucket→父级无直接流程致恒「—」, 现改 total_bucket)。
    二级/三级仍逐合同显示。截图场景: 一级 = 14,350 + 4,780 = 19,130 / 19,130。"""

    def setUp(self):
        set_contract_match_context({}, set())

    def _build_with_two_contracts(self):
        recs = [
            _rec(801, "v1", "14350", sw_cost_code="06-11-0010"),
            _rec(802, "v2", "4780", sw_cost_code="06-12-0010"),
        ]
        set_contract_match_context({}, set(), {})
        rows0 = _build_nested(recs)
        rid2row = {r.record_id: r.row_id for r in rows0 if r.record_id >= 0 and not r.is_group}
        c1 = _contract_dict(
            "C1", "Framing", 14350.0, vendor="VA", contract_method="LM", code="06-11-0010"
        )
        c2 = _contract_dict(
            "C2", "Sheathing", 4780.0, vendor="VB", contract_method="LM", code="06-12-0010"
        )
        contracts_by_row = {rid2row[801]: c1, rid2row[802]: c2}
        set_contract_match_context(
            {"06-11-0010": ["Framing"], "06-12-0010": ["Sheathing"]},
            set(),
            {"06-11-0010": 14350.0, "06-12-0010": 4780.0},
            dicts_by_code={"06-11-0010": [c1], "06-12-0010": [c2]},
        )
        return _build_nested(recs, contracts_by_row=contracts_by_row)

    def test_l1_row_sums_amount_and_paid_single_line(self):
        from costflow.services.i18n import current_language, set_language

        self.addCleanup(set_language, current_language())
        set_language("zh")

        rows = self._build_with_two_contracts()
        l1 = next(r for r in rows if r.row_id == "cc-06-00-0000")
        amount = l1.cells["subject_contract_amount"]
        self.assertNotIn("\n", amount)  # 单行, 不再分行列出
        self.assertEqual(amount, "19,130.00 / 19,130.00")
        self.assertEqual(l1.cells["subject_contract_names"], "2 份合同")

    def test_l1_paid_rolls_up_over_descendants(self):
        # 核心回归: 一级行无直接流程, 已付须汇总下级(原传 bucket 致恒 0/「—」)。
        rows = self._build_with_two_contracts()
        l1 = next(r for r in rows if r.row_id == "cc-06-00-0000")
        paid_part = l1.cells["subject_contract_amount"].split(" / ")[1]
        self.assertEqual(paid_part, "19,130.00")
        self.assertNotEqual(paid_part, "—")

    def test_l2_and_leaf_still_per_contract(self):
        rows = self._build_with_two_contracts()
        # 三级叶子: 逐合同(单合同 1 行), 已付=本码流程。
        leaf = next(r for r in rows if r.row_id == "cc-06-11-0010")
        self.assertEqual(leaf.cells["subject_contract_amount"], "14,350.00 / 14,350.00")
        self.assertNotIn("份合同", leaf.cells["subject_contract_names"])
        # 二级父科目应显示子科目合同, 但金额仍取合同明细拆分额, 不能取整份合同总额。
        l2 = next(r for r in rows if r.row_id == "cc-06-11-0000")
        self.assertEqual(l2.cells["subject_contract_amount"], "14,350.00 / 14,350.00")
        self.assertNotIn("份合同", l2.cells["subject_contract_names"])


if __name__ == "__main__":
    unittest.main()
