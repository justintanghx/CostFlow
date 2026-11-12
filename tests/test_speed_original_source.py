import json
from pathlib import Path

import pytest

from costflow.integrations.speed_original_source import (
    SpeedOriginalAdapter,
    bind_existing_speed_source,
)

ROOT = Path(__file__).parent
SPEC_PATH = ROOT / "original-form-whitelist.json"
if not SPEC_PATH.exists():
    SPEC_PATH = ROOT.parent / "costflow/integrations/original_form_whitelist.json"
SPECS = json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def adapter(source_id):
    spec = SPECS[source_id]
    return SpeedOriginalAdapter(spec["fields"], spec, source_id)


def rich(value):
    return [{"type": "text", "text": value}]


def test_original_legacy_one_amount_is_not_split_by_work_notes():
    raw = {
        "record_id": "rec1",
        "fields": {
            "Request No.": rich("R1"),
            "Status": "Completed",
            "Amount": 100,
            "Project": rich("975 Berry Ave"),
            "Payee's full name": rich("Example Vendor"),
            "Details": rich("Details1|Details2"),
            "Details-Work Schedule": rich("First work|Second work"),
        },
    }
    decoded = adapter("speed_1").decode(raw)
    assert not decoded.reasons
    assert len(decoded.structured_details) == 1
    assert decoded.structured_details[0]["amount"] == "100"
    assert "First work|Second work" in decoded.structured_details[0]["work_description"]
    old = {
        "source_key": "speed_lark",
        "amount": "100",
        "source_record_id": "old-id",
        "request_no": "R1",
        "record_key": "old-key",
    }
    bound = bind_existing_speed_source(decoded, old)
    assert bound["source_record_id"] == "old-id"
    assert bound["record_key"] == "old-key"
    assert bound["original_api_record_id"] == "rec1"


def test_conflicting_legacy_totals_hold():
    raw = {
        "record_id": "rec1",
        "fields": {"Request No.": rich("R1"), "Amount": 0, "Amount(Please enter)": 100},
    }
    result = adapter("speed_1").decode(raw)
    assert "source_total_conflict" in result.reasons
    assert result.normalized_fields["amount"] == ""


def test_modern_source_root_amount_count_guard():
    raw = {
        "record_id": "rec1",
        "fields": {
            "Request No.": rich("R1"),
            "Confirm Total Amount": 100,
            "Payment Details": rich("Payment Details1|Payment Details2"),
            "Payment Details-Amount": rich("100"),
        },
    }
    assert (
        "source_detail_root_amount_conflict" in adapter("speed_3").decode(raw).reasons
    )


def test_actual_known_two_line_request():
    path = ROOT.parent / "api-evidence/speed-original-required-fields.json"
    if not path.exists():
        pytest.skip("Original API evidence not shipped in repository")
    capture = json.loads(path.read_text(encoding="utf-8"))
    third = next(
        source for source in capture["sources"] if source["source_id"] == "speed_3"
    )
    raw = next(
        row
        for row in third["records"]
        if row["fields"].get("Request No.") == rich("202609300017")
    )
    decoded = adapter("speed_3").decode(raw)
    assert not decoded.reasons
    assert decoded.normalized_fields["amount"] == "27426.21"
    assert decoded.normalized_fields["flow_split_amount"] == "26970.69|455.52"
    assert decoded.normalized_fields["sw_cost_code"].count("08-50-0030") == 1
    assert decoded.normalized_fields["payee"]


def test_speed_api_total_change_and_missing_old_total_block():
    raw = {"record_id": "rec1", "fields": {"Request No.": rich("R1"), "Amount": 100}}
    decoded = adapter("speed_1").decode(raw)
    for amount, message in (
        ("99", "speed_source_total_changed"),
        ("", "speed_source_total_invalid"),
    ):
        old = {
            "source_key": "speed_lark",
            "source_record_id": "old",
            "request_no": "R1",
            "amount": amount,
        }
        with pytest.raises(ValueError, match=message):
            bind_existing_speed_source(decoded, old)
        assert old["amount"] == amount


@pytest.mark.parametrize("currency", [["CNY"], ["USD", "CNY"], ["202501150001"]])
def test_explicit_unsupported_currency_blocks_binding(currency):
    raw = {
        "record_id": "rec1",
        "fields": {
            "Request No.": rich("R1"),
            "Amount": 100,
            "Currency": currency,
        },
    }
    decoded = adapter("speed_1").decode(raw)
    assert "source_currency_unsupported_or_ambiguous" in decoded.reasons
    assert decoded.original_fields["Currency"] == currency
    old = {"source_key": "speed_lark", "request_no": "R1", "amount": "100"}
    with pytest.raises(ValueError, match="^source_currency_unsupported_or_ambiguous$"):
        bind_existing_speed_source(decoded, old)
    assert old["amount"] == "100"


def test_explicit_usd_retains_original_amount():
    raw = {
        "record_id": "rec1",
        "fields": {
            "Request No.": rich("R1"),
            "Amount": 100,
            "Currency": ["USD"],
        },
    }
    decoded = adapter("speed_1").decode(raw)
    assert not decoded.reasons
    old = {"source_key": "speed_lark", "request_no": "R1", "amount": "100.00"}
    assert bind_existing_speed_source(decoded, old)["amount"] == "100.00"
