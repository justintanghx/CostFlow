import json

import pytest

from costflow.integrations.ramp_supplier_evidence import ramp_observed_supplier
from costflow.services.supplier_identity import supplier_resolver


def entry(merchant, accounting, **overrides):
    return {
        "source_key": "ramp",
        "raw_json": {
            "canonical_fields": {"merchant_name": merchant},
            "raw_values": {"Merchant Name": merchant, "Accounting Merchant": accounting,
                           "Intacct Vendor": accounting, "Intacct Vendor ID": "V123", **overrides},
        },
    }


@pytest.mark.parametrize(("merchant", "booked", "expected"), [
    ("Acme Appliance", "Acme Home Appliance", "Acme Home Appliance"),
    ("Oak Construction Rentals", "Oak Construction", "Oak Construction"),
    ("Riverside", "Riverside Enterprises", "Riverside Enterprises"),
    ("City of Concord Building Division", "City of San Jose", "City of Concord Building Division"),
    ("Payment Processor", "City of Santa Clara", "Payment Processor"),
    ("Mary Jane", "Mary Jane Enterprises", "Mary Jane"),
    ("Alex", "Alex Smith", "Alex"),
    ("City of Fremont", "County of Fremont", "City of Fremont"),
    ("Acme Supply LLC", "Acme Supply Inc.", "Acme Supply LLC"),
    ("West Dumpster 411", "West Dumpster", "West Dumpster 411"),
])
def test_accounting_observations_require_compatible_merchant(merchant, booked, expected):
    resolver = supplier_resolver([{"vendor_id": "A", "vendor_name": booked}], prefer_standard=True)
    assert ramp_observed_supplier(entry(merchant, booked), resolver, merchant) == expected


def test_incomplete_conflicting_or_unbound_source_preserves_original():
    merchant, booked = "Acme Appliance", "Acme Home Appliance"
    resolver = supplier_resolver([{"vendor_id": "A", "vendor_name": booked}], prefer_standard=True)
    for field in ("Merchant Name", "Intacct Vendor ID", "Accounting Merchant", "Intacct Vendor"):
        assert ramp_observed_supplier(entry(merchant, booked, **{field: ""}), resolver, merchant) == merchant
    source = entry(merchant, booked)
    source["raw_json"]["canonical_fields"]["merchant_name"] = "Alternate"
    assert ramp_observed_supplier(source, resolver, merchant) == merchant
    source = entry(merchant, booked)
    source["raw_json"] = json.dumps(source["raw_json"])
    assert ramp_observed_supplier(source, resolver, merchant) == booked
    source["source_key"] = "payment_lark"
    assert ramp_observed_supplier(source, resolver, merchant) == merchant


def test_existing_distinct_directory_recipient_is_protected():
    merchant, booked = "Acme Appliance", "Acme Home Appliance"
    resolver = supplier_resolver([{"vendor_id": "A", "vendor_name": merchant},
                                  {"vendor_id": "B", "vendor_name": booked}], prefer_standard=True)
    assert ramp_observed_supplier(entry(merchant, booked), resolver, merchant) == merchant


def test_other_ramp_requires_bound_vendor_and_compatible_merchant():
    merchant, booked = "Acme Appliance", "Acme Home Appliance"
    resolver = supplier_resolver([{"vendor_id": "A", "vendor_name": booked}], prefer_standard=True)
    source = entry(merchant, booked)
    payload = source["raw_json"]
    payload["form_key"] = "other_ramp"
    del payload["raw_values"]["Accounting Merchant"]
    assert ramp_observed_supplier(source, resolver, merchant) == booked
    payload["raw_values"]["Intacct Vendor ID"] = ""
    assert ramp_observed_supplier(source, resolver, merchant) == merchant
    payload["raw_values"]["Intacct Vendor ID"] = "V123"
    payload["raw_values"]["Accounting Merchant"] = "Other"
    assert ramp_observed_supplier(source, resolver, merchant) == merchant
