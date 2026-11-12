import json
from pathlib import Path

import pytest

from costflow.integrations.payment_original_source import (
    PaymentOriginalAdapter,
    bind_existing_payment_source,
)

ROOT = Path(__file__).parent
SPEC_PATH = ROOT / "original-form-whitelist.json"
if not SPEC_PATH.exists():
    SPEC_PATH = ROOT.parent / "costflow/integrations/original_form_whitelist.json"
SPEC = json.loads(SPEC_PATH.read_text(encoding="utf-8"))["payment"]
SCHEMA_PATH = ROOT.parent / "api-evidence/original-form-schemas.json"
SCHEMA = (
    next(
        item["schema"]
        for item in json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["sources"]
        if item["source_id"] == "payment"
    )
    if SCHEMA_PATH.exists()
    else SPEC["fields"]
)


def record():
    def rich(text):
        return [{"type": "text", "text": text}]

    return {
        "record_id": "recNew",
        "fields": {
            "Request No.": rich("REQUEST-1"),
            "Payee Name": rich("Vendor"),
            "Level": "Project Expense (Hard Cost)",
            "Status": "Completed",
            "Confirm Total Amount": 27426.21,
            "Payment Details (Project Expense - Hard Cost)-Project": rich(
                "975 Berry Ave"
            ),
            "Payment Details (Project Expense - Hard Cost)-Cost Code": rich(
                "06-11-0030 | Framing|08-50-0030 | Window"
            ),
            "Payment Details (Project Expense - Hard Cost)-Amount": rich(
                "26970.69|455.52"
            ),
            "Payment Details (Project Expense - Hard Cost)-Reason for payment": rich(
                "Framing|Window"
            ),
            "Payment Details (Entity Expense)-Amount": rich("999"),
            "Payment Details (Entity Expense)-Reason for payment": rich("Inactive"),
        },
    }


def test_actual_schema_bound_active_bundle_and_identity():
    result = PaymentOriginalAdapter(SCHEMA, SPEC).decode(record())
    assert not result.reasons
    assert result.selected_group == "hard"
    assert result.normalized_fields["payee"] == "Vendor"
    assert result.normalized_fields["flow_split_amount"] == "26970.69|455.52"
    old = {
        "source_key": "payment_lark",
        "amount": "27426.21",
        "source_record_id": "old-approval",
        "record_key": "old-key",
        "request_no": "REQUEST-1",
    }
    source = bind_existing_payment_source(result, old)
    assert source["source_record_id"] == "old-approval"
    assert source["record_key"] == "old-key"
    assert source["original_api_record_id"] == "recNew"
    assert old.get("payee") is None


def test_zero_total_is_not_replaced_by_detail():
    raw = record()
    raw["fields"]["Confirm Total Amount"] = 0
    assert (
        PaymentOriginalAdapter(SCHEMA, SPEC).decode(raw).normalized_fields["amount"]
        == "0"
    )


def test_invalid_total_not_silently_replaced():
    raw = record()
    raw["fields"]["Confirm Total Amount"] = "bad"
    result = PaymentOriginalAdapter(SCHEMA, SPEC).decode(raw)
    assert "source_total:unreadable" in result.reasons
    assert result.normalized_fields["amount"] == ""


def test_no_inactive_bundle_backfill():
    raw = record()
    del raw["fields"]["Payment Details (Project Expense - Hard Cost)-Amount"]
    result = PaymentOriginalAdapter(SCHEMA, SPEC).decode(raw)
    assert result.normalized_fields["flow_split_amount"] == ""


def test_unapproved_field_rejected_before_decode():
    raw = record()
    raw["fields"]["Unapproved"] = "not permitted"
    with pytest.raises(ValueError, match="unapproved"):
        PaymentOriginalAdapter(SCHEMA, SPEC).decode(raw)


def test_unknown_level_is_pending():
    raw = record()
    raw["fields"]["Level"] = "Unexpected"
    assert PaymentOriginalAdapter(SCHEMA, SPEC).decode(raw).reasons


def test_actual_payment_capture_bundle_decoding():
    path = ROOT.parent / "api-evidence/payment-original-required-fields.json"
    if not path.exists():
        pytest.skip("Original API evidence not shipped in repository")
    records = json.loads(path.read_text(encoding="utf-8"))["records"]
    adapter = PaymentOriginalAdapter(SCHEMA, SPEC)
    results = [adapter.decode(row) for row in records]
    assert len(results) == 5513
    assert not any(row.reasons for row in results)
    assert sum(bool(row.normalized_fields["payee"]) for row in results) == 14
    assert len({row.request_no for row in results}) == 5513


def test_original_payment_flows_into_shared_detail_adapter():
    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.project_map import (
        Project,
        ProjectIndex,
        ProjectResolver,
        Vendor,
        VendorIndex,
        VendorResolver,
    )
    from costflow.services.source_flow_details import adapt_source_transaction

    decoded = PaymentOriginalAdapter(SCHEMA, SPEC).decode(record())
    old = {
        "source_key": "payment_lark",
        "amount": "27426.21",
        "source_record_id": "approval",
        "record_key": "stable",
        "request_no": "REQUEST-1",
    }
    source = bind_existing_payment_source(decoded, old)
    result = adapt_source_transaction(
        source,
        project_resolver=ProjectResolver(
            ProjectIndex([Project("P1", "975 Berry Ave")])
        ),
        vendor_resolver=VendorResolver(VendorIndex([Vendor("V1", "Vendor")])),
        code_index=CostCodeIndex(
            [
                CostCodeEntry("06-11-0030", "Framing"),
                CostCodeEntry("08-50-0030", "Window"),
            ]
        ),
    )
    assert result.ready, result.reasons
    assert [row.amount_minor for row in result.details] == [2697069, 45552]
    assert source["original_api_table_id"] == "tblDSJaV6j73rCPv"
    assert source["source_record_id"] == "approval"


def test_changed_api_total_is_publication_blocker():
    decoded = PaymentOriginalAdapter(SCHEMA, SPEC).decode(record())
    old = {
        "source_key": "payment_lark",
        "source_record_id": "old",
        "request_no": "REQUEST-1",
        "amount": "1",
    }
    with pytest.raises(ValueError, match="payment_source_total_changed"):
        bind_existing_payment_source(decoded, old)
    assert old["amount"] == "1"
    assert decoded.normalized_fields["amount"] == "27426.21"


def test_same_minor_total_keeps_original_amount_bytes():
    decoded = PaymentOriginalAdapter(SCHEMA, SPEC).decode(record())
    old = {
        "source_key": "payment_lark",
        "source_record_id": "old",
        "request_no": "REQUEST-1",
        "amount": "27426.2100",
    }
    assert bind_existing_payment_source(decoded, old)["amount"] == "27426.2100"
