"""大改造III C1: 付款视角按月聚合数据层。

只统计计入动态成本的取数叶子(无子行), 按流程支付日期(request_no 前 8 位)归月, 按
(项目, Cost Code, 月份) 求和; 时间轴覆盖项目首末月(中间补 0); 非计入动态(撤回等)排除。
"""

import os
import tempfile
import unittest

from costflow.db import Database, FlowTransactionDAO
from costflow.schema import record_id_for_key
from costflow.services.payment_timeline import (
    aggregate_monthly_payments,
    month_key,
    month_range,
    parse_payment_date,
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
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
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
                    "record_key": "F3",
                    "source_key": "speed_lark",
                    "source_row": 3,
                    "request_no": "20240610-R3",
                    "flow_type": "Speed Lark",
                    "status": "Recalled",
                    "imported_at": 3,
                    "updated_at": 3,
                },
            ],
        )
        rows = [
            ("F1-L1", "F1", None, 0, "06-11-0010", "P1", 100),
            ("F2-L1", "F2", None, 1, "", "P1", 0),  # 流程汇总行(有子行)→ 非叶子, 不取数
            ("F2-L2-0", "F2", "F2-L1", 3, "06-11-0010", "P1", 200),
            ("F2-L2-1", "F2", "F2-L1", 3, "33-70-0000", "P1", 50),
            ("F3-L1", "F3", None, 0, "06-11-0010", "P1", 999),  # Recalled → 排除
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
        out = aggregate_monthly_payments(self.db)
        self.assertIn("P1", out)
        tl = out["P1"]
        # F3(6月)是 Recalled → 不计, 时间轴止于 5 月
        self.assertEqual(tl.months, ["24M4", "24M5"])
        self.assertEqual(tl.by_code["06-11-0010"], {"24M4": 100.0, "24M5": 200.0})
        self.assertEqual(tl.code_total["06-11-0010"], 300.0)
        self.assertEqual(tl.by_code["33-70-0000"], {"24M4": 0.0, "24M5": 50.0})
        self.assertEqual(tl.code_total["33-70-0000"], 50.0)

    def test_project_filter(self):
        self._seed()
        self.assertEqual(aggregate_monthly_payments(self.db, project_ids={"PX"}), {})


if __name__ == "__main__":
    unittest.main()
