import asyncio
import json
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api.source_import_changes import (
    plan_source_import_changes,
    retain_original_form_evidence,
)
from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.original_form_evidence_binding import bind_original_form_evidence


def source():
    return {
        "source_key": "payment_lark",
        "source_record_id": "stable",
        "record_key": "payment:one",
        "request_no": "R1",
        "amount": "10",
        "raw_json": {"Project": "975 Berry Ave"},
    }


def packet():
    return {
        "schema": "costflow.original-form.v1",
        "source_identity": ["payment_lark", "stable"],
        "unique_request_match": True,
        "source_id": "payment",
        "record": {"record_id": "api1", "fields": {"Request No.": "R1"}},
    }


def test_ordinary_source_import_cannot_forge_or_replace_evidence():
    incoming = source()
    incoming["raw_json"]["_original_form"] = packet()
    with pytest.raises(ValueError, match="verified_server_refresh"):
        retain_original_form_evidence(None, incoming, "payment_lark")
    old = deepcopy(incoming)
    incoming["raw_json"]["_original_form"]["record"]["record_id"] = "forged"
    with pytest.raises(ValueError, match="verified_server_refresh"):
        retain_original_form_evidence(old, incoming, "payment_lark")


def test_actual_change_planner_retains_then_invalidates_original_evidence():
    old = source()
    old["raw_json"]["_original_form"] = packet()

    async def run():
        body = SimpleNamespace(
            source_key="payment_lark", rows=[source()], import_mode="incremental"
        )
        unchanged = await plan_source_import_changes(None, body, existing_rows=[old])
        assert not unchanged.changed_rows
        changed = source()
        changed["amount"] = "11"
        body.rows = [changed]
        result = await plan_source_import_changes(None, body, existing_rows=[old])
        evidence = result.changed_rows[0]["raw_json"]["_original_form"]
        assert evidence["record"] == packet()["record"]
        assert evidence["unique_request_match"] is False
        assert evidence["binding_invalidated_reason"] == "source_business_values_changed"
        assert old["raw_json"]["_original_form"]["unique_request_match"] is True

    asyncio.run(run())


def test_transport_and_location_only_changes_do_not_invalidate():
    old = source()
    old["raw_json"]["_original_form"] = packet()
    new = source()
    new.update(source_row=40, source_artifact_path="new-path", imported_at="later")
    retained = retain_original_form_evidence(old, new, "payment_lark")
    assert retained["raw_json"]["_original_form"] == packet()


def group(sid="payment", request="R1"):
    spec = json.loads(
        Path("costflow/integrations/original_form_whitelist.json").read_text(encoding="utf8")
    )[sid]
    registration = next(s for s in registered_sources() if s.source_id == sid)
    return {
        "source_id": sid,
        "schema": spec["fields"],
        "records": [
            {
                "record_id": sid + "api",
                "fields": {"Request No.": request, "Bank Secret": "must discard"},
            }
        ],
        "capture": {
            "target": asdict(registration.bitable_target()),
            "unique_count": 1,
            "provider_total": 1,
            "duplicate_count": 0,
            "state": "captured",
            "pages": [{"page": 1, "records": 1}],
        },
    }


def test_binder_uses_existing_identity_and_drops_non_whitelisted_fields():
    result = bind_original_form_evidence([source()], [group()])
    assert len(result) == 1 and result[0]["source_identity"] == ["payment_lark", "stable"]
    assert result[0]["original_form"]["record"]["fields"] == {"Request No.": "R1"}
    assert not result[0]["pending_binding_reasons"]
    # API-only source records cannot become new flows.
    assert bind_original_form_evidence([], [group()]) == ()


def test_speed_binding_requires_all_three_tables_and_bidirectional_uniqueness():
    old = source()
    old["source_key"] = "speed_lark"
    with pytest.raises(ValueError, match="complete_source_set"):
        bind_original_form_evidence([old], [group("speed_1")])
    result = bind_original_form_evidence(
        [old], [group("speed_1"), group("speed_2"), group("speed_3", "other")]
    )
    assert result[0]["original_form"] is None
    assert "api_request_not_unique_across_tables" in result[0]["pending_binding_reasons"]
    result = bind_original_form_evidence([source(), source()], [group()])
    assert all("persisted_request_not_unique" in r["pending_binding_reasons"] for r in result)


def test_registered_collector_emits_only_whitelisted_evidence(monkeypatch):
    import costflow.integrations.lark_nightly_collector as collector
    spec = json.loads(
        Path("costflow/integrations/original_form_whitelist.json").read_text(encoding="utf8")
    )["payment"]
    schema = spec["fields"]
    envelope = {
        "code": 0,
        "data": {
            "items": [
                {
                    "record_id": "api1",
                    "fields": {
                        "Request No.": "R1",
                        "Confirm Total Amount": 10,
                        "Bank Secret": "secret",
                    },
                }
            ],
            "has_more": False,
            "total": 1,
        },
    }
    class Transport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Reader:
        def __init__(self, transport):
            pass

        async def base(self, source, page, *, schema_observer, projector):
            await schema_observer(schema)
            receipt = SimpleNamespace(semantic_hash="hash", unique_count=1, provider_total=1)
            await page(1, None, projector(envelope), receipt)
            return source, schema, receipt, "schema"

    monkeypatch.setattr(collector, "LarkLiveCapture", Reader)

    class Sink:
        original = None
        legacy = None

        async def base_schema(self, *args):
            pass

        async def base_page(self, sid, page, cursor, envelope, receipt):
            self.legacy = envelope

        async def original_form_schema(self, *args):
            pass

        async def original_form_page(self, sid, page, cursor, envelope, receipt):
            self.original = envelope

        async def original_form_complete(self, *args):
            pass

        def persists_projected_flow(self, sid):
            return True

    sink = Sink()
    result = asyncio.run(
        collector.LarkNightlyCollector(
            transport_factory=Transport, sink=sink, capture_unit="flow:payment"
        )(None)
    )
    assert result["capture_only"] is True
    assert sink.original["data"]["items"][0]["fields"] == {
        "Request No.": "R1",
        "Confirm Total Amount": 10,
    }
    assert sink.legacy is None  # Evidence-only capability does not pretend to publish legacy candidates.


def test_verified_cache_not_original_business_signature_but_changes_content_hash():
    from business_api.lark_source_identity import business_signature
    from business_api.source_import_changes import source_content_hash
    original = source()
    enriched = deepcopy(original)
    enriched["raw_json"]["_original_form"] = packet()
    assert business_signature(original) == business_signature(enriched)
    assert source_content_hash(original, "payment_lark") != source_content_hash(enriched, "payment_lark")


def test_inventory_comparison_ignores_only_server_proof_not_business_change():
    from business_api.source_import_changes import _matches_source_upload_hash, source_content_hash
    original = source()
    enriched = deepcopy(original)
    enriched["raw_json"]["_original_form"] = packet()
    full_hash = source_content_hash(enriched, "payment_lark")
    client_hash = source_content_hash(original, "payment_lark")
    assert _matches_source_upload_hash(enriched, "payment_lark", client_hash)
    assert _matches_source_upload_hash(enriched, "payment_lark", full_hash)
    enriched["amount"] = "11"
    assert not _matches_source_upload_hash(enriched, "payment_lark", client_hash)
    assert not _matches_source_upload_hash(enriched, "payment_lark", full_hash)

def test_missing_supplier_uses_only_a_bound_consistent_native_invoice_issuer():
    from costflow.integrations.native_approval_source import SCHEMA
    from costflow.integrations.source_flow_evidence import observed_supplier_name
    from costflow.services.supplier_identity import supplier_resolver

    resolver = supplier_resolver([{"vendor_id": "a", "vendor_name": "Northern Concrete"},
                                  {"vendor_id": "b", "vendor_name": "West Roofing"}])
    packet = {"schema": SCHEMA, "source_identity": ["speed_lark", "native-id"],
              "approval_code": "ea761c59-6afc-4c28-80e0-ebbbcc799443", "total_minor": 15000,
              "tenant_key": "tenant", "instance_code": "native-id", "request_no": "S123",
              "currency": "USD", "contract_supplier": ""}
    def observed(details, **changes):
        row = {"source_key": "speed_lark", "source_record_id": "native-id", "request_no": "S123",
               "amount": 150, "payee": "", "original_form": {**packet, "native_details": details}}
        return observed_supplier_name({**row, **changes}, resolver)

    first = {"project": "125 & 127 Sample Ave\nNorthern Concrete\nSlab\nInvoice Number: 21"}
    other = {"work_description": "West Roofing\nRoof replacement\nInvoice Amount: $150.00"}
    assert observed([first, first], payee="$150.00") == "Northern Concrete"
    assert observed([first], amount=151) == ""
    assert observed([first, other]) == ""
    receipt = {"attachment_names": ["Northern Concrete 07.13.2025 - 105 Test Ave.pdf"]}
    assert observed([receipt]) == "Northern Concrete"
    assert observed([{"attachment_names": ["104 Example_Subcontract Agreement-Roof_West Roofing_signed.pdf"]}]) == "West Roofing"
    assert observed([dict(receipt, work_description="Mileage reimbursement")]) == ""
    assert observed([{"attachment_names": receipt["attachment_names"] + ["West Roofing 07.13.2025.pdf"]}]) == ""
    assert observed([{"work_description": "Bill to\nNorthern Concrete\nInvoice Number: 21"}]) == ""
    assert observed([{"work_description": "Northern Concrete\nDrop off equipment"}]) == ""

    # Invalid payee fields and poisoned supplemental masters cannot mask an
    # explicitly named payee or turn an expense amount/address into an owner.
    assert observed([{"work_description": "To Pay: Sen Li\nProject: 65 Mission Ave"}],
                    payee="65 Mission Ave") == "Sen Li"
    assert observed([{"work_description": "10% Down payment\nNorthern Concrete\nContract Price: $1,500"}],
                    payee="10% downpayment") == "Northern Concrete"
    assert observed([{"project": "97 Canyon", "work_description": "hotel stay"}], payee="97 Canyon") == ""
    assert observed([{"work_description": "Bill to: Town Council\n123 Sample Ave\nInvoice Number: 21"}],
                    payee="50% of remaining balance") == ""
    assert observed([first], payee="123 Sample Ave Homeowners Association") == "123 Sample Ave Homeowners Association"
    assert observed([{"work_description": "Supplier: Amber Ltd\nVendor: Quartz LLC"}],payee="1200") == ""

    linked = {"linked_supplier_name": "West Roofing"}
    assert observed([{"work_description": "hotel stay"}], payee="1697", **linked) == "West Roofing"
    assert observed([first], payee="1697", **linked) == ""
    assert observed([first], payee="1697", amount=151, **linked) == ""
    assert observed([first], payee="Actual Company LLC", **linked) == "Actual Company LLC"

@pytest.mark.parametrize("channel,code", [
    ("payment_lark", "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"),
    ("speed_lark", "ea761c59-6afc-4c28-80e0-ebbbcc799443"),
])
def test_bound_onboarding_expands_abbreviated_payee_only_with_agreeing_evidence(channel, code):
    from costflow.integrations.native_approval_source import SCHEMA
    from costflow.integrations.source_flow_evidence import observed_supplier_name
    from costflow.services.supplier_identity import supplier_resolver

    resolver = supplier_resolver([])
    def observed(short, full, details=("",), **changes):
        packet = {"schema": SCHEMA, "source_identity": [channel, "native-id"], "approval_code": code,
                  "total_minor": 15000, "tenant_key": "tenant", "instance_code": "native-id",
                  "request_no": "S123", "currency": "USD", "contract_supplier": short,
                  "native_details": [{"work_description": desc} for desc in details]}
        row = {"source_key": channel, "source_record_id": "native-id", "request_no": "S123",
               "amount": 150, "original_form": packet, "payee": short, "linked_supplier_name": full}
        return observed_supplier_name({**row, **changes}, resolver)

    for short, full in [("A1", "A1 Garage Acquisition, LLC"), ("Accel", "Accel Fire Protection Services"),
                        ("Edgar", "Edgar Ramirez Gonzalez"), ("Barry Barrett", "Barry R. Barrett"),
                        ("Barry R Barrett", "Barry R. Barrett"), ("Aiden R Miller", "Aiden Ryan Miller")]:
        assert observed(short, full) == full
    assert observed("Barry Miller", "Barry R. Barrett") == "Barry Miller"
    assert observed("Ac", "Accel Fire Protection Services") == "Ac"
    assert observed("Edgar", "Edgar Ramirez Gonzalez", ["reimbursement for hardware"]) == "Edgar"
    assert observed("A1", "A1 Garage Acquisition", ["", "Vendor: A1 Tree Removal"]) == "A1"
    assert observed("Edgar", "Edgar Ramirez Gonzalez", amount=151) != "Edgar Ramirez Gonzalez"

    full = "All Pro Cleaning Specialists, Inc."
    assert observed("All Pro Cleaning Specialist, Inc.", full) == full
    assert observed("North Cleaning Specialist, Inc.", full) == "North Cleaning Specialist, Inc."
    assert observed("All Pro Cleaning Specialist, LLC", full) == "All Pro Cleaning Specialist, LLC"
    assert observed("All Pro Cleaning Specialist, Inc.", full, ["Vendor: Other Cleaning Inc."]) == "All Pro Cleaning Specialist, Inc."
    assert observed("All Pro Cleaning Specialist, Inc.", full, ["Employee reimbursement"]) == "All Pro Cleaning Specialist, Inc."

    # The onboarding caption is independently approved but may itself be absent
    # from the standard directory. Its spelling must not discard a confirmed ID.
    names = {"CR Windows": "VEN-0055", "Homesite Services, Inc.": "HOME", "A1": "OTHER"}
    resolver = SimpleNamespace(standard_vendor_ids=set(names.values()), resolve=lambda raw: SimpleNamespace(
        state="confirmed" if raw in names else "unmatched", vendor_id=names.get(raw, "")))
    assert observed("CR Windows", "CR Window") == "CR Windows"
    assert observed("Homesite Services, Inc.", "Homesite Service Inc.") == "Homesite Services, Inc."
    assert observed("A1", "A1 Garage Acquisition, LLC") == "A1 Garage Acquisition, LLC"
    assert observed("All Pro Cleaning Specialist, Inc.", full) == full

    registration = "Homesite Services, Inc. A California Corporation"
    del names["Homesite Services, Inc."]
    names[registration] = "HOME"
    assert observed("Homesite Services, Inc.", registration) == registration
    assert observed("Homesite Services, LLC", registration) == "Homesite Services, LLC"
