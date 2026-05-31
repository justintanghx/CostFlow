import unittest

from costflow.schema import COLUMNS, Record, build_record_key, validate_header


class SchemaTest(unittest.TestCase):
    def test_build_record_key_prefers_request_no(self):
        self.assertEqual(
            build_record_key({"request_no": " REQ-001 ", "url": "https://example.com/a"}),
            "request_no:req-001",
        )

    def test_build_record_key_uses_url_hash_when_request_no_is_empty(self):
        key = build_record_key({"request_no": "0", "url": "https://example.com/a"})

        self.assertTrue(key.startswith("url:"))
        self.assertEqual(len(key), len("url:") + 20)

    def test_build_record_key_fingerprint_is_stable_for_same_business_fields(self):
        raw = {
            "request_no": "",
            "url": "",
            "flow_type": "Speed Request1",
            "amount": "100",
            "payee": "Vendor",
            "payer": "AlphaX",
            "desc_reason": "Reason",
            "desc_details": "Details",
            "desc_project": "Project",
        }

        self.assertEqual(build_record_key(raw), build_record_key(dict(raw)))
        self.assertTrue(build_record_key(raw).startswith("fingerprint:"))

    def test_validate_header_accepts_canonical_headers(self):
        self.assertEqual(validate_header([header for _, header in COLUMNS]), [])

    def test_validate_header_reports_short_and_mismatched_headers(self):
        self.assertTrue(validate_header(["流程类型"]))

        headers = [header for _, header in COLUMNS]
        headers[1] = "Wrong Header"
        warnings = validate_header(headers)

        self.assertEqual(len(warnings), 1)
        self.assertIn("第 2 列表头不匹配", warnings[0])

    def test_record_flow_and_status_classification(self):
        speed = Record(1, 2, {}, {"flow_type": "Speed Request1", "status": "Approved"})
        ramp = Record(2, 3, {}, {"flow_type": "Ramp", "status": ""})
        payment = Record(
            3, 4, {}, {"flow_type": "Payment - Project Expense", "status": "Under Review"}
        )

        self.assertEqual(speed.display_flow_type, "Speed Lark")
        self.assertEqual(speed.flow_type_group, "Speed Lark")
        self.assertEqual(speed.status_text, "Approved")
        self.assertEqual(ramp.display_flow_type, "Ramp")
        self.assertEqual(ramp.status_text, "Ramp")
        self.assertEqual(payment.flow_type_group, "Payment Lark")


if __name__ == "__main__":
    unittest.main()
