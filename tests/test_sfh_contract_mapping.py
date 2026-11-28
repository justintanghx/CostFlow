import json
from copy import deepcopy
from pathlib import Path

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.integrations.lark_api_registry import BitableTarget
from costflow.integrations.sfh_contract_mapping import SFH_BINDINGS, SFHContractMapper
from costflow.project_map import (
    Project,
    ProjectIndex,
    ProjectResolver,
    Vendor,
    VendorIndex,
    VendorResolver,
)

TARGET = BitableTarget("z1wxnr4c1l", "V58pbeYEaahd9HsGjKdu1ifgsCc", "tblFzApsj6DGcpo0")
SCHEMA = [
    {"field_id": b.field_id, "field_name": b.role, "type": b.field_type}
    for b in SFH_BINDINGS
]
CODE = "08-50-0030"


def record():
    return {
        "record_id": "recTest",
        "fields": {
            "scope": ["Windows"],
            "method": "Subcontractor",
            "codes": [{"type": "text", "text": CODE + " | Openings Window"}],
            "final": 0,
            "bid": 999,
            "vendor": "Vendor alias",
            "fallback_vendor": "Wrong Vendor",
            "project": "Project alias",
            "date": 1704067200000,
            "awarded": True,
            "change_order": False,
            "proposals": [
                {"file_token": "fileTest", "url": "https://example.invalid/auth"}
            ],
        },
    }


def mapper(resolved=True, schema=SCHEMA):
    options = {}
    if resolved:
        options = {
            "project_resolver": ProjectResolver(
                ProjectIndex([Project("P1", "975 House")]),
                aliases={"Project alias": "P1"},
            ),
            "vendor_resolver": VendorResolver(
                VendorIndex([Vendor("V1", "Standard Vendor")]),
                aliases={"Vendor alias": "V1"},
            ),
            "code_index": CostCodeIndex([CostCodeEntry(CODE, "Window")]),
        }
    return SFHContractMapper(TARGET, schema, **options)


def test_actual_shared_alias_resolvers_and_zero():
    raw = record()
    original = deepcopy(raw)
    result = mapper().map_record(raw)
    assert result["issues"] == []
    assert result["eligible"]
    assert result["amount"] == "0"
    assert result["amount_source"] == "final"
    assert result["vendor_id"] == "V1"
    assert result["vendor_name"] == "Standard Vendor"
    assert result["project_id"] == "P1"
    assert result["date_utc"] == "2024-01-01T00:00:00+00:00"
    assert result["proposals"][0]["requires_authenticated_resolution"]
    assert not result["proposals"][0]["permanent_public_link_verified"]
    assert raw == original


@pytest.mark.parametrize("amount", ["broken", True, {}, "NaN"])
def test_invalid_final_not_fallback(amount):
    raw = record()
    raw["fields"]["final"] = amount
    result = mapper().map_record(raw)
    assert result["amount"] is None
    assert result["amount_source"] == "final"
    assert "amount:unreadable" in result["issues"]


@pytest.mark.parametrize("amount", [None, ""])
def test_empty_final_fallback(amount):
    raw = record()
    raw["fields"]["final"] = amount
    assert mapper().map_record(raw)["amount"] == "999"


def test_supplier_fallback_and_ambiguity():
    raw = record()
    raw["fields"]["vendor"] = None
    raw["fields"]["fallback_vendor"] = "Vendor alias"
    assert mapper().map_record(raw)["vendor_id"] == "V1"
    raw["fields"]["fallback_vendor"] = ["A", "B"]
    result = mapper().map_record(raw)
    assert not result["vendor_id"]
    assert "fallback_vendor:invalid_single_select" in result["issues"]


def test_number_and_alias_in_same_provider_cell():
    raw = record()
    raw["fields"].update(project="P0922 | Project alias", vendor="VEN4241 | Vendor alias")
    result = mapper().map_record(raw)
    assert result["eligible"], result["issues"]
    assert [(p["project_id"], p["project_name"]) for p in result["projects"]] == [("P1", "975 House")]
    assert result["vendor_id"] == "V1"


def test_actual_link_field_is_bound_by_provider_id_and_kept_separate_from_attachments():
    raw = record()
    raw["fields"]["Renamed proposals link"] = {"type":"url","link":"https://example.org/a","text":"Proposal"}
    schema = [*SCHEMA, {"field_id":"fldPSIdrN1","field_name":"Renamed proposals link","type":15}]
    result = mapper(schema=schema).map_record(raw)
    assert result["preview_url"] == "https://example.org/a"
    assert result["proposals"][0]["file_token"] == "fileTest"


def test_false_string_not_true():
    raw = record()
    raw["fields"]["awarded"] = "false"
    result = mapper().map_record(raw)
    assert result["awarded"] is None
    assert not result["eligible"]


def test_unknown_code_requires_dictionary_before_splitting():
    assert mapper().map_record(record())["details"][0]["amount"] == "0"
    raw = record()
    raw["fields"]["codes"][0]["text"] += " | 06-11-0010 | Framing"
    result = mapper().map_record(raw)
    assert "codes:unknown" in result["issues"]
    assert not result["details"]


@pytest.mark.parametrize(("source_codes", "expected"), [
    ("08-50-0030,06-11-0010", {"06-11-0010": "5.01", "08-50-0030": "5.00"}),
    ("08-50-0030 $2.75;06-11-0010", {"06-11-0010": "7.26", "08-50-0030": "2.75"}),
    ("08-50-0030 $0;06-11-0010", {"06-11-0010": "10.01", "08-50-0030": "0.00"}),
])
def test_code_splits_preserve_total_and_explicit_amounts(source_codes, expected):
    instance = mapper()
    instance.code_index = CostCodeIndex([CostCodeEntry(CODE, "Window"), CostCodeEntry("06-11-0010", "Framing")])
    raw = record()
    raw["fields"].update(codes=[{"text": source_codes, "type": "text"}], final=10.01)
    result = instance.map_record(raw)
    assert result["eligible"], result["issues"]
    assert {line["code"]: line["amount"] for line in result["details"]} == expected
    assert len({line["source_item_id"] for line in result["details"]}) == 2


def test_master_missing_not_eligible():
    result = mapper(False).map_record(record())
    assert not result["eligible"]
    assert "project:master_resolution_pending" in result["issues"]
    assert "codes:dictionary_resolution_pending" in result["issues"]


def test_source_identity_unchanged_on_edit():
    raw = record()
    one = mapper().map_record(raw)
    raw["fields"].update(date=1735689600000, awarded=False, scope=["Changed"])
    assert one["source_identity"] == mapper().map_record(raw)["source_identity"]


def test_binding_rename_and_type_drift():
    renamed = deepcopy(SCHEMA)
    renamed[0]["field_name"] = "Renamed scope"
    raw = record()
    raw["fields"]["Renamed scope"] = raw["fields"].pop("scope")
    assert mapper(schema=renamed).map_record(raw)["scope"] == ["Windows"]
    renamed[0]["type"] = 1
    with pytest.raises(ValueError):
        mapper(schema=renamed)


def test_real_capture_all_rows():
    capture_path = Path(__file__).parent.parent / "api-evidence/capture.json"
    if not capture_path.exists():
        pytest.skip("Offline source capture is not shipped in the repository")
    capture = json.loads(
        (Path(__file__).parent.parent / "api-evidence/capture.json").read_text(
            encoding="utf-8"
        )
    )
    actual = SFHContractMapper(TARGET, capture["schema"])
    rows = [actual.map_record(row) for row in capture["records"]]
    assert len(rows) == 5498
    assert len({tuple(row["source_identity"]) for row in rows}) == 5498
    assert not any(row["eligible"] for row in rows)
    assert all(
        row["raw_record"] == original
        for row, original in zip(rows, capture["records"], strict=True)
    )


def test_single_code_needs_no_extra_coverage_confirmation():
    result = mapper().map_record(record())
    assert result["eligible"]
    assert result["details"][0]["basis"] == "source_single_project_single_code"


def test_missing_optional_date_does_not_exclude_cost():
    raw = record()
    del raw["fields"]["date"]
    del raw["fields"]["change_order"]
    result = mapper().map_record(raw)
    assert result["eligible"]
    assert result["change_order"] is False
    assert "date:missing" in result["issues"]


@pytest.mark.parametrize("suffix", ["-123", ".5", "123x", "x123", "-abc", "_abc"])
def test_malformed_code_cannot_become_detail(suffix):
    raw = record()
    raw["fields"]["codes"] = [{"type": "text", "text": CODE + suffix + " | Window"}]
    result = mapper().map_record(raw)
    assert result["codes"] == [CODE + suffix]
    assert "codes:unknown" in result["issues"]
    assert not result["details"]
    assert not result["eligible"]


def test_space_separated_dash_label_can_be_eligible():
    raw = record()
    raw["fields"]["codes"] = [{"type": "text", "text": CODE + " - Window"}]
    result = mapper().map_record(raw)
    assert result["eligible"]
    assert result["details"][0]["code"] == CODE


@pytest.mark.parametrize(
    "label,projects",
    [
        (
            "148 & 156 Crescent Ave.",
            [
                Project("S0247", "148 Crescent Ave"),
                Project("S0136", "156 Crescent Ave"),
            ],
        ),
        (
            "4173 & 4179 Moreland Way",
            [
                Project("S0072", "4173 Moreland Way"),
                Project("S0249", "4179 Moreland Way"),
            ],
        ),
    ],
)
def test_real_combined_door_label_is_multiple_projects(label, projects):
    instance = mapper()
    instance.project_resolver = ProjectResolver(ProjectIndex(projects))
    raw = record()
    raw["fields"]["project"] = label
    raw["fields"]["scope"] = ["Building 1 Per Plan 2"]
    result = instance.map_record(raw)
    assert {p["project_id"] for p in result["projects"]} == {
        p.project_id for p in projects
    }
    assert result["project_id"] == ""
    assert result["eligible"], result["issues"]
    assert {line["project_id"] for line in result["details"]} == {p.project_id for p in projects}
    assert all(line["amount"] == "0.00" for line in result["details"])


def test_real_combined_parent_can_remain_one_project():
    instance = mapper()
    instance.project_resolver = ProjectResolver(
        ProjectIndex([Project("PARENT", "148 & 156 Crescent Ave")])
    )
    raw = record()
    raw["fields"]["project"] = "148 & 156 Crescent Ave."
    result = instance.map_record(raw)
    assert result["eligible"], result["issues"]
    assert result["project_id"] == "PARENT"
    assert len(result["details"]) == 1


def test_suggested_supplier_id_is_not_used_for_contract_with_named_source_supplier():
    from types import SimpleNamespace
    class SuggestedVendor:
        def resolve(self, _):
            return SimpleNamespace(state='suggested', vendor_id='V1', vendor_name='Supplier')
    instance = mapper()
    instance.vendor_resolver = SuggestedVendor()
    result = instance.map_record(record())
    assert result['eligible']
    assert not result['vendor_id']
    assert result['source_supplier'] == {'name': 'Vendor alias', 'field': 'vendor', 'match_review': True}
    assert 'vendor:unresolved' in result['vendor_review_issues']


def test_signed_contract_evidence_is_separate_and_source_bound():
    raw = record()
    raw["fields"]["contract_attachments"] = [{
        "file_token": "signedFile", "name": "Signed.pdf", "size": 100,
        "type": "application/pdf", "url": "https://example.invalid/auth",
    }]
    original = deepcopy(raw)
    result = mapper().map_record(raw)
    signed = result["contract_attachments"][0]
    assert signed["source_field_id"] == "flddxOnNyv"
    assert signed["source_record_id"] == "recTest"
    assert signed["raw"] == raw["fields"]["contract_attachments"][0]
    assert signed["file_token"] == "signedFile"
    assert result["proposals"][0]["file_token"] == "fileTest"
    assert result["eligible"]
    assert result["details"][0]["amount"] == "0"
    assert raw == original
    signed["raw"]["name"] = "changed"
    assert raw == original


@pytest.mark.parametrize("attachments", [None, [], "bad", [{}], [{"file_token": " "}]])
def test_optional_contract_files_do_not_redefine_financial_eligibility(attachments):
    raw = record()
    raw["fields"]["contract_attachments"] = attachments
    result = mapper().map_record(raw)
    assert result["eligible"]
    assert result["contract_attachments"] == []


def test_signed_contract_field_rename_and_type_drift():
    schema = deepcopy(SCHEMA)
    field = next(f for f in schema if f["field_id"] == "flddxOnNyv")
    field["field_name"] = "Renamed signed file"
    raw = record()
    raw["fields"]["Renamed signed file"] = [{"file_token": "signedFile"}]
    assert mapper(schema=schema).map_record(raw)["contract_attachments"][0]["file_token"] == "signedFile"
    field["type"] = 1
    with pytest.raises(ValueError, match="mapped_field_missing_or_type_changed"):
        mapper(schema=schema)
