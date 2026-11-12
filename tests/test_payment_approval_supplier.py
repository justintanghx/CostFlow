from copy import deepcopy

import pytest

from costflow.integrations.payment_original_source import verified_payment_contract_supplier

PAYMENT = "10000000-0000-4000-8000-000000000001"
VENDOR = "20000000-0000-4000-8000-000000000002"


def evidence():
    return {
        "kind": "supplier_evidence",
        "request_no": "REQUEST-1",
        "payment_instance_code": PAYMENT,
        "serial_verified": True,
        "direct_controls": [],
        "connect_controls": [
            {
                "control_id": "widget17678306027200001",
                "type": "connect",
                "name": "Approved Vendor Info",
                "instance_codes": [VENDOR],
            }
        ],
        "associated": [
            {
                "instance_code": VENDOR,
                "instance_verified": True,
                "approval_code": "C9A9DD5D-4258-4553-AEDA-4EBBAB004D88",
                "approval_name": "Vendor Onboarding",
                "vendor_controls": [
                    {
                        "control_id": "widget17554183069430001",
                        "type": "input",
                        "name": "Vendor Name",
                        "value": "Example Supplier",
                    }
                ],
            }
        ],
        "vendor_name": "Example Supplier",
        "status": "verified",
        "provider": "lark_approval",
    }


def index():
    return {"kind": "index", "request_no": "REQUEST-1", "instance_codes": [PAYMENT]}


def direct(value="Example Supplier"):
    return {
        "control_id": "widget17700109661140001",
        "type": "input",
        "name": "Vendor Name",
        "value": value,
    }


def test_verified_linked_vendor_preserves_source_evidence():
    row = evidence()
    original = deepcopy(row)
    assert verified_payment_contract_supplier(row, index(), "REQUEST-1") == "Example Supplier"
    assert row == original


def test_verified_direct_vendor_without_onboarding():
    row = evidence()
    row.update(direct_controls=[direct()], connect_controls=[], associated=[])
    assert verified_payment_contract_supplier(row, index(), "REQUEST-1") == "Example Supplier"


def test_payment_direct_name_precedes_linked_name_without_merging_entities():
    row = evidence()
    row["direct_controls"] = [direct("Different Supplier")]
    row["status"] = "conflict"
    original = deepcopy(row)
    assert verified_payment_contract_supplier(row, index(), "REQUEST-1") == "Different Supplier"
    assert row == original
    row["direct_controls"] = [direct(" example  supplier ")]
    assert verified_payment_contract_supplier(row, index(), "REQUEST-1") == "example  supplier"


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_no", "WRONG"),
        ("serial_verified", False),
        ("serial_verified", 1),
        ("status", "identity_error"),
        ("status", "unverified"),
        ("provider", "export"),
        ("serial_number", "WRONG"),
        ("payment_instance_code", VENDOR),
    ],
)
def test_unverified_or_mismatched_identity_rejected(field, value):
    row = evidence()
    row[field] = value
    with pytest.raises(ValueError):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")


@pytest.mark.parametrize("codes", [[], [PAYMENT, VENDOR], ["202601010001"]])
def test_index_must_prove_one_real_instance(codes):
    idx = index()
    idx["instance_codes"] = codes
    with pytest.raises(ValueError):
        verified_payment_contract_supplier(evidence(), idx, "REQUEST-1")


def test_linked_instance_requires_matching_verified_uuid():
    row = evidence()
    row["associated"][0]["instance_code"] = PAYMENT
    with pytest.raises(ValueError, match="association_mismatch"):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")
    row = evidence()
    row["associated"] = []
    with pytest.raises(ValueError, match="association_incomplete"):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")


def test_unknown_schema_or_generic_title_is_not_vendor_name():
    row = evidence()
    row["associated"][0]["vendor_controls"][0]["name"] = "Approved Vendor Info"
    with pytest.raises(ValueError, match="schema_changed"):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")
    row = evidence()
    row["connect_controls"][0]["instance_codes"] = ["1743637797686751833"]
    with pytest.raises(ValueError, match="invalid_instance"):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")


def test_multiple_associations_never_select_first():
    row = evidence()
    row["connect_controls"][0]["instance_codes"].append(PAYMENT)
    with pytest.raises(ValueError, match="association_ambiguous"):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")


def test_empty_vendor_is_not_a_successful_lookup():
    row = evidence()
    row["associated"][0]["vendor_controls"][0]["value"] = ""
    with pytest.raises(ValueError, match="name_missing"):
        verified_payment_contract_supplier(row, index(), "REQUEST-1")
