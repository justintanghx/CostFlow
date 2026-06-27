"""owner 2026-06-23 第二组报障回归: 最下面一行下拉看不见(A1) + 识别拆分金额改了不变紫(D4) +
合同无流程也要显合同范围(B1) + 科目视角父级预算自动求和补空(E1)。"""

import unittest

from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem

from costflow import ui_colors
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.split_engine import SplitEngine
from costflow.views.grid import FilterDropdownEditor, Grid, GridRow
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows, set_contract_match_context

_app = QApplication.instance() or QApplication([])


def _rec(rid=1, **vals):
    raw = {k: str(v) for k, v in vals.items()}
    return Record(record_id=rid, excel_row=rid + 1, raw=dict(raw), effective=dict(raw))


def _to_f(s):
    return float(str(s or "0").replace(",", "").replace("$", "") or 0)


class A1BottomRowEditorFlipTest(unittest.TestCase):
    def test_dropdown_editor_flips_up_at_bottom(self):
        # A1: 最下面一行点开下拉, 编辑器若超出可视区底部 → 向上弹, 完整可见。
        g = Grid()
        self.addCleanup(g.deleteLater)
        rows = [GridRow(row_id=f"r{i}", record_id=i, level=3) for i in range(40)]
        for gr in rows:
            gr.cells["recognized_vendor_name"] = "x"
        g.apply_state(rows=rows, mode=ViewMode.FLOW)
        g.resize(900, 400)
        _app.processEvents()
        dele = g.itemDelegate()
        m = g.grid_model()
        col = next(i for i, c in enumerate(m.columns()) if c.key == "recognized_vendor_name")
        vp_h = g.viewport().height()
        ed = FilterDropdownEditor(["aa", "bb", "cc", "dd"], "aa", g.viewport())
        opt = QStyleOptionViewItem()
        opt.rect = QRect(0, vp_h - 20, 160, 22)  # 贴底单元格
        dele.updateEditorGeometry(ed, opt, m.index(39, col))
        self.assertLess(ed.y(), vp_h - 20, "底部编辑器没有向上弹")
        self.assertLessEqual(ed.y() + ed.height(), vp_h + 2, "编辑器仍超出可视区")
        # 顶部行仍向下展开。
        ed2 = FilterDropdownEditor(["aa", "bb"], "aa", g.viewport())
        opt.rect = QRect(0, 5, 160, 22)
        dele.updateEditorGeometry(ed2, opt, m.index(0, col))
        self.assertEqual(ed2.y(), 5)
        ed.deleteLater()
        ed2.deleteLater()


class D4SplitAmountPurpleTest(unittest.TestCase):
    def test_manual_split_amount_edit_turns_cell_purple(self):
        cc = CostCodeIndex([CostCodeEntry("04-02-0010", "A"), CostCodeEntry("09-30-0020", "B")])
        eng = SplitEngine(ProjectIndex([]), cc)
        rec = _rec(
            1,
            sw_project_addr="P",
            sw_cost_code="04-02-0010 | 09-30-0020",
            amount="1000",
            flow_split_amount="400 | 600",
        )
        rows = eng.auto_split(rec)
        leaf = next(r for r in rows if r.level == 3)
        # 手动改识别拆分金额(改小, 不超被拆分总额上限)。
        eng.on_cell_changed(leaf.row_id, "split_amount", "400", "300")
        self.assertEqual(leaf.split_amount, 300.0)  # 编辑确实生效
        grows = build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.FLOW,
            project_resolver=ProjectResolver(ProjectIndex([])),
        )
        grow = next(r for r in grows if r.row_id == leaf.row_id)
        self.assertEqual(grow.cell_backgrounds.get("split_amount"), ui_colors.USER_MODIFIED)


class _CostCodeViewCase(unittest.TestCase):
    def _build(self, cost_codes, *, budgets_by_code=None, names=None, commit=None):
        eng = SplitEngine(ProjectIndex([]), cost_codes)
        set_contract_match_context(
            names_by_code=names or {},
            amount_by_code=commit or {},
            commitment_by_code=commit or {},
        )
        self.addCleanup(set_contract_match_context)  # reset thread-local after test
        return build_rows(
            [],
            eng,
            cost_codes,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(ProjectIndex([])),
            project_budgets_by_code=budgets_by_code or {},
        )

    @staticmethod
    def _row_for(rows, code):
        return next((r for r in rows if (r.raw_cells or {}).get("cc_code") == code), None)


class B1ContractWithoutFlowTest(_CostCodeViewCase):
    def test_contract_shows_in_cost_code_view_without_flow(self):
        # B1: 某科目签了合同但还没流程 → 合同范围列必须显示合同(不能空), 已发生按承诺算。
        cc = CostCodeIndex([CostCodeEntry("01-51-0013", "Temp Power", desc_zh="临时供电")])
        rows = self._build(
            cc,
            names={"01-51-0013": ["Temp Power 合同"]},
            commit={"01-51-0013": 6080.0},
        )
        hdr = self._row_for(rows, "01-51-0013")
        self.assertIsNotNone(hdr)
        self.assertEqual(hdr.cells.get("subject_contract_names"), "Temp Power 合同")
        self.assertEqual(_to_f(hdr.cells.get("subject_incurred_dynamic_cost")), 6080.0)


class E1BudgetParentRollupTest(_CostCodeViewCase):
    @staticmethod
    def _bg(amount):
        return {
            "budget": amount,
            "explicit": "",
            "is_breakdown": False,
            "is_rolled": False,
            "quantity": "1",
            "unit": "ls",
            "unit_price": amount,
            "item": "x",
            "description": "x",
            "remark": "",
        }

    def test_parent_budget_auto_sums_children_when_source_empty(self):
        # E1: 项目预算只在叶子(01-51-0013)给了预算, 父级(01-51-0000)源数据空 → 科目视角父行自动求和补上。
        cc = CostCodeIndex(
            [
                CostCodeEntry("01-51-0000", "Temporary Utilities", desc_zh="临时设施", level=2),
                CostCodeEntry("01-51-0013", "Temp Power", desc_zh="临时供电", level=3),
            ]
        )
        rows = self._build(cc, budgets_by_code={"01-51-0013": [self._bg("6080")]})
        leaf = self._row_for(rows, "01-51-0013")
        parent = self._row_for(rows, "01-51-0000")
        self.assertEqual(_to_f(leaf.cells.get("bg_amount")), 6080.0)
        self.assertIsNotNone(parent)
        self.assertEqual(_to_f(parent.cells.get("bg_amount")), 6080.0)  # 父级自动求和


class F2BudgetDoubleCountTest(_CostCodeViewCase):
    def test_same_code_parent_and_rolled_child_not_doubled(self):
        # F2(owner 2026-06-23): 同一码下「父总计行(写明本码) + 子明细行(子码不在标准库→识别成本码,
        # is_rolled)」不能双计。Roof Truss 父 17,451.50 + 子 17,451.50 → 科目视角应显 17,451.50(原 34,903)。
        cc = CostCodeIndex([CostCodeEntry("06-17-0000", "Roof Truss", desc_zh="屋顶桁架", level=2)])
        pbc = {
            "06-17-0000": [
                {  # 父总计行: 本码、非 rolled、无量价、有金额(纯小计)
                    "budget": "17451.50",
                    "is_breakdown": False,
                    "is_rolled": False,
                    "quantity": "",
                    "unit": "",
                    "unit_price": "",
                    "item": "Roof Truss",
                    "description": "",
                    "remark": "",
                    "explicit": "06-17-0000",
                },
                {  # 子明细行: 原码 06-17-0010(不在标准库)→识别成本码, is_rolled, 带量价
                    "budget": "17451.50",
                    "is_breakdown": False,
                    "is_rolled": True,
                    "quantity": "3173",
                    "unit": "sf",
                    "unit_price": "5.50",
                    "item": "Roof Truss Material",
                    "description": "",
                    "remark": "",
                    "explicit": "06-17-0010",
                },
            ]
        }
        rows = self._build(cc, budgets_by_code=pbc)
        hdr = self._row_for(rows, "06-17-0000")
        self.assertIsNotNone(hdr)
        self.assertEqual(_to_f(hdr.cells.get("bg_amount")), 17451.50)  # 不翻倍


class J1ContractByLedgerCodeTest(_CostCodeViewCase):
    def test_contract_shows_under_its_ledger_code_not_flow_code(self):
        # J1(owner 2026-06-23): 合同只在它自己的拆分 cost code 下显示, 不随流程码重复。流程在 A 码、
        # 归属到拆分码=C 的合同 → 合同范围出现在 C 码行, 绝不出现在 A 码行。
        cc = CostCodeIndex(
            [
                CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
                CostCodeEntry("07-21-0010", "Insulation", desc_zh="保温", level=3),
            ]
        )
        eng = SplitEngine(ProjectIndex([]), cc)
        rec = _rec(1, sw_project_addr="P", sw_cost_code="06-11-0010", amount="500")  # 流程在 A 码
        leaf = next(r for r in eng.auto_split(rec) if r.level in (0, 3))
        leaf.recognized_cost_code = "06-11-0010"
        # 该流程归属合同 X, X 的台账拆分码是 07-21-0010(C), 与流程码 A 不同。
        cbr = {
            leaf.row_id: {
                "contract_id": "X",
                "name": "保温合同",
                "vendor": "ABC",
                "contract_method": "包工包料",
                "total_amount": 9000.0,
                "splits": [("07-21-0010", 9000.0)],
            }
        }
        set_contract_match_context(
            names_by_code={"07-21-0010": ["保温合同"]},
            amount_by_code={"07-21-0010": 9000.0},
            commitment_by_code={"07-21-0010": 9000.0},
        )
        self.addCleanup(set_contract_match_context)
        rows = build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(ProjectIndex([])),
            contracts_by_row=cbr,
        )
        hdr_c = self._row_for(rows, "07-21-0010")
        hdr_a = self._row_for(rows, "06-11-0010")
        self.assertIn("保温合同", hdr_c.cells.get("subject_contract_names") or "")  # C 码显示
        self.assertNotIn("保温合同", hdr_a.cells.get("subject_contract_names") or "")  # A 码不显示


class K1WorkerRecognizedCodeTest(_CostCodeViewCase):
    def test_worker_payment_recognized_code_follows_worker_code(self):
        # K1(owner 2026-06-23): 付给工人的流程, 识别cost code 单元格显示=工人对应Cost Code(=归集码),
        # 不再「归集到 B 码、识别码却仍显 A」。
        cc = CostCodeIndex(
            [
                CostCodeEntry("07-21-0010", "Insulation Labor", desc_zh="保温人工", level=3),
                CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            ]
        )
        eng = SplitEngine(ProjectIndex([]), cc)
        # flow_type/status 给成计入动态(真实工人付款=已批准硬成本), 否则会被科目视角的「否」整行隐去闸排除。
        rec = _rec(
            1,
            sw_project_addr="P",
            sw_cost_code="07-21-0010",
            amount="500",
            payee="Bob",
            flow_type="Speed Lark",
            status="Approved",
        )
        rec.derived["recognized_vendor_name"] = "Bob"
        leaf = next(r for r in eng.auto_split(rec) if r.level in (0, 3))
        leaf.recognized_cost_code = "07-21-0010"  # 流程自身识别码 A
        rows = build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(ProjectIndex([])),
            worker_codes_by_name={"bob": ["06-11-0010"]},  # 工人对应码 B
        )
        flow_rows = [r for r in rows if getattr(r, "record_id", -1) >= 0]
        cells = [fr.cells.get("recognized_cost_code") or "" for fr in flow_rows]
        self.assertTrue(any("06-11-0010" in c for c in cells))  # 识别码跟随工人码 B
        self.assertFalse(any("07-21-0010" in c for c in cells))  # 不再显原码 A


class Scenario3WorkerManualOverrideTest(unittest.TestCase):
    """场景3/4e(owner 2026-06-27 裁决 A·手改优先): 工人付款行**手动**改识别 Cost Code(state='user')
    → 以用户码为准(显示用户码+紫色 4e + 科目归集归用户码), 工人自动码(2026-06-15)只在没手改时生效。
    flag COSTFLOW_HONOR_USER_RECOG_CODE=0 → 退回裁决 B(工人码恒覆盖)。"""

    USER_CODE = "07-21-0010"  # 用户手改成的码 A
    WORKER_CODE = "06-11-0010"  # 工人对应码 B

    def _setup(self):
        cc = CostCodeIndex(
            [
                CostCodeEntry("07-21-0010", "Insulation Labor", desc_zh="保温人工", level=3),
                CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            ]
        )
        eng = SplitEngine(ProjectIndex([]), cc)
        rec = _rec(
            1,
            sw_project_addr="P",
            sw_cost_code="07-21-0010",
            amount="500",
            payee="Bob",
            flow_type="Speed Lark",
            status="Approved",
        )
        rec.derived["recognized_vendor_name"] = "Bob"
        leaf = next(r for r in eng.auto_split(rec) if r.level in (0, 3))
        return cc, eng, rec, leaf

    def _build(self, cc, eng, rec):
        return build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(ProjectIndex([])),
            worker_codes_by_name={"bob": [self.WORKER_CODE]},
        )

    @staticmethod
    def _cc_row(rows, code):
        return next((r for r in rows if (r.raw_cells or {}).get("cc_code") == code), None)

    def test_user_edited_code_wins_over_worker_and_shows_purple(self):
        cc, eng, rec, leaf = self._setup()
        leaf.recognized_cost_code = self.USER_CODE  # 用户手改成 A
        leaf.recognized_cost_code_state = "user"
        rows = self._build(cc, eng, rec)
        flow_rows = [r for r in rows if getattr(r, "record_id", -1) >= 0]
        cells = [fr.cells.get("recognized_cost_code") or "" for fr in flow_rows]
        self.assertTrue(any(self.USER_CODE in c for c in cells), "★手改优先: 显示用户码 A")
        self.assertFalse(any(self.WORKER_CODE in c for c in cells), "★不再被工人码 B 覆盖")
        grow = next(fr for fr in flow_rows if fr.row_id == leaf.row_id)
        self.assertEqual(
            grow.cell_backgrounds.get("recognized_cost_code"),
            ui_colors.USER_MODIFIED,
            "★4e: 手改识别码单元格应变紫",
        )

    def test_worker_code_still_wins_when_not_user_edited(self):
        # K1(2026-06-15)未被破坏: 没手改(state!='user')→ 工人码仍覆盖(回归守卫)。
        cc, eng, rec, leaf = self._setup()
        leaf.recognized_cost_code = self.USER_CODE
        leaf.recognized_cost_code_state = "confirmed"  # 自动识别态(非手改)
        rows = self._build(cc, eng, rec)
        cells = [
            r.cells.get("recognized_cost_code") or ""
            for r in rows
            if getattr(r, "record_id", -1) >= 0
        ]
        self.assertTrue(any(self.WORKER_CODE in c for c in cells), "未手改 → 工人码 B 仍覆盖")
        self.assertFalse(any(self.USER_CODE in c for c in cells))

    def test_grouping_and_amount_under_user_code_not_worker(self):
        # 科目归集 + 财务守恒: 手改后 500 归到用户码 A 行, 工人码 B 行无金额(只换组不丢不重)。
        cc, eng, rec, leaf = self._setup()
        leaf.recognized_cost_code = self.USER_CODE
        leaf.recognized_cost_code_state = "user"
        rows = self._build(cc, eng, rec)
        row_a = self._cc_row(rows, self.USER_CODE)
        row_b = self._cc_row(rows, self.WORKER_CODE)
        self.assertIsNotNone(row_a, "用户码 A 应有科目行")
        self.assertEqual(
            _to_f(row_a.cells.get("subject_incurred_dynamic_cost")), 500.0, "★500 归 A"
        )
        if row_b is not None:
            self.assertEqual(
                _to_f(row_b.cells.get("subject_incurred_dynamic_cost")), 0.0, "★工人码 B 无金额"
            )

    def test_flag_off_reverts_to_worker_code(self):
        # COSTFLOW_HONOR_USER_RECOG_CODE=0 → 退回裁决 B(工人码恒覆盖, 即便手改)。可回退闸守卫。
        from unittest import mock

        cc, eng, rec, leaf = self._setup()
        leaf.recognized_cost_code = self.USER_CODE
        leaf.recognized_cost_code_state = "user"
        with mock.patch("costflow.views.presenter._HONOR_USER_RECOGNIZED_CODE", False):
            rows = self._build(cc, eng, rec)
        cells = [
            r.cells.get("recognized_cost_code") or ""
            for r in rows
            if getattr(r, "record_id", -1) >= 0
        ]
        self.assertTrue(any(self.WORKER_CODE in c for c in cells), "flag off → 退回工人码 B")


class D5UnmatchedShowsOriginalTest(unittest.TestCase):
    def test_door_mismatch_shows_original_name_yellow_not_blank(self):
        # D5 续(owner 2026-06-23): 门牌号不符 → 不硬认成同一项目, 但**不是留空**, 而是显示原流程项目名称 + 黄(unmatched)。
        from costflow.project_map import Project, ProjectIndex

        pidx = ProjectIndex(
            [
                Project(
                    "S0239",
                    "1374 Hampton Dr. Sunnyvale, CA 94087",
                    door_number="1374",
                    is_parent=True,
                )
            ]
        )
        eng = SplitEngine(pidx, CostCodeIndex([CostCodeEntry("04-02-0010", "A")]))
        rec = _rec(1, sw_project_addr="1381 Hampton", sw_cost_code="04-02-0010", amount="1000")
        leaf = next(r for r in eng.auto_split(rec) if r.level in (0, 3))
        self.assertEqual(leaf.recognized_project_name, "1381 Hampton")  # 显原名, 非空
        self.assertEqual(leaf.recognized_project_state, "unmatched")  # 黄: 待确认
        self.assertEqual(leaf.recognized_project_id, "")


if __name__ == "__main__":
    unittest.main()
