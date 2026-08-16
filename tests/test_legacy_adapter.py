import unittest
from datetime import date

from costflow.app.legacy_adapter import record_to_legacy_dict
from costflow.schema import Record


class LegacyAdapterTest(unittest.TestCase):
    def test_lark_record_maps_download_and_search_fields(self):
        rec = Record(
            record_id=7,
            excel_row=9,
            raw={},
            effective={
                "flow_type": "Payment - Project Expense",
                "status": "Approved",
                "request_no": "REQ-20260527-001",
                "desc_project": "Project Alpha",
                "has_attachment": "Yes",
                "url": "https://example.com/file",
                "attachment_count": "3 files",
                "desc_reason": "Foundation",
                "desc_details": "Concrete",
                "desc_cost_code": "04-02-0010",
                "sw_cost_code": "04-02-0020",
                "payer": "AlphaX",
                "payee": "Vendor A",
                "amount": "$1,234.50",
                "sw_project_addr": "1152 Pierce St",
            },
            record_key="request_no:req-20260527-001",
            payment_date=date(2026, 5, 27),
        )

        legacy = record_to_legacy_dict(rec)

        self.assertEqual(legacy["source_type"], "Lark")
        self.assertEqual(legacy["display_type"], "Payment - Project Expense")
        self.assertEqual(legacy["lark_status"], "Approved")
        self.assertEqual(legacy["attachment_count"], 3)
        self.assertEqual(legacy["amount_value"], 1234.50)
        self.assertEqual(legacy["cost_code"], "04-02-0020")
        self.assertEqual(legacy["door_tokens"], {"1152", "pierce", "st"})
        self.assertIn("req20260527001", legacy["search_cache"])
        self.assertEqual(legacy["payment_date"], date(2026, 5, 27))
        self.assertTrue(legacy["_download_status_state"]["scan_pending"])
        self.assertEqual(
            legacy["_download_status_state"]["status_event"]["message_key"],
            "download.task.waiting",
        )

    def test_ramp_record_clears_lark_status_and_prefers_cached_doors(self):
        rec = Record(
            record_id=8,
            excel_row=10,
            raw={},
            effective={
                "flow_type": "Ramp",
                "status": "",
                "request_no": "RAMP-20260527",
                "d_door_numbers": "77 | 88",
                "sw_project_addr": "Should Not Be Used",
                "amount": "42",
            },
        )

        legacy = record_to_legacy_dict(rec)

        self.assertEqual(legacy["source_type"], "Ramp")
        self.assertEqual(legacy["lark_status"], "")
        self.assertEqual(legacy["status_text"], "Ramp")
        self.assertEqual(legacy["door_numbers"], "77 | 88")
        self.assertEqual(legacy["door_tokens"], {"77", "88"})


if __name__ == "__main__":
    unittest.main()
