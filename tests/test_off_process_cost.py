"""无流程成本(off-process cost) 合成核心: 每行 → 虚拟 Record + 叶子 SplitRow。

owner 2026-06-16: 录入没走 Lark/Ramp 流程、但确实发生的费用, 计入动态成本。
"""

import unittest

from costflow.cost_rollup import leaf_items
from costflow.dynamic_cost import record_in_dynamic
from costflow.services.off_process_cost import (
    OFF_PROCESS_KEY_PREFIX,
    build_off_process_synthetics,
    is_off_process_key,
    record_key_for,
    to_amount,
)


def _row(**kw):
    base = {
        "id": "opc1",
        "project_id": "P1",
        "project_name": "560 Madrone",
        "cost_code": "06-11-0010",
        "amount": "1234.50",
        "cost_item": "补料",
        "cost_desc": "木方",
        "vendor_id": "VEN-1",
        "payee": "张三",
        "pay_date": "20241015",
        "include_in_dynamic": "是",
    }
    base.update(kw)
    return base


class ToAmountTest(unittest.TestCase):
    def test_strips_dollar_and_commas(self):
        self.assertEqual(to_amount("$1,234.50"), 1234.50)
        self.assertEqual(to_amount("1234"), 1234.0)
        self.assertEqual(to_amount(""), 0.0)
        self.assertEqual(to_amount("abc"), 0.0)  # 非数字按 0


class KeyTest(unittest.TestCase):
    def test_key_prefix_unique(self):
        rk = record_key_for("opc1")
        self.assertTrue(rk.startswith(OFF_PROCESS_KEY_PREFIX))
        self.assertTrue(is_off_process_key(rk))
        self.assertFalse(is_off_process_key("request_no:12345"))


class OffProcessDedupH4Test(unittest.TestCase):
    """审计 H4 修: 同项目+码+额+付款日+空收款方但费用项不同的两笔, DAO 落库后都留存(不被同 id 覆盖少计)。"""

    def test_two_same_amount_costs_both_survive(self):
        import os
        import tempfile

        from costflow.db import OffProcessCostDAO, open_db

        db = open_db(os.path.join(tempfile.mkdtemp(), "t.db"))
        dao = OffProcessCostDAO(db)
        common = dict(
            project_id="P1",
            cost_code="03-32",
            amount="1500",
            pay_date="20260101",
            payee="",
            include_in_dynamic="是",
        )
        id1 = dao.upsert("local", cost_item="City permit", cost_desc="许可费", **common)
        id2 = dao.upsert("local", cost_item="3rd party", cost_desc="检验费", **common)
        self.assertNotEqual(id1, id2, "两笔不同费用应得不同 id(不再互撞)")
        n = db.fetchone(
            "SELECT COUNT(*) AS n FROM cloud_off_process_cost WHERE COALESCE(is_deleted,0)=0"
        )["n"]
        self.assertEqual(n, 2, "两笔同额不同费用应都留存, 否则动态成本少计一笔")
        # 同一笔重导(全字段同)→ 同 id, 仍 2 行(幂等不增)
        dao.upsert("local", cost_item="City permit", cost_desc="许可费", **common)
        n2 = db.fetchone(
            "SELECT COUNT(*) AS n FROM cloud_off_process_cost WHERE COALESCE(is_deleted,0)=0"
        )["n"]
        self.assertEqual(n2, 2, "重导同内容应幂等去重, 不新增")
        db.close()


class SynthShapeTest(unittest.TestCase):
    def test_field_mapping(self):
        recs, splits = build_off_process_synthetics([_row()])
        self.assertEqual(len(recs), 1)
        self.assertEqual(len(splits), 1)
        rec, sr = recs[0], splits[0]
        # owner 的字段映射。
        self.assertEqual(sr.recognized_project_id, "P1")
        self.assertEqual(sr.recognized_project_name, "560 Madrone")
        self.assertEqual(sr.recognized_cost_code, "06-11-0010")
        self.assertEqual(sr.split_amount, 1234.50)  # 费用金额 → 流程拆分金额
        self.assertEqual(sr.split_basis, "无流程成本")
        # 费用事项 + 费用描述 → 流程详情。
        self.assertEqual(rec.get("desc_details"), "补料 木方")
        # 收款单位 → 识别供应商名称(record 级)。
        self.assertEqual(rec.derived["recognized_vendor_id"], "VEN-1")
        self.assertEqual(rec.derived["recognized_vendor_name"], "张三")
        # 支付时间 → 流程编号(付款视角按它分月)。
        self.assertEqual(rec.get("request_no"), "20241015")
        # 标记 off-process(流程视角/合同匹配/缓存据此排除)。
        self.assertTrue(sr.is_off_process)
        self.assertTrue(rec.derived.get("is_off_process"))
        self.assertEqual(rec.derived.get("off_process_id"), "opc1")

    def test_synth_split_is_leaf(self):
        _recs, splits = build_off_process_synthetics([_row()])
        rec_split = [(None, splits[0])]
        # cost_rollup 把它当叶子(level 0, 无父) → 计入求和。
        self.assertEqual(len(leaf_items(rec_split)), 1)

    def test_recognized_directly_assigned_user_state(self):
        # 下拉单选 → 直接赋值, 状态 user, 不走模糊识别。
        _recs, splits = build_off_process_synthetics([_row()])
        self.assertEqual(splits[0].recognized_project_state, "user")
        self.assertEqual(splits[0].recognized_cost_code_state, "user")

    def test_default_counts_in_dynamic(self):
        recs, _ = build_off_process_synthetics([_row(include_in_dynamic="是")])
        self.assertTrue(record_in_dynamic(recs[0]))  # 默认「是」→ 计入

    def test_blank_in_dynamic_defaults_yes(self):
        recs, _ = build_off_process_synthetics([_row(include_in_dynamic="")])
        self.assertTrue(record_in_dynamic(recs[0]))  # 空 → 默认「是」

    def test_no_counts_out_of_dynamic(self):
        recs, _ = build_off_process_synthetics([_row(include_in_dynamic="否")])
        self.assertFalse(record_in_dynamic(recs[0]))  # 用户改「否」→ 不计入

    def test_blank_id_skipped(self):
        recs, splits = build_off_process_synthetics([_row(id=""), _row(id="opc2")])
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].derived["off_process_id"], "opc2")

    def test_distinct_record_ids(self):
        recs, _ = build_off_process_synthetics([_row(id="a"), _row(id="b")])
        self.assertNotEqual(recs[0].record_id, recs[1].record_id)


class SubjectAggregationTest(unittest.TestCase):
    """路径 A: 合成叶子汇入科目口径(科目/费用类别/供应商/工人 都用这套叶子求和)。"""

    def _idx(self):
        from costflow.cost_code import CostCodeEntry, CostCodeIndex

        return CostCodeIndex([CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工")])

    def test_off_process_counts_in_subject_amounts(self):
        from costflow.views.presenter import subject_amounts_by_code

        recs, splits = build_off_process_synthetics(
            [_row(cost_code="06-11-0010", amount="1,234.50")]
        )
        flat = [(recs[0], splits[0])]
        amounts = subject_amounts_by_code(flat, self._idx(), {}, {}, {}, {})
        self.assertIn("06-11-0010", amounts)
        # 费用金额 → 已发生(动态成本)。无合同无预算时, 已发生=叶子拆分额、动态=已发生。
        self.assertEqual(amounts["06-11-0010"]["incurred"], 1234.50)
        self.assertEqual(amounts["06-11-0010"]["dynamic"], 1234.50)


class PersistenceSkipTest(unittest.TestCase):
    """R2: 合成行绝不写进 split_rows 缓存表(每次从 DAO 重建)。"""

    def test_store_all_skips_off_process(self):
        import os
        import tempfile

        from costflow.cost_code import CostCodeIndex
        from costflow.db import Database, SettingsDAO, SplitRowDAO
        from costflow.project_map import ProjectIndex
        from costflow.services import business_api_read_models as read_models
        from costflow.services.split_cache import SplitCacheService
        from costflow.split_engine import SplitEngine, SplitRow

        tmp = tempfile.mkdtemp()
        db = Database(os.path.join(tmp, "c.db"))
        SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        self.addCleanup(db.close)
        eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        real = SplitRow("9-L0", 9, None, 0, 0, cost_code="06-11-0010", split_amount=50.0)
        _recs, syn = build_off_process_synthetics([_row()])
        eng.rows_by_record = {9: [real], syn[0].record_id: [syn[0]]}
        eng.all_rows = {"9-L0": real, syn[0].row_id: syn[0]}
        path = os.path.join(tmp, "wb.xlsx")
        with open(path, "wb") as fh:
            fh.write(b"x")
        SplitCacheService(db).store_all(path, "fp", eng)
        persisted = {r["row_id"] for r in SplitRowDAO(db).all_rows()}
        self.assertIn("9-L0", persisted)  # 真实拆分行照常落库
        self.assertNotIn(syn[0].row_id, persisted)  # 无流程合成行不落库


class ViewRowsTest(unittest.TestCase):
    """无流程成本视角行(可编辑 + 末尾空白新增行)。"""

    def setUp(self):
        from costflow.services.i18n import current_language, set_language

        previous = current_language()
        self.addCleanup(set_language, previous)
        set_language("zh")

    def _db_with_one(self):
        import os
        import tempfile

        from costflow.db import Database, OffProcessCostDAO

        db = Database(os.path.join(tempfile.mkdtemp(), "v.db"))
        self.addCleanup(db.close)
        OffProcessCostDAO(db).upsert(
            "local",
            "",
            project_name="560 Madrone",
            cost_code="06-11-0010",
            amount="1234.50",
            cost_item="补料",
            payee="张三",
            pay_date="20241015",
            include_in_dynamic="是",
        )
        return db

    def test_rows_have_cells_and_blank_add(self):
        from costflow.views.presenter import build_off_process_rows

        rows = build_off_process_rows(self._db_with_one())
        data = [r for r in rows if not r.raw_cells.get("is_blank_add")]
        blank = [r for r in rows if r.raw_cells.get("is_blank_add")]
        self.assertEqual(len(data), 1)
        self.assertEqual(len(blank), 1)  # 末尾空白「新增」行
        r = data[0]
        self.assertEqual(r.cells["op_project"], "560 Madrone")
        self.assertEqual(r.cells["op_cost_code"], "06-11-0010")
        self.assertEqual(r.cells["op_payee"], "张三")
        self.assertEqual(r.cells["op_pay_date"], "20241015")
        self.assertEqual(r.cells["op_include_dynamic"], "是")
        self.assertIn("op_amount", r.editable_override)  # 各列可编辑
        self.assertTrue(r.row_id.startswith("offproc-"))
        # 空白行默认计入动态=是。
        self.assertEqual(blank[0].cells["op_include_dynamic"], "是")

    def test_build_rows_from_source_keeps_blank_add(self):
        from costflow.views.presenter import build_off_process_rows_from_source

        rows = build_off_process_rows_from_source(
            [
                {
                    "id": "opc-api-1",
                    "project_name": "560 Madrone",
                    "cost_code": "06-11-0010",
                    "amount": "1234.50",
                    "cost_item": "补料",
                    "cost_desc": "",
                    "payee": "张三",
                    "pay_date": "20241015",
                    "include_in_dynamic": "是",
                }
            ]
        )

        data = [r for r in rows if not r.raw_cells.get("is_blank_add")]
        blank = [r for r in rows if r.raw_cells.get("is_blank_add")]
        self.assertEqual(len(data), 1)
        self.assertEqual(len(blank), 1)
        self.assertEqual(data[0].raw_cells["off_process_id"], "opc-api-1")
        self.assertEqual(blank[0].cells["op_include_dynamic"], "是")


class PaymentPathBTest(unittest.TestCase):
    """路径 B: 付款视角(直读 DB)经 off_process_rows 把无流程成本按支付时间分月计入。"""

    def _db(self):
        import os
        import tempfile

        from costflow.db import Database

        db = Database(os.path.join(tempfile.mkdtemp(), "p.db"))
        self.addCleanup(db.close)
        return db

    def test_off_process_rows_bucket_by_month(self):
        from costflow.services.payment_timeline import aggregate_monthly_payments

        tl = aggregate_monthly_payments(
            self._db(),
            off_process_rows=[
                {"pid": "P1", "code": "06-11-0010", "amount": "1,234.50", "pay_date": "20241015"},
                {"pid": "P1", "code": "06-11-0010", "amount": "100", "pay_date": "20241120"},
            ],
        )
        self.assertIn("P1", tl)
        bycode = tl["P1"].by_code["06-11-0010"]
        self.assertEqual(tl["P1"].code_total["06-11-0010"], 1334.50)
        self.assertEqual(bycode.get("24M10"), 1234.50)  # 支付时间 → 对应月桶
        self.assertEqual(bycode.get("24M11"), 100.0)

    def test_off_process_invalid_date_skipped(self):
        from costflow.services.payment_timeline import aggregate_monthly_payments

        tl = aggregate_monthly_payments(
            self._db(),
            off_process_rows=[{"pid": "P1", "code": "x", "amount": "5", "pay_date": "bad"}],
        )
        self.assertEqual(tl, {})  # 无有效 8 位日期 → 不入


if __name__ == "__main__":
    unittest.main()
