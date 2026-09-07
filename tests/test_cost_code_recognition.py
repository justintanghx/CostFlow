"""动态成本大改造 M1 — 识别Cost Code.

Recognition is stamped on 取数叶子 (L0 / L3) during ``auto_split`` against the
「科目释义」dictionary, and the 识别Cost Code column is surfaced as
"code␠Description" (live dict lookup) with yellow on unmatched (D3 keeps the
original code).
"""

import random
import string
import unittest
from difflib import SequenceMatcher

from costflow import ui_colors
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services.budget_recognition import (
    FUZZY_THRESHOLD,
    _indel_superset_candidate,
    recognize_split_cost_code,
)
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows


def _cc_index():
    # owner 2026-06-26 (560 报障): 待发生/超支/结余「二级行算·一级汇总二级」需完整层级(一级/二级/三级),
    # 否则三级的待发生无二级行承载。真实库字典本就是全层级, 这里补齐父级码。
    return CostCodeIndex(
        [
            CostCodeEntry("04-00-0000", "Masonry", desc_zh="砌体", level=1),
            CostCodeEntry("04-42-0000", "Stone Veneer", desc_zh="石材饰面", level=2),
            CostCodeEntry("04-42-0010", "Framing", desc_zh="框架", level=3),
            CostCodeEntry("26-00-0000", "Electrical", desc_zh="电气", level=1),
            CostCodeEntry("26-05-0000", "Rough Electrical", desc_zh="电气粗装", level=2),
            CostCodeEntry("26-05-0010", "Electrical Wiring", desc_zh="电气布线", level=3),
        ]
    )


def _proj_index():
    return ProjectIndex([Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True)])


def _rec(rid, amount="100", **extra):
    raw = {
        "sw_project_addr": "924 Magnolia Dr",
        "amount": amount,
        "flow_type": "Speed Lark",
        "status": "Approved",
    }
    raw.update(extra)
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw), derived={})


class RecognizeSplitCostCodeFnTest(unittest.TestCase):
    def test_code_first_confirmed(self):
        code, desc_zh, state = recognize_split_cost_code("04-42-0010", "", _cc_index())
        self.assertEqual(code, "04-42-0010")
        self.assertEqual(desc_zh, "框架")
        self.assertEqual(state, "confirmed")

    def test_code_first_accepts_combined_form(self):
        code, _desc, state = recognize_split_cost_code("04-42-0010 Framing", "", _cc_index())
        self.assertEqual(code, "04-42-0010")
        self.assertEqual(state, "confirmed")

    def test_fuzzy_on_detail_suggested(self):
        code, _desc, state = recognize_split_cost_code("", "framing labour for walls", _cc_index())
        self.assertEqual(code, "04-42-0010")
        self.assertEqual(state, "suggested")

    def test_unmatched(self):
        code, desc_zh, state = recognize_split_cost_code(
            "ZZ-99-9999", "totally unrelated xyz", _cc_index()
        )
        self.assertEqual(code, "")
        self.assertEqual(desc_zh, "")
        self.assertEqual(state, "unmatched")

    def test_indel_prefilter_is_a_safe_superset_of_difflib_candidates(self):
        rng = random.Random(222)
        alphabet = string.ascii_lowercase + string.digits + " -_"
        adversarial = [
            ("framing labor", "framing labor"),
            ("prefix framing labor suffix", "framing labor"),
            ("abcdefghij", "acegij"),
            ("aaaaabbbbbccccc", "abcabcabc"),
            ("short", "a very long unrelated cost description"),
        ]
        random_pairs = [
            (
                "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 80))),
                "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 80))),
            )
            for _ in range(2_000)
        ]

        for text, candidate in [*adversarial, *random_pairs]:
            difflib_ratio = SequenceMatcher(None, text, candidate).ratio()
            if difflib_ratio >= FUZZY_THRESHOLD:
                self.assertTrue(_indel_superset_candidate(text, candidate))

    def test_indel_prefilter_never_drops_substring_override(self):
        text = f"{'x' * 200} framing labor {'y' * 200}"

        self.assertLess(SequenceMatcher(None, text, "framing labor").ratio(), FUZZY_THRESHOLD)
        self.assertTrue(_indel_superset_candidate(text, "framing labor"))


class RecognizeCostCodeStampTest(unittest.TestCase):
    def test_level0_known_code_recognized(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(1, sw_cost_code="04-42-0010"))
        self.assertEqual(rows[0].level, 0)
        self.assertEqual(rows[0].recognized_cost_code, "04-42-0010")
        self.assertEqual(rows[0].recognized_cost_code_state, "confirmed")
        self.assertEqual(rows[0].recognized_cost_code_desc, "框架")

    def test_split_subject_leaves_each_recognized(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(2, sw_cost_code="04-42-0010 | 26-05-0010", amount="200"))
        leaves = {r.cost_code: r for r in rows if r.level == 3}
        self.assertEqual(leaves["04-42-0010"].recognized_cost_code, "04-42-0010")
        self.assertEqual(leaves["26-05-0010"].recognized_cost_code, "26-05-0010")
        self.assertTrue(all(r.recognized_cost_code_state == "confirmed" for r in leaves.values()))

    def test_unknown_code_unmatched(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(3, sw_cost_code="ZZ-99-9999"))
        self.assertEqual(rows[0].recognized_cost_code, "")
        self.assertEqual(rows[0].recognized_cost_code_state, "unmatched")


class RecognizedCostCodeColumnTest(unittest.TestCase):
    def test_cell_shows_combined_and_yellow_on_unmatched(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rec_known = _rec(10, sw_cost_code="04-42-0010")
        rec_unknown = _rec(11, sw_cost_code="ZZ-99-9999")
        eng.auto_split(rec_known)
        eng.auto_split(rec_unknown)
        rows = build_rows(
            [rec_known, rec_unknown],
            eng,
            _cc_index(),
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(_proj_index()),
        )
        by_rid = {r.row_id: r for r in rows}
        # L0 row id is "<record_id>-L1"
        known = by_rid["10-L1"]
        self.assertEqual(known.cells["sw_cost_code"], "04-42-0010")
        self.assertEqual(known.cells["recognized_cost_code"], "04-42-0010 Framing")
        # D3: unmatched keeps the original Cost Code text + yellow
        unknown = by_rid["11-L1"]
        self.assertEqual(unknown.cells["recognized_cost_code"], "ZZ-99-9999")
        self.assertEqual(
            unknown.cell_backgrounds.get("recognized_cost_code"),
            ui_colors.RECOGNITION_UNMATCHED,
        )

    def test_flow_cost_code_group_headers_use_the_same_combined_identity(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rec_known = _rec(12, sw_cost_code="04-42-0010")
        rec_unknown = _rec(13, sw_cost_code="ZZ-99-9999")
        eng.auto_split(rec_known)
        eng.auto_split(rec_unknown)

        rows = build_rows(
            [rec_known, rec_unknown],
            eng,
            _cc_index(),
            view_mode=ViewMode.FLOW,
            flow_group_by_cost_code=True,
            project_resolver=ProjectResolver(_proj_index()),
        )
        headers = {row.raw_cells.get("recognized_cost_code"): row for row in rows if row.is_group}

        self.assertEqual(headers["04-42-0010"].cells["recognized_cost_code"], "04-42-0010 Framing")
        self.assertEqual(headers["ZZ-99-9999"].cells["recognized_cost_code"], "ZZ-99-9999")
        self.assertEqual(
            headers["ZZ-99-9999"].cell_backgrounds.get("recognized_cost_code"),
            ui_colors.RECOGNITION_UNMATCHED,
        )
        self.assertTrue(all(not header.cells.get("sw_cost_code") for header in headers.values()))


class ApplyRecognizedCostCodeEditTest(unittest.TestCase):
    """M1b: 识别Cost Code 可编辑 — 单选重贴(不动 raw)，多选按码拆行+盖章 user。"""

    def test_single_relabel_keeps_raw_cost_code(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(20, sw_cost_code="04-42-0010"))
        l0 = rows[0]
        self.assertEqual(l0.recognized_cost_code, "04-42-0010")
        # 单选改识别码到另一个字典码 → 只重贴, raw cost_code 不变
        eng.apply_recognized_cost_codes(l0.row_id, ["26-05-0010 Electrical Wiring"], record=None)
        self.assertEqual(l0.recognized_cost_code, "26-05-0010")
        self.assertEqual(l0.recognized_cost_code_state, "user")
        self.assertTrue(l0.is_user_modified)
        self.assertEqual(l0.cost_code, "04-42-0010")  # raw 保留来源

    def test_multi_splits_and_stamps_user_amount_conserved(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rec = _rec(21, sw_cost_code="04-42-0010", amount="200")
        eng.auto_split(rec)
        eng.apply_recognized_cost_codes(
            "21-L1", ["04-42-0010 Framing", "26-05-0010 Electrical Wiring"], record=rec
        )
        leaves = [r for r in eng.rows_by_record[21] if r.level == 3]
        self.assertEqual(len(leaves), 2)
        self.assertEqual({r.recognized_cost_code for r in leaves}, {"04-42-0010", "26-05-0010"})
        self.assertTrue(all(r.recognized_cost_code_state == "user" for r in leaves))
        self.assertEqual(round(sum(r.split_amount for r in leaves), 2), 200.0)

    def test_set_recognized_cost_code_on_leaf_keeps_raw(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rows = eng.auto_split(_rec(22, sw_cost_code="04-42-0010 | 26-05-0010", amount="200"))
        leaf = next(r for r in rows if r.level == 3 and r.cost_code == "04-42-0010")
        eng.set_recognized_cost_code(leaf.row_id, "26-05-0010 Electrical Wiring")
        self.assertEqual(leaf.recognized_cost_code, "26-05-0010")
        self.assertEqual(leaf.recognized_cost_code_state, "user")
        self.assertTrue(leaf.is_user_modified)
        self.assertEqual(leaf.cost_code, "04-42-0010")  # raw 保留


class CostCodeGroupingFlipTest(unittest.TestCase):
    """M2: 科目视角按「识别Cost Code」(裸码)分桶。

    金标快照: 码优先识别(recognized==归一化 cost_code)时各码金额不变(回归红线);
    用户单选重贴(recognized≠raw, raw 不变)后该行改归识别码桶。
    """

    def _headers(self, recs, eng):
        rows = build_rows(
            recs,
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj_index()),
        )
        return {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}

    def test_golden_buckets_sum_by_recognized_code(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        recs = [
            _rec(30, sw_cost_code="04-42-0010", amount="100"),
            _rec(31, sw_cost_code="04-42-0010", amount="50"),
            _rec(32, sw_cost_code="26-05-0010", amount="200"),
        ]
        for r in recs:
            eng.auto_split(r)
        headers = self._headers(recs, eng)
        self.assertEqual(headers["04-42-0010"].cells.get("split_amount"), "150.00")
        self.assertEqual(headers["26-05-0010"].cells.get("split_amount"), "200.00")

    def test_user_relabel_regroups_by_recognized(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        recs = [
            _rec(40, sw_cost_code="04-42-0010", amount="100"),
            _rec(41, sw_cost_code="04-42-0010", amount="50"),
        ]
        for r in recs:
            eng.auto_split(r)
        # 用户把 41 的识别码单选改成 26-05-0010(raw cost_code 仍是 04-42-0010)
        eng.set_recognized_cost_code("41-L1", "26-05-0010 Electrical Wiring")
        headers = self._headers(recs, eng)
        # 翻转后: 40→04-42-0010(100), 41→按识别码 26-05-0010(50)
        self.assertEqual(headers["04-42-0010"].cells.get("split_amount"), "100.00")
        self.assertEqual(headers["26-05-0010"].cells.get("split_amount"), "50.00")


class CostCodeBudgetFromWorkbookTest(unittest.TestCase):
    """M6c-2: 科目视角小计行预算优先取项目预算工作簿(多行求和, D8)。"""

    def test_header_budget_sums_workbook_rows(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rec = _rec(60, sw_cost_code="04-42-0010", amount="100")
        eng.auto_split(rec)
        pbc = {
            "04-42-0010": [
                {
                    "item": "A",
                    "quantity": "10",
                    "unit": "m3",
                    "unit_price": "100",
                    "budget": "1000",
                },
                {"item": "B", "quantity": "5", "unit": "m3", "unit_price": "100", "budget": "500"},
            ]
        }
        rows = build_rows(
            [rec],
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj_index()),
            project_budgets_by_code=pbc,
        )
        headers = {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}
        h = headers["04-42-0010"]
        self.assertEqual(float(h.cells["bg_amount"].replace(",", "")), 1500.0)  # 多行求和
        self.assertEqual(h.cells.get("bg_item"), "")  # Step 2: 多条 → 清单项留空(明细走右键弹窗)
        self.assertEqual(h.cells.get("bg_qty"), "15.0")  # 同单位 m3 → 工程量求和
        self.assertEqual(h.cells.get("bg_unit"), "m3")
        self.assertEqual(h.cells.get("bg_price"), "100.00")  # 派生 1500/15, 非相加 200
        # 三级和二级都展示各自完整范围；这里只有一条叶子，所以两级均为
        # 预算1500 − 已发生(无合同→split 100) = 1400，不能跨层相加。
        self.assertEqual(
            float(h.cells["subject_unincurred_dynamic_cost"].replace(",", "")), 1400.0
        )
        h2 = headers["04-42-0000"]  # 二级行
        self.assertEqual(
            float(h2.cells["subject_unincurred_dynamic_cost"].replace(",", "")), 1400.0
        )

    def test_single_workbook_row_passes_through(self):
        eng = SplitEngine(_proj_index(), _cc_index())
        rec = _rec(61, sw_cost_code="04-42-0010", amount="100")
        eng.auto_split(rec)
        pbc = {"04-42-0010": [{"item": "唯一项", "budget": "888", "remark": "备注X"}]}
        rows = build_rows(
            [rec],
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj_index()),
            project_budgets_by_code=pbc,
        )
        headers = {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}
        h = headers["04-42-0010"]
        self.assertEqual(h.cells.get("bg_item"), "唯一项")  # 单行透传
        self.assertEqual(h.cells.get("bg_remark"), "备注X")
        self.assertEqual(float(h.cells["bg_amount"].replace(",", "")), 888.0)

    def test_empty_budget_shows_blank_not_zero_items(self):
        # owner 2026-06-13: 预算为空的行空着即可, 不显「0 项预算」(码头占位行无量价无金额 → 计入行为空)。
        eng = SplitEngine(_proj_index(), _cc_index())
        rec = _rec(62, sw_cost_code="04-42-0010", amount="100")
        eng.auto_split(rec)
        # 码头占位行: 无 quantity/unit_price/budget → _budget_contrib_rows 返回空 → 0 计入行。
        pbc = {"04-42-0010": [{"item": "", "budget": "", "quantity": "", "unit_price": ""}]}
        rows = build_rows(
            [rec],
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj_index()),
            project_budgets_by_code=pbc,
        )
        h = {r.raw_cells.get("cc_code"): r for r in rows if r.is_group}["04-42-0010"]
        self.assertEqual(h.cells.get("bg_item"), "")  # 不是「0 项预算」
        self.assertEqual(h.cells.get("bg_amount"), "")

    def test_budget_detail_rows_and_flow_contract_grouping(self):
        from costflow.views.presenter import set_contract_match_context

        eng = SplitEngine(_proj_index(), _cc_index())
        r1 = _rec(70, sw_cost_code="04-42-0010", amount="100")
        r2 = _rec(71, sw_cost_code="04-42-0010", amount="50")
        eng.auto_split(r1)
        eng.auto_split(r2)
        contracts_by_row = {"70-L1": {"contract_id": "c1", "name": "合同甲", "amount": 200}}
        set_contract_match_context({"04-42-0010": ["合同甲"]}, set())
        pbc = {"04-42-0010": [{"item": "预A", "budget": "1000"}, {"item": "预B", "budget": "500"}]}
        rows = build_rows(
            [r1, r2],
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            contracts_by_row=contracts_by_row,
            project_resolver=ProjectResolver(_proj_index()),
            project_budgets_by_code=pbc,
        )
        # Step 2(owner 2026-06-13): 严格一行一码 → 不再有内联预算明细行; 该码全部明细存到小计行
        # raw_cells["__budget_detail"], 改右键弹窗只读查看。
        bg_rows = [r for r in rows if r.row_id.startswith("cc-04-42-0010-bg-")]
        self.assertEqual(len(bg_rows), 0)
        header = next(r for r in rows if r.is_group and r.raw_cells.get("cc_code") == "04-42-0010")
        detail = header.raw_cells.get("__budget_detail")
        self.assertEqual(len(detail), 2)
        self.assertEqual(detail[0].get("item"), "预A")
        self.assertEqual(float(str(detail[1].get("budget"))), 500.0)
        # D9: 小计行并入科目块(整块合并)
        self.assertEqual(header.merge_group, "cc-04-42-0010")
        self.assertIn("cc_code", header.shared_columns)
        # J1(owner 2026-06-23): 合同范围/合同金额按**合同台账码**整块竖向合并(block_shared+merge_group),
        # 该码所有流程行显同一组合同(此处合同甲属 04-42-0010), 不再按各流程归属合同分段(旧 span ct-c1/
        # ct-none)。这样合同即便其码下没有流程也能显示, 且绝不在流程所在码重复。
        flow70 = next(r for r in rows if r.row_id == "70-L1")
        self.assertEqual(flow70.cells.get("subject_contract_names"), "合同甲")
        self.assertIn("subject_contract_names", flow70.shared_columns)
        self.assertEqual(flow70.merge_group, "cc-04-42-0010")
        flow71 = next(r for r in rows if r.row_id == "71-L1")
        # 同码整块合并 → flow71 也显该码合同(块共享值), 而非旧的「ct-none」独立分段。
        self.assertEqual(flow71.cells.get("subject_contract_names"), "合同甲")
        self.assertIn("subject_contract_names", flow71.shared_columns)

    def test_footer_no_double_count_with_budget_detail_rows(self):
        from costflow.views.grid_columns import visible_columns
        from costflow.views.presenter import build_footer_row, set_contract_match_context

        set_contract_match_context({}, set())  # 无合同 → 已发生=无合同叶子拆分
        eng = SplitEngine(_proj_index(), _cc_index())
        r1 = _rec(80, sw_cost_code="04-42-0010", amount="100")
        r2 = _rec(81, sw_cost_code="04-42-0010", amount="50")
        eng.auto_split(r1)
        eng.auto_split(r2)
        pbc = {"04-42-0010": [{"item": "A", "budget": "1000"}, {"item": "B", "budget": "500"}]}
        rows = build_rows(
            [r1, r2],
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj_index()),
            project_budgets_by_code=pbc,
        )
        footer = build_footer_row(rows, visible_columns(ViewMode.COST_CODE), ViewMode.COST_CODE)
        # split 合计=流程叶子 150(不含预算明细行/小计行)
        self.assertEqual(float(footer.cells["split_amount"].replace(",", "")), 150.0)
        # 预算合计=小计行 1500(不与预算明细行 1000/500 重复计)
        self.assertEqual(float(footer.cells["bg_amount"].replace(",", "")), 1500.0)
        # 已发生(无合同)=150; 待发生=1500−150=1350; 动态=1500
        self.assertEqual(
            float(footer.cells["subject_incurred_dynamic_cost"].replace(",", "")), 150.0
        )
        self.assertEqual(
            float(footer.cells["subject_unincurred_dynamic_cost"].replace(",", "")), 1350.0
        )
        self.assertEqual(float(footer.cells["subject_dynamic_cost"].replace(",", "")), 1500.0)


class SubjectIncurredOverrideTest(unittest.TestCase):
    """已发生成本是流程+合同台账公式输出，旧覆盖不得篡改它。"""

    def _rows(self, overrides=None):
        from costflow.views.presenter import set_contract_match_context

        set_contract_match_context({}, set())
        eng = SplitEngine(_proj_index(), _cc_index())
        r1 = _rec(90, sw_cost_code="04-42-0010", amount="100")
        eng.auto_split(r1)
        return build_rows(
            [r1],
            eng,
            _cc_index(),
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(_proj_index()),
            analysis_overrides=overrides,
        )

    def _header(self, rows):
        return next(r for r in rows if r.row_id == "cc-04-42-0010")

    def test_default_incurred_is_computed(self):
        h = self._header(self._rows())
        self.assertEqual(float(h.cells["subject_incurred_dynamic_cost"].replace(",", "")), 100.0)

    def test_legacy_override_is_ignored(self):
        h = self._header(self._rows({"cc-04-42-0010": {"subject_incurred_dynamic_cost": "777"}}))
        self.assertEqual(float(h.cells["subject_incurred_dynamic_cost"].replace(",", "")), 100.0)
        self.assertEqual(float(h.cells["subject_dynamic_cost"].replace(",", "")), 100.0)

    def test_empty_override_restores_computed(self):
        h = self._header(self._rows({"cc-04-42-0010": {"subject_incurred_dynamic_cost": ""}}))
        self.assertEqual(float(h.cells["subject_incurred_dynamic_cost"].replace(",", "")), 100.0)


if __name__ == "__main__":
    unittest.main()
