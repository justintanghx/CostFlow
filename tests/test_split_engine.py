import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import LABEL_NONE, SplitEngine


def make_record(record_id=1, **values):
    raw = {key: str(value) for key, value in values.items()}
    return Record(record_id=record_id, excel_row=record_id + 1, raw=dict(raw), effective=dict(raw))


def make_engine(valid_codes=None):
    entries = [CostCodeEntry(code=code, description=code) for code in (valid_codes or [])]
    return SplitEngine(ProjectIndex([]), CostCodeIndex(entries))


def _leaves(rows):
    """取数叶子 = 无子行的行(两层: 拆分科目行 L3 / 无需拆分行 L0)。"""
    parents = {r.parent_row_id for r in rows if r.parent_row_id}
    return [r for r in rows if r.row_id not in parents]


def test_payment_entry_amounts_preserve_repeated_project_empty_code_and_own_description(monkeypatch):
    from costflow.services import budget_recognition

    details = [f"line {i}" for i in range(32)]
    amounts = [0, *([1000] * 30), 27881.36]
    record = make_record(sw_project_addr=" | ".join(["Project A"] * 32),
                         sw_cost_code="", flow_split_amount=" | ".join(map(str, amounts)),
                         desc_details=" | ".join(details), desc_reason="parent description",
                         amount="57881.36")
    seen = []

    def recognize(raw, detail, index, *, expense_context):
        assert expense_context == {"supplier": ""}
        seen.append((raw, detail))
        return "", "", "unmatched"

    monkeypatch.setattr(budget_recognition, "recognize_split_cost_code", recognize)
    engine = make_engine()
    rows = engine.auto_split(record)
    leaves = _leaves(rows)
    assert len(leaves) == 32
    assert [r.split_amount for r in leaves] == amounts
    assert round(sum(r.split_amount for r in leaves), 2) == 57881.36
    assert all(r.project_name == "Project A" and r.cost_code == "" for r in leaves)
    assert seen == [("", detail) for detail in details]
    seen.clear()
    for row in leaves:
        engine._recognize_cost_code_row(row, record)
    assert seen == [("", detail) for detail in details]


def test_payment_entry_amounts_keep_empty_cost_code_positions():
    for projects in ("Project A", "A|B|C"):
        for last_code in ("01-00-0000", "02-00-0000"):
            record = make_record(sw_project_addr=projects, sw_cost_code=f"01-00-0000||{last_code}",
                                 flow_split_amount="10|20|30", amount="60")
            leaves = _leaves(make_engine(["01-00-0000", "02-00-0000"]).auto_split(record))
            assert [(row.cost_code, row.split_amount) for row in leaves] == [
                ("01-00-0000", 10), ("", 20), (last_code, 30)]


def test_payment_item_reason_fallback_never_borrows_parent_or_shifts_empty_positions(monkeypatch):
    from costflow.services import budget_recognition

    seen = []
    def recognize(raw, detail, index, *, expense_context):
        assert expense_context == {"supplier": ""}
        seen.append(detail)
        return "", "", "unmatched"

    monkeypatch.setattr(budget_recognition, "recognize_split_cost_code", recognize)
    for reasons, expected in (("first||third", ["first", "", "third"]),
                              ("parent aggregate", ["", "", ""])):
        seen.clear()
        make_engine().auto_split(make_record(flow_type="Payment - Project Expense (Hard Cost)",
            sw_project_addr="A", sw_cost_code="", amount="60", flow_split_amount="10|20|30",
            desc_details="", desc_reason=reasons))
        assert seen == expected


class PureHelpersTest(unittest.TestCase):
    """识别重构用的纯函数(无 Qt/DB)。"""

    def test_equal_split_last_absorbs_remainder(self):
        from costflow.split_engine import SplitEngine

        self.assertEqual(SplitEngine._equal_split(200, 2), [100.0, 100.0])
        self.assertEqual(SplitEngine._equal_split(100, 3), [33.33, 33.33, 33.34])
        self.assertEqual(SplitEngine._equal_split(0, 3), [0.0, 0.0, 0.0])
        self.assertEqual(SplitEngine._equal_split(50, 0), [])
        # 和恒等于 round(total,2)
        self.assertEqual(round(sum(SplitEngine._equal_split(100, 3)), 2), 100.0)
        self.assertEqual(round(sum(SplitEngine._equal_split(99.99, 4)), 2), 99.99)

    def test_prior_basis_is_calc(self):
        from costflow import amount_classifier as ac
        from costflow.split_engine import SplitEngine, SplitRow

        def row(basis):
            return SplitRow(
                row_id="x",
                record_id=1,
                parent_row_id="p",
                level=3,
                sort_order=0,
                split_basis=basis,
            )

        self.assertTrue(SplitEngine._prior_basis_is_calc([row(ac.BASIS_CALC), row(ac.BASIS_CALC)]))
        self.assertFalse(
            SplitEngine._prior_basis_is_calc([row(ac.BASIS_CALC), row(ac.BASIS_AVERAGE)])
        )
        self.assertFalse(SplitEngine._prior_basis_is_calc([]))

    def test_normalize_picks(self):
        from costflow.constants import EMPTY_PROJECT_LABEL, UNMATCHED_PROJECT_LABEL
        from costflow.split_engine import SplitEngine

        self.assertEqual(SplitEngine._normalize_picks(["A | B", "B", "  C  "]), ["A", "B", "C"])
        self.assertEqual(
            SplitEngine._normalize_picks([EMPTY_PROJECT_LABEL, UNMATCHED_PROJECT_LABEL, "A"]),
            ["A"],
        )
        self.assertEqual(
            SplitEngine._normalize_picks(["空项目名称", "A"]),
            ["空项目名称", "A"],
        )
        self.assertEqual(SplitEngine._normalize_picks("X | Y"), ["X", "Y"])

    def test_project_recognition_row_uses_leaf_self_in_two_layer(self):
        # 两层: 识别落在取数叶子自身(拆分科目行 L3 / 无需拆分行 L0), 不再爬父。
        from costflow.cost_rollup import project_recognition_row
        from costflow.split_engine import SplitRow

        class _Eng:
            all_rows = {}

        eng = _Eng()
        l3 = SplitRow(
            "r-L3-0", 1, "r-L1", 3, 1, project_name="P", cost_code="01", recognized_project_id="X"
        )
        l0 = SplitRow("r2-L1", 2, None, 0, 0, project_name="Q", recognized_project_id="Y")
        eng.all_rows = {l3.row_id: l3, l0.row_id: l0}
        self.assertIs(project_recognition_row(l3, eng), l3)  # 拆分科目行→自身
        self.assertIs(project_recognition_row(l0, eng), l0)  # 无需拆分行→自身


class RecognizedProjectKeepsRawTest(unittest.TestCase):
    """★铁律(owner 2026-06-22): 编辑「识别项目名称」绝不能改「流程项目名称」(原始流程数据)。

    回归守护: 在拆分科目行(L3 叶子)上 apply_recognized_projects 只动 recognized_project_*,
    project_name(= 流程项目名称列的源)必须保持源流水原值。"""

    def _leaf_engine(self):
        from costflow.project_map import Project

        eng = SplitEngine(
            ProjectIndex([Project(project_id="P-9", name="Maple Villa")]),
            CostCodeIndex(
                [
                    CostCodeEntry(code="04-02-0010", description="x"),
                    CostCodeEntry(code="09-30-0020", description="y"),
                ]
            ),
        )
        rec = make_record(
            1,
            sw_project_addr="100 Main St",
            sw_cost_code="04-02-0010 | 09-30-0020",
            amount="1000",
            flow_split_amount="400 | 600",
        )
        rows = eng.auto_split(rec)
        leaf = next(r for r in rows if r.level == 3)
        return eng, rec, leaf

    def test_recognized_edit_on_leaf_does_not_touch_project_name(self):
        eng, rec, leaf = self._leaf_engine()
        assert leaf.project_name == "100 Main St"
        eng.apply_recognized_projects(leaf.row_id, ["Maple Villa"], record=rec)
        # 识别项目名称 / 冻结 id 更新, 整行标记 user-modified...
        self.assertEqual(leaf.recognized_project_name, "Maple Villa")
        self.assertEqual(leaf.recognized_project_id, "P-9")
        self.assertTrue(leaf.is_user_modified)
        # ...但「流程项目名称」(原始数据)纹丝不动。
        self.assertEqual(leaf.project_name, "100 Main St")

    def test_recognized_edit_unmatched_literal_keeps_raw_project(self):
        eng, rec, leaf = self._leaf_engine()
        eng.apply_recognized_projects(leaf.row_id, ["我手工指定的项目"], record=rec)
        self.assertEqual(leaf.recognized_project_name, "我手工指定的项目")
        self.assertEqual(leaf.recognized_project_id, "")  # 未命中主数据 → 字面名
        self.assertEqual(leaf.project_name, "100 Main St")  # 仍是原始流程项目名称


class SplitEngineTest(unittest.TestCase):
    def test_auto_split_returns_unsplit_row_for_single_project_and_code(self):
        record = make_record(
            sw_project_addr="Project A",
            sw_cost_code="01-00-0000",
            amount="123.45",
        )

        rows = make_engine(["01-00-0000"]).auto_split(record)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level_label, LABEL_NONE)
        self.assertEqual(rows[0].split_dim, "none")
        self.assertEqual(rows[0].project_name, "Project A")
        self.assertEqual(rows[0].cost_code, "01-00-0000")
        self.assertEqual(rows[0].split_amount, 123.45)

    def test_auto_split_leaves_item_16_blank_when_amount_and_flow_split_are_blank(self):
        record = make_record(
            sw_project_addr="Project A",
            sw_cost_code="01-00-0000",
            amount="",
            flow_split_amount="",
        )

        rows = make_engine(["01-00-0000"]).auto_split(record)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level_label, LABEL_NONE)
        self.assertEqual(rows[0].cost_code, "")
        self.assertEqual(rows[0].split_amount, 0.0)
        self.assertEqual(rows[0].split_basis, "")

    def test_auto_split_by_project_uses_flow_split_amounts(self):
        record = make_record(
            sw_project_addr="Project A | Project B",
            sw_cost_code="01-00-0000",
            amount="300",
            flow_split_amount="100|200",
        )

        rows = make_engine(["01-00-0000"]).auto_split(record)

        # 两层: 流程行 → 每项目1条拆分科目行(共享单码), 无中间拆分项目行。
        self.assertEqual([r.level for r in rows], [1, 3, 3])
        self.assertEqual(rows[0].split_dim, "project")
        self.assertEqual(
            [(r.project_name, r.cost_code, r.split_amount) for r in _leaves(rows)],
            [
                ("Project A", "01-00-0000", 100.0),
                ("Project B", "01-00-0000", 200.0),
            ],
        )
        self.assertEqual(rows[0].split_amount, 300.0)  # 流程行=Σ叶子

    def test_multi_project_repeated_single_code_is_case_a_flat(self):
        # 真实 bug(流程 202602270128): 3 项目共用 1 个成本码, 源里把同码按金额段重复列了
        # 2 次(flow_split 只 2 段)。两层: 按"去重后单科目"走 Case A → 流程行 + 3 条拆分科目行
        # (共享码), 不再每项目两行(原三层 bug 的核心)。
        record = make_record(
            sw_project_addr="940 Altschul | 2 | 4",
            sw_cost_code="08-10-0020|08-10-0020",
            flow_split_amount="140.00|107.52",
            amount="270.73",
        )
        rows = make_engine(["08-10-0020"]).auto_split(record)
        self.assertEqual(rows[0].split_dim, "project")  # Case A(共享单码), 非 mismatch
        self.assertEqual([r.level for r in rows], [1, 3, 3, 3])
        leaves = _leaves(rows)
        self.assertEqual(len(leaves), 3)  # 3 条拆分科目行
        self.assertTrue(all(r.cost_code == "08-10-0020" for r in leaves))
        self.assertEqual(rows[0].split_amount, round(sum(r.split_amount for r in leaves), 2))

    def test_auto_split_warns_when_cost_code_counts_do_not_match_projects(self):
        record = make_record(
            sw_project_addr="Project A | Project B",
            sw_cost_code="01-00-0000 | 02-00-0000 | 03-00-0000",
            amount="300",
            flow_split_amount="100|200",
        )

        rows = make_engine(["01-00-0000", "02-00-0000", "03-00-0000"]).auto_split(record)

        # mismatch(两层): 流程行 + 每项目1条拆分科目行(合并码写行上 + 整条标红), 等用户逐行选码。
        self.assertEqual(rows[0].split_dim, "both")
        self.assertEqual([r.level for r in rows], [1, 3, 3])
        leaves = _leaves(rows)
        self.assertTrue(all("cost_code_count_mismatch" in r.warning_flags for r in leaves))
        self.assertTrue(all(r.cost_code == "01-00-0000 | 02-00-0000 | 03-00-0000" for r in leaves))

    def test_case1_single_project_keeps_duplicate_cost_codes_by_position(self):
        # 用户案例①：单项目，成本码含重复，流程拆分金额按位置对应 → 保留 3 条拆分科目行。
        record = make_record(
            sw_project_addr="16970 Cypress Way",
            sw_cost_code="09-60-0030|09-60-0030|08-10-0030",
            flow_split_amount="11970.00|15000.00|5000.00",
            amount="31970",
        )
        rows = make_engine(["09-60-0030", "08-10-0030"]).auto_split(record)

        self.assertEqual(rows[0].split_dim, "cost_code")
        self.assertEqual([r.level for r in rows], [1, 3, 3, 3])
        self.assertEqual(
            [(r.project_name, r.cost_code, r.split_amount) for r in _leaves(rows)],
            [
                ("16970 Cypress Way", "09-60-0030", 11970.0),
                ("16970 Cypress Way", "09-60-0030", 15000.0),
                ("16970 Cypress Way", "08-10-0030", 5000.0),
            ],
        )

    def test_case2_multi_project_pairs_by_flow_detail_order(self):
        # 用户案例②：流程项目名称顺序错误，按流程详情顺序配对成本码/金额。
        record = make_record(
            sw_project_addr="8120 White Oak Ave | 8126 White Oak Ave | 1258 Doral",
            sw_cost_code="08-10-0020|08-10-0020|09-90-0030",
            flow_split_amount="15161.60|9888.00|41200",
            desc_details="8126 White Oak Ave | 1258 Doral | 8120 White Oak Ave",
            amount="66249.60",
        )
        rows = make_engine(["08-10-0020", "09-90-0030"]).auto_split(record)

        self.assertEqual(rows[0].split_dim, "both")
        self.assertEqual(
            [(r.project_name, r.cost_code, r.split_amount) for r in _leaves(rows)],
            [
                ("8126 White Oak Ave", "08-10-0020", 15161.60),
                ("1258 Doral", "08-10-0020", 9888.0),
                ("8120 White Oak Ave", "09-90-0030", 41200.0),
            ],
        )
        self.assertTrue(all("project_order_unconfirmed" not in r.warning_flags for r in rows))

    def test_multi_project_without_flow_detail_flags_order_unconfirmed(self):
        # 流程详情给不出可靠顺序 → 按原顺序配对并整组标记待确认 (决策2)。
        record = make_record(
            sw_project_addr="8120 White Oak Ave | 8126 White Oak Ave | 1258 Doral",
            sw_cost_code="08-10-0020|08-10-0020|09-90-0030",
            flow_split_amount="15161.60|9888.00|41200",
            desc_details="May 1-13",
            amount="66249.60",
        )
        rows = make_engine().auto_split(record)

        leaves = _leaves(rows)
        self.assertEqual(
            [r.project_name for r in leaves],
            ["8120 White Oak Ave", "8126 White Oak Ave", "1258 Doral"],
        )
        self.assertTrue(all("project_order_unconfirmed" in r.warning_flags for r in leaves))

    def test_subtree_row_ids_returns_l1_plus_children(self):
        # 项目⑤：打开上级完整行应连带拆分科目行。两层下无拆分项目行。
        record = make_record(
            sw_project_addr="Project A | Project B | Project C",
            sw_cost_code="01-00-0000",
            amount="300",
            flow_split_amount="100|100|100",
        )
        engine = make_engine(["01-00-0000"])
        rows = engine.auto_split(record)
        l1 = rows[0]
        leaf_first = rows[1]

        # 流程行的子树 = 全部行。
        self.assertEqual(engine.subtree_row_ids(l1.row_id), {r.row_id for r in rows})
        # 叶子拆分科目行的子树 = 自己。
        self.assertEqual(engine.subtree_row_ids(leaf_first.row_id), {leaf_first.row_id})
        self.assertEqual(engine.subtree_row_ids("missing"), set())

    def test_zero_amount_entry_is_kept(self):
        # 真实数据 B：单项目两成本码、金额 41200|0 → 保留 0 元分项行。
        record = make_record(
            sw_project_addr="6418 Elmhurst Ave",
            sw_cost_code="06-11-0010|06-11-0020",
            flow_split_amount="41200.00|0.00",
            amount="41200",
        )
        rows = make_engine(["06-11-0010", "06-11-0020"]).auto_split(record)

        self.assertEqual([r.split_amount for r in _leaves(rows)], [41200.0, 0.0])

    def test_labor_detail_uses_clean_l1_name_not_days_at_prefix(self):
        # 真实行 0038：流程详情用 "N days at <项目>" 劳务措辞。拆分科目行名字必须显示
        # 干净的 L1 项目名（"1585"），而不是 "6 days at 1585"——后者会让项目筛选
        # 精确匹配失败、整条流程在主窗口消失 (item 1C)。
        record = make_record(
            sw_project_addr="1585 | 374 s | 15851 Izorah way | 906",
            sw_cost_code="01-21-0016 Contractor Overhead",
            amount="3107.5",
            desc_reason="Romeo Gomez labor   16-31 Oct  14 days 1h *220",
            desc_details="6 days at 1585|3 days 1h at 374 s|4 days at 15851 Izorah way|1 day at 906",
        )
        rows = make_engine(["01-21-0016 Contractor Overhead"]).auto_split(record)

        leaves = _leaves(rows)
        self.assertEqual(
            [r.project_name for r in leaves],
            ["1585", "374 S", "15851 Izorah Way", "906"],
        )

    def test_multi_project_without_breakdown_flags_assumed_average(self):
        # D类(决策b)：源数据无每项目工天/金额 → 平均分 + amount_assumed_average 标红。
        record = make_record(
            sw_project_addr="1024 | 6092",
            sw_cost_code="01-00-0000",
            amount="100",
            desc_reason="Material purchase",
            desc_details="",
        )
        rows = make_engine(["01-00-0000"]).auto_split(record)
        leaves = _leaves(rows)
        self.assertEqual([r.split_amount for r in leaves], [50.0, 50.0])
        self.assertTrue(all("amount_assumed_average" in r.warning_flags for r in leaves))

    def test_labor_detail_clean_name_follows_detail_order(self):
        # 流程详情顺序与 L1 顺序不同 → 名字仍是干净 L1，但按流程详情顺序排列，
        # 以保持与金额/成本码的配对 (决策Q2/Q3)。
        record = make_record(
            sw_project_addr="1585 | 906",
            sw_cost_code="01-21-0016",
            amount="1540",
            desc_reason="labor 7 days *220",
            desc_details="1 day at 906|6 days at 1585",
        )
        rows = make_engine(["01-21-0016"]).auto_split(record)

        leaves = _leaves(rows)
        self.assertEqual([r.project_name for r in leaves], ["906", "1585"])


class ApplyReceiptSplitTest(unittest.TestCase):
    """req1: AI 读零售小票 → 一键生成多条拆分科目行(★Σ拆分=流程额, owner 铁律)。"""

    def _seed_single_project(self, eng, amount, project="560 Madrone"):
        import costflow.amount_classifier as ac

        eng.rebuild_record_structure(
            1, [{"name": project, "pick": project, "codes": [("", amount, ac.BASIS_CALC, [])]}]
        )

    def test_codes_sum_exactly_no_remainder(self):
        eng = make_engine(["26-00-0000", "22-00-0000", "09-30-0000"])
        self._seed_single_project(eng, 945.18)
        res = eng.apply_receipt_split(
            1,
            [("26-00-0000", 300.0), ("22-00-0000", 400.0), ("09-30-0000", 245.18)],
            record=make_record(1, amount="945.18"),
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.remainder, 0.0)
        leaves = _leaves(eng.rows_by_record[1])
        self.assertEqual(len(leaves), 3)
        self.assertEqual(round(sum(lf.split_amount for lf in leaves), 2), 945.18)
        self.assertEqual(
            {lf.cost_code for lf in leaves}, {"26-00-0000", "22-00-0000", "09-30-0000"}
        )

    def test_gap_adds_balancing_remainder_row(self):
        # 各码合计 700 < 流程额 1000 → 自动补一条 300 的"待核对"空码余额行(求和=1000)。
        eng = make_engine(["26-00-0000", "22-00-0000"])
        self._seed_single_project(eng, 1000.0)
        res = eng.apply_receipt_split(
            1, [("26-00-0000", 400.0), ("22-00-0000", 300.0)], record=make_record(1, amount="1000")
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.remainder, 300.0)
        leaves = _leaves(eng.rows_by_record[1])
        self.assertEqual(len(leaves), 3)  # 2 码 + 1 余额行
        self.assertEqual(round(sum(lf.split_amount for lf in leaves), 2), 1000.0)
        empties = [lf for lf in leaves if not lf.cost_code]
        self.assertEqual(len(empties), 1)
        self.assertEqual(empties[0].split_amount, 300.0)

    def test_multi_project_row_is_skipped(self):
        import costflow.amount_classifier as ac

        eng = make_engine([])
        eng.rebuild_record_structure(
            1,
            [
                {"name": "A", "pick": "A", "codes": [("x", 500.0, ac.BASIS_CALC, [])]},
                {"name": "B", "pick": "B", "codes": [("y", 500.0, ac.BASIS_CALC, [])]},
            ],
        )
        res = eng.apply_receipt_split(
            1, [("c1", 600.0), ("c2", 400.0)], record=make_record(1, amount="1000")
        )
        self.assertFalse(res.ok)
        self.assertIn("多个项目", res.reason)

    def test_empty_codes_returns_not_ok(self):
        eng = make_engine([])
        res = eng.apply_receipt_split(1, [], record=make_record(1, amount="100"))
        self.assertFalse(res.ok)

    def test_all_rows_user_modified_and_receipt_basis(self):
        import costflow.amount_classifier as ac

        eng = make_engine(["26-00-0000", "22-00-0000"])
        self._seed_single_project(eng, 700.0)
        eng.apply_receipt_split(
            1, [("26-00-0000", 400.0), ("22-00-0000", 300.0)], record=make_record(1, amount="700")
        )
        rows = eng.rows_by_record[1]
        self.assertTrue(all(r.is_user_modified for r in rows))
        coded = [r for r in _leaves(rows) if r.cost_code]
        self.assertTrue(all(r.split_basis == ac.BASIS_RECEIPT for r in coded))


if __name__ == "__main__":
    unittest.main()
