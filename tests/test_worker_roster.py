"""动态成本大改造 II — M3: 工人名单视角 + 共用多Code归位规则 (R2)。"""

import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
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
    def _rows(self, records, workers):
        eng = SplitEngine(_proj(), _cc_index())
        for r in records:
            eng.auto_split(r)
        return build_rows(
            records,
            eng,
            _cc_index(),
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


if __name__ == "__main__":
    unittest.main()
