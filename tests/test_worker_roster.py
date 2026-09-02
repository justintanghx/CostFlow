"""动态成本大改造 II — M3: 工人名单视角 + 共用多Code归位规则 (R2)。
修复批2·条11-3: 识别工人名称(归一标准供应商)+ 已申请支付金额按识别名匹配。"""

import os
import tempfile
import unittest

from costflow import ui_colors
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import Database, WorkerRosterDAO
from costflow.project_map import Project, ProjectIndex, ProjectResolver
from costflow.schema import Record
from costflow.services.worker_attribution import attribute_code
from costflow.split_engine import SplitEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.presenter import build_rows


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


class WorkerAttributionTest(unittest.TestCase):
    def test_leaf_own_code_wins(self):
        self.assertEqual(attribute_code("06-11-0010", ["09-91-0010"]), ("06-11-0010", False))

    def test_fallback_single_worker_code(self):
        self.assertEqual(attribute_code("", ["06-11-0010"]), ("06-11-0010", False))

    def test_fallback_multi_is_ambiguous(self):
        self.assertEqual(attribute_code("", ["06-11-0010", "09-91-0010"]), ("", True))

    def test_no_codes_no_ambiguity(self):
        self.assertEqual(attribute_code("", []), ("", False))


class WorkerRosterViewTest(unittest.TestCase):
    def _rows(self, records, workers, cost_codes=None):
        codes = cost_codes or _cc_index()
        eng = SplitEngine(_proj(), codes)
        for r in records:
            eng.auto_split(r)
        return build_rows(
            records,
            eng,
            codes,
            view_mode=ViewMode.WORKER_ROSTER,
            project_resolver=ProjectResolver(_proj()),
            worker_roster=workers,
        )

    def test_multi_trade_rows_name_span_and_applied_total(self):
        workers = [
            {
                "id": "w1",
                "worker_name": "张三",
                "labor_trade": "木工",
                "scope_cost_code": "06-11-0010",
            },
            {
                "id": "w2",
                "worker_name": "张三",
                "labor_trade": "油漆",
                "scope_cost_code": "09-91-0010",
            },
            {"id": "w3", "worker_name": "李四", "labor_trade": "水电", "scope_cost_code": ""},
        ]
        recs = [
            _rec(1, "张三", "100", sw_cost_code="06-11-0010"),
            _rec(2, "张三", "50", sw_cost_code="06-11-0010"),
        ]
        rows = self._rows(recs, workers)
        worker_rows = [r for r in rows if r.raw_cells.get("worker_id")]
        self.assertEqual(len(worker_rows), 3)
        # 张三两行同 merge_group(姓名/已申请竖向合并)
        zhang_rows = [r for r in worker_rows if r.merge_group == "worker-person-张三"]
        self.assertEqual(len(zhang_rows), 2)
        # 已申请=150 在张三首行, 第二行靠合并不重复
        self.assertEqual(float(zhang_rows[0].cells["wk_applied_amount"].replace(",", "")), 150.0)
        self.assertEqual(zhang_rows[1].cells.get("wk_applied_amount", ""), "")
        self.assertIn("wk_name", zhang_rows[0].shared_columns)
        self.assertIn("wk_applied_amount", zhang_rows[0].shared_columns)
        # 工种各自
        self.assertEqual({r.cells.get("wk_trade") for r in zhang_rows}, {"木工", "油漆"})
        # 末尾空白新增工人行
        blanks = [r for r in rows if r.row_id == "worker-"]
        self.assertEqual(len(blanks), 1)

    def test_worker_cost_code_uses_dictionary_display_and_keeps_raw_identity(self):
        codes = CostCodeIndex(
            [
                CostCodeEntry("06-11-0010", "Framing Labor"),
                CostCodeEntry("07-00-0010", ""),
            ]
        )
        workers = [
            {
                "id": "known",
                "worker_name": "Known",
                "labor_trade": "Framing",
                "scope_cost_code": "06-11-0010",
            },
            {
                "id": "unknown",
                "worker_name": "Unknown",
                "labor_trade": "Other",
                "scope_cost_code": "99-99-9999",
            },
            {
                "id": "blank-description",
                "worker_name": "Blank Description",
                "labor_trade": "Other",
                "scope_cost_code": "07-00-0010",
            },
        ]

        rows = {
            row.raw_cells["worker_id"]: row
            for row in self._rows([], workers, cost_codes=codes)
            if row.raw_cells.get("worker_id")
        }

        assert rows["known"].cells["wk_cost_code"] == "06-11-0010 Framing Labor"
        assert rows["known"].raw_cells["scope_cost_code"] == "06-11-0010"
        assert "wk_cost_code" not in rows["known"].cell_backgrounds
        for worker_id, raw_code in (
            ("unknown", "99-99-9999"),
            ("blank-description", "07-00-0010"),
        ):
            assert rows[worker_id].cells["wk_cost_code"] == raw_code
            assert rows[worker_id].raw_cells["scope_cost_code"] == raw_code
            assert (
                rows[worker_id].cell_backgrounds["wk_cost_code"]
                == ui_colors.RECOGNITION_UNMATCHED
            )

    def test_cost_code_dropdown_displays_combined_but_edits_bare_dictionary_code(self):
        from types import SimpleNamespace

        from costflow.app.controllers.project_resolution import ProjectResolutionMixin
        from costflow.views.grid_columns import GridRow

        codes = CostCodeIndex(
            [
                CostCodeEntry("06-11-0010", "Framing Labor"),
                CostCodeEntry("07-00-0010", ""),
            ]
        )
        choices = ProjectResolutionMixin._dropdown_options(
            SimpleNamespace(_costflow_cost_codes=codes),
            "cost_codes",
            GridRow(row_id="worker-known", record_id=-1, level=0),
        )

        assert [(choice.label, choice.semantic_value) for choice in choices] == [
            ("06-11-0010 Framing Labor", "06-11-0010")
        ]

    def test_blank_trade_rows_dropped_when_real_exists(self):
        # 条11 后续(owner 2026-06-15)去空行: 工人有真实工种行 + 历史空工种行 → 只显真实工种行。
        workers = [
            {"id": "b1", "worker_name": "周七", "labor_trade": "", "scope_cost_code": ""},
            {
                "id": "b2",
                "worker_name": "周七",
                "labor_trade": "框架工人",
                "scope_cost_code": "06-11-0010",
            },
        ]
        rows = self._rows([], workers)
        wr = [r for r in rows if r.merge_group == "worker-person-周七"]
        self.assertEqual(len(wr), 1)  # 一个工种 → 一行(空工种行被丢)
        self.assertEqual(wr[0].cells.get("wk_trade"), "框架工人")

    def test_worker_with_only_blank_trade_keeps_one_row(self):
        # 全无工种 → 留一行(供填), 不消失。
        workers = [{"id": "c1", "worker_name": "吴九", "labor_trade": "", "scope_cost_code": ""}]
        rows = self._rows([], workers)
        wr = [r for r in rows if r.merge_group == "worker-person-吴九"]
        self.assertEqual(len(wr), 1)

    def test_unmatched_recognized_name_keeps_source_text_yellow(self):
        # 供应商名单未命中时，识别列保留原工人姓名并黄色提示；
        # 已申请支付金额仍按同一原名统计。
        workers = [
            {
                "id": "d1",
                "worker_name": "张三",
                "labor_trade": "木工",
                "scope_cost_code": "06-11-0010",
            }
        ]
        recs = [_rec(1, "张三", "100", sw_cost_code="06-11-0010")]
        rows = self._rows(recs, workers)
        wr = next(r for r in rows if r.raw_cells.get("worker_id") == "d1")
        self.assertEqual(wr.cells.get("wk_recognized_name", ""), "张三")
        self.assertEqual(
            wr.cell_backgrounds.get("wk_recognized_name"),
            ui_colors.RECOGNITION_UNMATCHED,
        )
        self.assertEqual(
            float(wr.cells["wk_applied_amount"].replace(",", "")), 100.0
        )  # 仍按原名统计

    def test_applied_only_matches_exact_name(self):
        workers = [
            {
                "id": "w1",
                "worker_name": "张三",
                "labor_trade": "木工",
                "scope_cost_code": "06-11-0010",
            }
        ]
        recs = [_rec(1, "王五", "100", sw_cost_code="06-11-0010")]  # 不同名
        rows = self._rows(recs, workers)
        wr = next(r for r in rows if r.raw_cells.get("worker_id") == "w1")
        self.assertEqual(wr.cells.get("wk_applied_amount", ""), "")

    def test_applied_excludes_non_dynamic_flows(self):
        # owner 2026-06-24: 工人「已申请支付金额」与科目/供应商口径统一——打回(Recalled)/撤回/手动
        # 「否」流程不计入(此前漏排, 致工人金额含非动态流程虚高)。
        workers = [
            {
                "id": "w1",
                "worker_name": "张三",
                "labor_trade": "木工",
                "scope_cost_code": "06-11-0010",
            }
        ]
        eng = SplitEngine(_proj(), _cc_index())
        r1 = _rec(1, "张三", "100", sw_cost_code="06-11-0010")  # Approved → 计入 100
        r2 = _rec(2, "张三", "200", sw_cost_code="06-11-0010", status="Recalled")  # 打回 → 不计入
        r3 = _rec(3, "张三", "400", sw_cost_code="06-11-0010")  # Approved 但手动「否」→ 不计入
        for r in (r1, r2, r3):
            eng.auto_split(r)
        r3.derived["include_in_dynamic"] = "否"
        rows = build_rows(
            [r1, r2, r3],
            eng,
            _cc_index(),
            view_mode=ViewMode.WORKER_ROSTER,
            project_resolver=ProjectResolver(_proj()),
            worker_roster=workers,
        )
        wr = next(r for r in rows if r.raw_cells.get("worker_id") == "w1")
        self.assertEqual(float(wr.cells["wk_applied_amount"].replace(",", "")), 100.0)

    def test_applied_matches_by_recognized_name(self):
        # 条11-3(owner 设计①): 工人原名非标准(Quy Van Nguyen), 识别工人名称归一到标准供应商
        # (Quy Nguyen); 流程识别供应商名称=Quy Nguyen → 已申请金额按识别名匹配统计到该工人。
        workers = [
            {
                "id": "w1",
                "worker_name": "Quy Van Nguyen",
                "recognized_name": "Quy Nguyen",
                "labor_trade": "电工",
                "scope_cost_code": "06-11-0010",
            }
        ]
        eng = SplitEngine(_proj(), _cc_index())
        rec = _rec(1, "Quy Van", "300", sw_cost_code="06-11-0010")
        eng.auto_split(rec)
        rec.derived["recognized_vendor_name"] = "Quy Nguyen"  # 流程识别供应商名称=标准名
        rows = build_rows(
            [rec],
            eng,
            _cc_index(),
            view_mode=ViewMode.WORKER_ROSTER,
            project_resolver=ProjectResolver(_proj()),
            worker_roster=workers,
        )
        wr = next(r for r in rows if r.raw_cells.get("worker_id") == "w1")
        self.assertEqual(wr.cells.get("wk_recognized_name"), "Quy Nguyen")
        self.assertEqual(float(wr.cells["wk_applied_amount"].replace(",", "")), 300.0)


class WorkerCodeOverridesFlowCodeTest(unittest.TestCase):
    """收款单位是工人的流程, 工人工种码只补空白识别码。
    多工种歧义→退回流程码; 非工人→不受影响。"""

    class _SR:
        def __init__(self, recognized, cost_code=""):
            self.recognized_cost_code = recognized
            self.cost_code = cost_code or recognized

    def _rec_payee(self, name):
        rec = _rec(1, name)
        rec.derived["recognized_vendor_name"] = name  # 流程识别供应商名称=标准名
        return rec

    def test_single_trade_worker_keeps_existing_recognized_code(self):
        from costflow.views import presenter

        presenter._set_worker_codes_map({"张三": ["06-11-0010"]})
        try:
            code = presenter._grouping_code_with_worker(
                self._rec_payee("张三"), self._SR("09-91-0010")
            )
            self.assertEqual(code, "09-91-0010")
        finally:
            presenter._set_worker_codes_map({})

    def test_single_trade_worker_fills_blank_recognized_code(self):
        from costflow.views import presenter

        presenter._set_worker_codes_map({"张三": ["06-11-0010"]})
        try:
            code = presenter._grouping_code_with_worker(self._rec_payee("张三"), self._SR(""))
            self.assertEqual(code, "06-11-0010")
        finally:
            presenter._set_worker_codes_map({})

    def test_multi_trade_worker_keeps_flow_code(self):
        from costflow.views import presenter

        presenter._set_worker_codes_map({"张三": ["06-11-0010", "09-91-0010"]})
        try:
            code = presenter._grouping_code_with_worker(
                self._rec_payee("张三"), self._SR("02-40-0000")
            )
            self.assertEqual(code, "02-40-0000")  # 多工种歧义→退回流程识别码
        finally:
            presenter._set_worker_codes_map({})

    def test_non_worker_flow_unaffected(self):
        from costflow.views import presenter

        presenter._set_worker_codes_map({"张三": ["06-11-0010"]})
        try:
            code = presenter._grouping_code_with_worker(
                self._rec_payee("王五"), self._SR("09-91-0010")
            )
            self.assertEqual(code, "09-91-0010")  # 非工人收款单位→用流程识别码
        finally:
            presenter._set_worker_codes_map({})


class WorkerRosterDAORecognizedNameTest(unittest.TestCase):
    """条11-3: 识别工人名称人工覆盖存 raw_json — 写入/保留/清除闭环。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.db.close()

    def test_recognized_name_persist_preserve_clear(self):
        dao = WorkerRosterDAO(self.db)
        wid = dao.upsert(
            "local",
            None,
            worker_name="Quy Van Nguyen",
            labor_trade="电工",
            scope_cost_code="26-00-0000",
            recognized_name="Quy Nguyen",
        )
        self.assertEqual(WorkerRosterDAO.recognized_name_of(dao.get("local", wid)), "Quy Nguyen")
        # 改工种时不传 recognized_name(None) → 覆盖应保留(不被改名/工种清掉)。
        dao.upsert(
            "local",
            wid,
            worker_name="Quy Van Nguyen",
            labor_trade="框架工人",
            scope_cost_code="06-11-0010",
        )
        row = dao.get("local", wid)
        self.assertEqual(WorkerRosterDAO.recognized_name_of(row), "Quy Nguyen")
        self.assertEqual(row["labor_trade"], "框架工人")
        # 传空字符串 → 清覆盖(回到自动归一)。
        dao.upsert(
            "local",
            wid,
            worker_name="Quy Van Nguyen",
            labor_trade="框架工人",
            scope_cost_code="06-11-0010",
            recognized_name="",
        )
        self.assertEqual(WorkerRosterDAO.recognized_name_of(dao.get("local", wid)), "")

    def test_recognized_name_of_handles_missing_rawjson(self):
        self.assertEqual(WorkerRosterDAO.recognized_name_of({"worker_name": "X"}), "")
        self.assertEqual(WorkerRosterDAO.recognized_name_of({"raw_json": ""}), "")
        self.assertEqual(WorkerRosterDAO.recognized_name_of({"raw_json": "not-json"}), "")


class WorkerStableIdTest(unittest.TestCase):
    """同步硬化·稳定标识 (2026-06-18): 工人 id 改为按「姓名+工种」算确定性标识(各机收敛)。"""

    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.dao = WorkerRosterDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def test_same_worker_created_twice_is_idempotent(self):
        # 同工人(姓名+工种)创建两次, 大小写不敏感 → 确定性 id 相同 → 一行(多台机各自导入不翻倍)。
        a = self.dao.upsert("local", None, worker_name="John Doe", labor_trade="Framing")
        b = self.dao.upsert("local", None, worker_name="john doe", labor_trade="framing")
        self.assertEqual(a, b)
        self.assertEqual(self.dao.count("local"), 1)


class RecognizeAllWorkersOnRecalcTest(unittest.TestCase):
    """#3(owner 2026-06-18): 重算补上工人名单 Cost Code 重识别——只补空白码, 不覆盖已有/手改。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.db.close()

    def test_fills_blank_codes_only(self):
        from costflow.app.controllers.editing import EditingMixin

        dao = WorkerRosterDAO(self.db)
        # A: 可识别工种(框架)、码空 → 应被补 06-11-0010
        a = dao.upsert(
            "local", None, worker_name="张三", labor_trade="框架工人", scope_cost_code=""
        )
        # B: 同样工种但已有码(手改/导入自带)→ 一律不动
        b = dao.upsert(
            "local", None, worker_name="李四", labor_trade="框架工人", scope_cost_code="09-91-0010"
        )
        # C: 识别不出的工种、码空 → 保持空(不乱填)
        c = dao.upsert(
            "local", None, worker_name="王五", labor_trade="火星工种", scope_cost_code=""
        )

        stub = type("S", (), {})()
        stub._costflow_db = self.db
        stub._costflow_cost_codes = _cc_index()
        changed = EditingMixin._v2_recognize_all_workers(stub)

        self.assertEqual(changed, 1)  # 只补了 A
        self.assertEqual(dao.get("local", a)["scope_cost_code"], "06-11-0010")
        self.assertEqual(dao.get("local", b)["scope_cost_code"], "09-91-0010")  # 手填的保留
        self.assertEqual(dao.get("local", c)["scope_cost_code"], "")  # 识别不出, 保持空


def _wk_applied_by_id(window):
    model = window._v2_dyn_grid.grid_model()
    return {
        r.raw_cells.get("worker_id"): r.cells.get("wk_applied_amount", "")
        for r in model.rows()
        if r.raw_cells.get("worker_id")
    }


def test_worker_applied_amount_not_blank_without_project_filter(loaded_window):
    """★工人名单金额列空白根治(owner 2026-06-22): 未选项目(filtered_ids=空集)时, 工人名单的
    「已申请支付金额」必须显示跨项目全量合计, 而非空白; 且改 cost code 触发重算后金额不消失。"""
    from costflow.db import WorkerRosterDAO
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    # 样表中 REQ-001 收款单位 = "Vendor A", 金额 1000。建一名同名工人。
    dao = WorkerRosterDAO(window._costflow_db)
    wid = dao.upsert(
        "local", None, worker_name="Vendor A", labor_trade="框架工人", scope_cost_code="04-02-0010"
    )
    window._v2_view_mode = ViewMode.WORKER_ROSTER
    window._v2_dyn_grid.set_view_mode(ViewMode.WORKER_ROSTER)

    # 复现报障态: 没选任何项目 → 筛选闸把 filtered_ids 置空集。
    window._v2_filtered_ids = set()
    window._v2_refresh_grid()
    applied = _wk_applied_by_id(window)
    assert applied.get(wid) not in (None, ""), "未选项目时工人金额列空白(报障回归)"
    assert float(applied[wid].replace(",", "")) == 1000.0

    # 改 cost code → 重算刷新, 金额绝不能消失。
    window._v2_save_worker_roster_field(f"worker-{wid}", "wk_cost_code", "04-02-0010", "06-11-0010")
    applied2 = _wk_applied_by_id(window)
    assert float(applied2[wid].replace(",", "")) == 1000.0, "改 cost code 后金额列变空(报障回归)"


def test_worker_applied_amount_scoped_when_project_selected(loaded_window):
    """选了项目(filtered_ids 非空)时, 工人名单金额仍按所选 records 缩——范围语义保留。"""
    from costflow.db import WorkerRosterDAO
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    dao = WorkerRosterDAO(window._costflow_db)
    wid = dao.upsert(
        "local", None, worker_name="Vendor A", labor_trade="框架工人", scope_cost_code="04-02-0010"
    )
    window._v2_view_mode = ViewMode.WORKER_ROSTER
    window._v2_dyn_grid.set_view_mode(ViewMode.WORKER_ROSTER)
    # 选一个**不含** Vendor A 流程的 record 集 → 该工人在范围内无付款 → 金额空(符合范围语义, 非 bug)。
    none_rec = next(
        r.record_id for r in window._costflow_records if (r.get("payee") or "") != "Vendor A"
    )
    window._v2_filtered_ids = {none_rec}
    window._v2_refresh_grid()
    applied = _wk_applied_by_id(window)
    assert applied.get(wid, "") == ""


if __name__ == "__main__":
    unittest.main()
