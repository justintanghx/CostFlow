"""大改造III C1: 付款视角按月聚合数据层。

只统计计入动态成本的取数叶子(无子行), 按流程支付日期(request_no 前 8 位)归月, 按
(项目, Cost Code, 月份) 求和; 时间轴覆盖项目首末月(中间补 0); 非计入动态(撤回等)排除。
"""

import os
import tempfile
import unittest

from costflow.db import Database
from costflow.schema import record_id_for_key
from costflow.services.payment_timeline import (
    aggregate_monthly_payments,
    month_key,
    month_range,
    parse_payment_date,
    period_first_date,
    period_key,
    period_range,
)


class PaymentTimelinePureTest(unittest.TestCase):
    def test_parse_and_month_helpers(self):
        d = parse_payment_date("20240415-R1")
        self.assertEqual((d.year, d.month, d.day), (2024, 4, 15))
        self.assertEqual(month_key(d), "24M4")
        self.assertIsNone(parse_payment_date("bad"))
        self.assertEqual(
            month_range(parse_payment_date("20241115"), parse_payment_date("20250201")),
            ["24M11", "24M12", "25M1", "25M2"],
        )

    def test_period_key_granularities(self):
        d = parse_payment_date("20240415")  # 2024-04-15 (周一? 不必, 用 ISO)
        self.assertEqual(period_key(d, "month"), "24M4")
        self.assertEqual(period_key(d, "quarter"), "24Q2")
        self.assertEqual(period_key(d, "half_month"), "24M4H1")
        self.assertEqual(period_key(parse_payment_date("20240416"), "half_month"), "24M4H2")
        self.assertEqual(period_key(parse_payment_date("20240101"), "quarter"), "24Q1")
        self.assertEqual(period_key(parse_payment_date("20241231"), "quarter"), "24Q4")
        # 周 = ISO 周; 2024-04-15 是 ISO 2024-W16
        self.assertEqual(period_key(d, "week"), "24W16")

    def test_period_first_date_roundtrip(self):
        for g in ("month", "quarter", "half_month", "week"):
            label = period_key(parse_payment_date("20240415"), g)
            fd = period_first_date(label, g)
            # 起始日落回同一周期
            self.assertEqual(period_key(fd, g), label)

    def test_period_range_fills_gaps(self):
        first = parse_payment_date("20240210")  # Q1
        last = parse_payment_date("20240810")  # Q3
        self.assertEqual(period_range(first, last, "quarter"), ["24Q1", "24Q2", "24Q3"])
        self.assertEqual(
            period_range(
                parse_payment_date("20240410"), parse_payment_date("20240520"), "half_month"
            ),
            ["24M4H1", "24M4H2", "24M5H1", "24M5H2"],
        )


class PaymentTimelineAggTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = h.name
        h.close()
        self.db = Database(self.db_path)
        self.addCleanup(self._cleanup)
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id,project_id,project_name,created_at,updated_at) "
            "VALUES('local','P1','Project One','1','1')"
        )

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for s in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + s)
                except FileNotFoundError:
                    pass

    def _seed(self):
        self.flow_rows = [
            {
                "record_key": "F1",
                "source_key": "speed_lark",
                "source_row": 1,
                "request_no": "20240415-R1",
                "flow_type": "Speed Lark",
                "status": "Approved",
                "imported_at": 1,
                "updated_at": 1,
            },
            {
                "record_key": "F2",
                "source_key": "speed_lark",
                "source_row": 2,
                "request_no": "20240520-R2",
                "flow_type": "Speed Lark",
                "status": "Approved",
                "imported_at": 2,
                "updated_at": 2,
            },
            {
                # F3 默认不计入(Soft Cost 类型不在动态集), 但**非硬排除** → 可被手动"是"覆盖纳入。
                # (此前用 Recalled, D5 起被硬排除、覆盖"是"也不计入 → 改用默认不计入的 Soft Cost 演示覆盖。)
                "record_key": "F3",
                "source_key": "speed_lark",
                "source_row": 3,
                "request_no": "20240610-R3",
                "flow_type": "Payment - Project Expense (Soft Cost)",
                "status": "Approved",
                "imported_at": 3,
                "updated_at": 3,
            },
        ]
        rows = [
            ("F1-L1", "F1", None, 0, "06-11-0010", "P1", 100),
            ("F2-L1", "F2", None, 1, "", "P1", 0),  # 流程汇总行(有子行)→ 非叶子, 不取数
            ("F2-L2-0", "F2", "F2-L1", 3, "06-11-0010", "P1", 200),
            ("F2-L2-1", "F2", "F2-L1", 3, "33-70-0000", "P1", 50),
            ("F3-L1", "F3", None, 0, "06-11-0010", "P1", 999),  # Soft Cost → 默认排除
        ]
        for row_id, rk, parent, level, code, pid, amt in rows:
            self.db.execute(
                "INSERT INTO split_rows(row_id, record_id, record_key, parent_row_id, level, "
                "sort_order, recognized_cost_code, recognized_project_id, split_amount, updated_at) "
                "VALUES(?,?,?,?,?,0,?,?,?,1)",
                (row_id, record_id_for_key(rk), rk, parent, level, code, pid, amt),
            )

    def test_monthly_buckets(self):
        self._seed()
        out = aggregate_monthly_payments(self.db, flow_rows=self.flow_rows)
        self.assertIn("P1", out)
        tl = out["P1"]
        # F3(6月)Soft Cost 默认不计入 → 时间轴止于 5 月
        self.assertEqual(tl.months, ["24M4", "24M5"])
        self.assertEqual(tl.by_code["06-11-0010"], {"24M4": 100.0, "24M5": 200.0})
        self.assertEqual(tl.code_total["06-11-0010"], 300.0)
        self.assertEqual(tl.by_code["33-70-0000"], {"24M4": 0.0, "24M5": 50.0})
        self.assertEqual(tl.code_total["33-70-0000"], 50.0)

    def test_project_filter(self):
        self._seed()
        self.assertEqual(
            aggregate_monthly_payments(self.db, project_ids={"PX"}, flow_rows=self.flow_rows), {}
        )

    def test_verified_empty_project_and_record_scope_returns_no_payments(self):
        self._seed()
        self.assertEqual(
            aggregate_monthly_payments(
                self.db,
                project_ids=set(),
                record_keys=set(),
                flow_rows=self.flow_rows,
            ),
            {},
        )

    def test_project_number_change_does_not_change_payment_owner_key(self):
        self.db.execute(
            "UPDATE cloud_project_master SET project_number='S0999' "
            "WHERE org_id='local' AND project_id='P1'"
        )
        self._seed()
        out = aggregate_monthly_payments(self.db, flow_rows=self.flow_rows)
        self.assertIn("P1", out)
        self.assertNotIn("S0999", out)

    def test_project_ids_filters_cross_project_splits_within_same_record(self):
        # #9(owner 2026-06-18): 同一条流程(record_key)的拆分行可能识别到**不同项目**。仅按 record_keys
        # 缩范围时, 范围外项目仍会混进付款时间轴 → 付款视角"没真按项目过滤"。必须同时按 project_ids
        # (recognized_project_id)钉死。本测固化: 这正是 _v2_load_payment_view 现在补传 project_ids 的原因。
        flow_rows = [
            {
                "record_key": "FX",
                "source_key": "speed_lark",
                "source_row": 1,
                "request_no": "20240415-RX",
                "flow_type": "Speed Lark",
                "status": "Approved",
                "imported_at": 1,
                "updated_at": 1,
            }
        ]
        for row_id, pid, amt in [("FX-L2-0", "P1", 100), ("FX-L2-1", "P2", 200)]:
            self.db.execute(
                "INSERT INTO split_rows(row_id, record_id, record_key, parent_row_id, level, "
                "sort_order, recognized_cost_code, recognized_project_id, split_amount, updated_at) "
                "VALUES(?,?,?,?,?,0,?,?,?,1)",
                (row_id, record_id_for_key("FX"), "FX", None, 3, "06-11-0010", pid, amt),
            )
        rk = {"FX"}
        # 只按 record_keys → 范围外 P2 泄漏进来。
        self.assertEqual(
            set(aggregate_monthly_payments(self.db, record_keys=rk, flow_rows=flow_rows)),
            {"P1", "P2"},
        )
        # 加 project_ids={P1}(= B1 修复, 调用方补传)→ 只剩 P1。
        self.assertEqual(
            set(
                aggregate_monthly_payments(
                    self.db, record_keys=rk, project_ids={"P1"}, flow_rows=flow_rows
                )
            ),
            {"P1"},
        )

    def test_tombstoned_split_excluded(self):
        # 逐视图体检(Phase 5): 手动软删的拆分行(is_deleted=1)不该再被付款时间轴算进去。
        self._seed()
        self.db.execute(
            "INSERT INTO split_rows(row_id, record_id, record_key, parent_row_id, level, "
            "sort_order, recognized_cost_code, recognized_project_id, split_amount, updated_at, "
            "is_deleted) VALUES('F1-DEL', ?, 'F1', NULL, 0, 9, '06-11-0010', 'P1', 5000, 1, 1)",
            (record_id_for_key("F1"),),
        )
        tl = aggregate_monthly_payments(self.db, flow_rows=self.flow_rows)["P1"]
        # 仍是 300(100+200), 不含被软删的 5000。
        self.assertEqual(tl.code_total["06-11-0010"], 300.0)

    def test_manual_include_in_dynamic_override_respected_both_directions(self):
        # owner 2026-06-25 口径统一: 付款视角必须尊重用户手动「是/否」覆盖(此前只按流程类型+状态自动
        # 判定, 漏读手动覆盖 → 与科目/成本汇总口径分叉)。双向验证。
        from costflow.db import CellStateDAO
        from costflow.dynamic_cost import INCLUDE_IN_DYNAMIC_COL

        self._seed()
        dao = CellStateDAO(self.db)
        # F1(Approved, 默认计入)手动改「否」→ 其 100(4月)不再计入付款。
        dao.upsert(record_id_for_key("F1"), INCLUDE_IN_DYNAMIC_COL, "否", source="user")
        # F3(Soft Cost, 默认不计入·非硬排除)手动改「是」→ 其 999(6月)纳入付款。
        dao.upsert(record_id_for_key("F3"), INCLUDE_IN_DYNAMIC_COL, "是", source="user")

        tl = aggregate_monthly_payments(self.db, flow_rows=self.flow_rows)["P1"]
        # F1 被手动否排除 → 时间轴从 5 月(F2)起, F3 手动是纳入 → 延到 6 月。
        self.assertEqual(tl.months, ["24M5", "24M6"])
        self.assertEqual(tl.by_code["06-11-0010"], {"24M5": 200.0, "24M6": 999.0})
        self.assertEqual(tl.code_total["06-11-0010"], 1199.0)

    def test_quarter_granularity_buckets(self):
        self._seed()
        out = aggregate_monthly_payments(self.db, granularity="quarter", flow_rows=self.flow_rows)
        tl = out["P1"]
        # F1(4月)+F2(5月) 同属 24Q2 → 06-11-0010 = 100+200=300 在一个季度桶
        self.assertEqual(tl.months, ["24Q2"])
        self.assertEqual(tl.by_code["06-11-0010"], {"24Q2": 300.0})
        self.assertEqual(tl.by_code["33-70-0000"], {"24Q2": 50.0})


if __name__ == "__main__":
    unittest.main()
