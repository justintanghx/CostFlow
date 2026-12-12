from costflow.integrations.native_approval_source import SCHEMA
from costflow.integrations.source_flow_evidence import observed_supplier_name
from costflow.services.supplier_identity import supplier_resolver


def test_bound_merchant_requires_one_full_organization_and_consistent_role():
    resolver = supplier_resolver([
        {"vendor_id": "1", "vendor_name": "Evergreen Supply"},
        {"vendor_id": "2", "vendor_name": "Evergreen Landscapes"},
        {"vendor_id": "3", "vendor_name": "Home Depot"},
        {"vendor_id": "4", "vendor_name": "John Smith"},
    ], prefer_standard=True)

    def observe(name, text, linked="", amount=20):
        packet = {"schema": SCHEMA, "source_identity": ["speed_lark", "sample"],
                  "approval_code": "ea761c59-6afc-4c28-80e0-ebbbcc799443",
                  "total_minor": 2000, "tenant_key": "tenant", "instance_code": "sample",
                  "request_no": "S123", "currency": "USD", "contract_supplier": name,
                  "native_details": [{"work_description": text}]}
        row = {"source_key": "speed_lark", "source_record_id": "sample", "request_no": "S123",
               "amount": amount, "original_form": packet, "payee": name, "linked_supplier_name": linked}
        return observed_supplier_name(row, resolver)

    assert observe("Home", "For Record Only\n Home Depot\nMaterials") == "Home Depot"
    assert observe("Evergreen", "Evergreen Supply Review") == "Evergreen Supply"
    assert observe("Evergreen", "Purchase", "Evergeen Supply") == "Evergreen Supply"
    assert observe("Evergreen", "Evergreen Supply\nEvergreen Landscapes") == "Evergreen"
    assert observe("Home", "Home Depot\nReimbursement") == "Home"
    assert observe("Home", "Home Depot", amount=25) == "Home"
    assert observe("John", "John Smith") == "John"
