from copy import deepcopy

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.integrations.source_flow_evidence import source_form_flow_result
from costflow.project_map import (
    Project,
    ProjectIndex,
    ProjectResolver,
    Vendor,
    VendorIndex,
    VendorResolver,
)

PAYMENT = "10000000-0000-4000-8000-000000000001"
PROJECTS = ProjectResolver(ProjectIndex([Project("P1", "975 Berry Ave")]))
VENDORS = VendorResolver(VendorIndex([Vendor("V1", "Contract Supplier")]))
CODES = CostCodeIndex([CostCodeEntry("06-11-0030", "Framing")])


def test_bound_payment_recipient_can_fill_display_without_claiming_contract():
    from costflow.integrations.native_approval_source import SCHEMA
    from costflow.services.supplier_identity import observed_vendor_resolution

    row = {
        "source_key": "payment_lark", "source_record_id": "original", "request_no": "R1",
        "amount": "100", "payee": "",
        "original_form": {"schema": SCHEMA, "source_identity": ["payment_lark", "original"],
                          "approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
                          "request_no": "R1", "total_minor": 10000, "currency": "USD",
                          "instance_code": PAYMENT, "tenant_key": "example", "native_details": [],
                          "contract_supplier": "", "observed_payment_recipient": "Contract Supplier"},
    }
    result = observed_vendor_resolution(row, VENDORS)
    assert (result.vendor_name, result.vendor_id, result.method) == (
        "Contract Supplier", "", "verified_payment_recipient",
    )
    assert not observed_vendor_resolution({**row, "request_no": "different"}, VENDORS).vendor_name


def payment_source():
    identity = ["payment_lark", "preserved-source-id"]
    return {
        "source_key": identity[0],
        "source_record_id": identity[1],
        "record_key": "preserved-key",
        "request_no": "R1",
        "amount": "100.000",
        "payee": "Actual Recipient",
        "raw_json": {
            "legacy_original": "untouched",
            "_original_form": {
                "schema": "costflow.original-form.v1",
                "source_identity": identity,
                "unique_request_match": True,
                "source_id": "payment",
                "record": {
                    "record_id": "rec1",
                    "fields": {
                        "Request No.": "R1",
                        "Payee Name": "Actual Recipient",
                        "Level": "Project Expense (Hard Cost)",
                        "Status": "Completed",
                        "Confirm Total Amount": 100,
                        "Payment Details (Project Expense - Hard Cost)-Project": "975 Berry Ave",
                        "Payment Details (Project Expense - Hard Cost)-Cost Code": "06-11-0030",
                        "Payment Details (Project Expense - Hard Cost)-Amount": "100",
                        "Payment Details (Project Expense - Hard Cost)-Reason for payment": "Framing",
                    },
                },
                "index": {"kind": "index", "request_no": "R1", "instance_codes": [PAYMENT]},
                "supplier_evidence": {
                    "kind": "supplier_evidence",
                    "provider": "lark_approval",
                    "request_no": "R1",
                    "payment_instance_code": PAYMENT,
                    "serial_verified": True,
                    "status": "verified",
                    "direct_controls": [
                        {
                            "control_id": "widget17700109661140001",
                            "type": "input",
                            "name": "Vendor Name",
                            "value": "Contract Supplier",
                        }
                    ],
                    "connect_controls": [],
                    "associated": [],
                    "vendor_name": "Contract Supplier",
                },
            },
        },
    }


def adapt(source):
    return source_form_flow_result(
        source, project_resolver=PROJECTS, vendor_resolver=VENDORS, code_index=CODES
    )


def test_original_payment_binds_supplier_without_changing_recipient_or_amount():
    source = payment_source()
    before = deepcopy(source)
    result = adapt(source)
    assert result.ready, result.reasons
    assert result.source_identity == ("payment_lark", "preserved-source-id")
    assert result.details[0].supplier_key == "V1"
    assert result.details[0].project_id == "P1"
    assert result.details[0].amount_minor == result.total_minor == 10000
    assert result.raw_source == before == source
    assert source["payee"] == "Actual Recipient"
    assert source["amount"] == "100.000"


def test_missing_form_evidence_cannot_reuse_old_generated_splits():
    source = payment_source()
    source["raw_json"] = {}
    source["split_rows"] = [{"amount": 50}, {"amount": 50}]
    result = adapt(source)
    assert not result.ready
    assert result.total_minor == 10000
    assert result.details == ()
    assert result.reasons == ("original_form_evidence_missing",)


def test_missing_vendor_name_does_not_use_recipient_as_contract_supplier():
    source = payment_source()
    source["payee"] = "Contract Supplier"
    del source["raw_json"]["_original_form"]["supplier_evidence"]
    result = adapt(source)
    assert result.ready, result.reasons
    assert result.details[0].supplier_key == ""
    assert result.details[0].amount_minor == 10000
    assert any("supplier_unresolved" in reason for reason in result.diagnostics)


def test_wrong_binding_or_api_total_is_quarantined():
    source = payment_source()
    source["raw_json"]["_original_form"]["source_identity"][1] = "wrong"
    assert adapt(source).reasons == ("original_form_binding_unverified",)
    source = payment_source()
    source["raw_json"]["_original_form"]["record"]["fields"]["Confirm Total Amount"] = 200
    result = adapt(source)
    assert result.reasons == ("original_form:payment_source_total_changed",)
    assert result.total_minor == 10000


def test_ramp_uses_original_item_amount_and_stable_identity():
    source = {
        "source_key": "ramp",
        "source_record_id": "ramp-line-id",
        "amount": "100",
        "payee": "Contract Supplier",
        "sw_project_addr": "975 Berry Ave",
        "sw_cost_code": "06-11-0030",
    }
    result = adapt(source)
    assert result.ready, result.reasons
    assert result.source_identity == ("ramp", "ramp-line-id")
    assert result.total_minor == 10000


def test_supplier_recognition_uses_verified_payment_field_and_preserves_payee():
    from business_api.vendor_supplier_jobs import _resolve_row
    from costflow.integrations.source_flow_evidence import source_supplier_name
    from costflow.schema import record_id_for_key
    source = payment_source()
    before = deepcopy(source)
    assert source_supplier_name(source) == "Contract Supplier"
    kwargs = dict(resolver=VENDORS, master_by_id={"V1": {"vendor_name": "Contract Supplier"}}, overrides={})
    result = _resolve_row(source, **kwargs)
    assert result.vendor_id == "V1"
    assert result.raw_payee == "Actual Recipient"
    assert source == before
    kwargs["overrides"] = {record_id_for_key(source["record_key"]): {"recognized_vendor_name": "", "recognized_vendor_id": ""}}
    assert _resolve_row(source, **kwargs).vendor_name == ""
    assert _resolve_row(source, **kwargs).state == "user"
    source["raw_json"]["_original_form"]["source_identity"][1] = "other"
    assert source_supplier_name(source) == ""
    kwargs["overrides"] = {}
    assert _resolve_row(source, **kwargs).vendor_id == ""


def test_numeric_merchant_needs_transaction_merchant_fields_and_category():
    from business_api.vendor_supplier_jobs import _resolve_row
    from costflow.services.supplier_identity import supplier_resolver

    resolver = supplier_resolver([{"vendor_id": "id", "vendor_name": "86", "is_supplemental": True}])
    row = {"source_key": "ramp", "record_key": "test", "payee": "86", "raw_json": {
        "canonical_fields": {"merchant_name": "86", "ramp_category": "Fuel and Gas"},
        "raw_values": {"Merchant Name": "86"}}}
    result = _resolve_row(row, resolver=resolver, master_by_id={}, overrides={})
    assert (result.vendor_id, result.vendor_name, result.raw_payee) == ("id", "86", "86")
    for change in ({"raw_json": {}}, {"source_key": "speed_lark"}, {"payee": "$86.00"}):
        changed = _resolve_row({**row, **change}, resolver=resolver, master_by_id={}, overrides={})
        assert (changed.vendor_id, changed.vendor_name, changed.raw_payee) == ("", "", change.get("payee", "86"))

def test_native_payment_recovers_linked_vendor_even_with_blank_raw_payee():
    from costflow.integrations.native_approval_source import SCHEMA
    from costflow.integrations.source_flow_evidence import observed_supplier_name

    code = "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
    packet = {"schema": SCHEMA, "source_identity": ["payment_lark", PAYMENT], "approval_code": code,
              "total_minor": 10000, "tenant_key": "tenant", "instance_code": PAYMENT,
              "request_no": "R1", "currency": "USD", "contract_supplier": "North",
              "native_details": [{"source_item_id": "item1", "project": "975 Berry Ave", "amount": 100,
                                  "code": "06-11-0030", "work_description": "Framing"}]}
    source = {"source_key": "payment_lark", "source_record_id": PAYMENT, "request_no": "R1",
              "amount": 100, "payee": "", "original_form": packet, "linked_supplier_name": "North Builders"}
    resolver = VendorResolver(VendorIndex([Vendor("V2", "North Builders")]))
    assert observed_supplier_name(source, resolver) == "North Builders"
    result = source_form_flow_result(source, project_resolver=PROJECTS, vendor_resolver=resolver, code_index=CODES)
    assert result.ready
    assert [(item.supplier_key, item.amount_minor) for item in result.details] == [("V2", 10000)]
    assert result.raw_source["payee"] == ""


def test_ramp_supplier_evidence_reaches_both_recognition_and_contract_details():
    from costflow.services.supplier_identity import observed_vendor_resolution, supplier_resolver
    from tests.test_ramp_supplier_evidence import entry

    resolver = supplier_resolver(
        [{"vendor_id": "master", "vendor_name": "Acme Home Appliance"}], prefer_standard=True
    )
    source = {
        **entry("Acme Appliance", "Acme Home Appliance"),
        "source_record_id": "ramp-item", "amount": "123.45", "payee": "Acme Appliance",
        "sw_project_addr": "975 Berry Ave", "sw_cost_code": "06-11-0030",
    }
    observed = observed_vendor_resolution(source, resolver)
    parsed = source_form_flow_result(source, project_resolver=PROJECTS, vendor_resolver=resolver, code_index=CODES)
    assert observed.vendor_id == "master" and parsed.ready
    assert [(d.supplier_key, d.amount_minor) for d in parsed.details] == [(observed.vendor_id, 12345)]
    assert parsed.raw_source == source
