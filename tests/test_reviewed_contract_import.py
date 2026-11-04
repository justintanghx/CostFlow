"""Reviewed subsets reject ambiguity and stale/manual state before business writes."""

import asyncio
import sys
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from business_api import reviewed_contract_import as module


def manifest(*, amount="12000.00"):
    return {"schema": module.SCHEMA, "source_snapshot_sha256": "a" * 64, "rows": [{
        "source_identity": [*module.SOURCE_SCOPE, "recTest1"],
        "source_record": {"record_id": "recTest1", "fields": {
            "Awarded": True, "Awarded Bidder": "Test Vendor", "PROJECT": "123 Test Street",
            "Cost Code": [{"text": "06-11-0000", "type": "text"}],
            "Description": [{"text": "123 Test Street", "type": "text"}],
            "Negotiated / Final Amount": float(amount), "Bid Amount": 9000,
            "Parent items": {},
        }},
        "project_id": "P1", "project_name": "123 Test Street", "project_revision": 2,
        "vendor_id": "V1", "vendor_name": "Test Vendor", "vendor_revision": 3,
        "cost_code": "06-11-0000", "cost_code_revision": 4, "final_amount": amount,
        "currency": "USD", "expected_target_project_hash": module.target_project_hash(
            {"heads": [], "lines": [], "overrides": []}),
    }]}


class TargetCursor:
    def __init__(self):
        self.heads, self.lines, self.overrides, self.bindings = [], [], [], []
        self.project = {"project_id": "P1", "project_name": "123 Test Street", "revision": 2, "is_deleted": 0}
        self.vendor = {"vendor_id": "V1", "vendor_name": "Test Vendor", "revision": 3, "is_deleted": 0}
        self.code = {"code": "06-11-0000", "revision": 4, "is_deleted": 0}
        self.other_projects, self.other_vendors = [], []
        self.statements, self.result = [], []

    async def execute(self, query, args=()):
        self.statements.append((query, args))
        if query.startswith("select project_id,project_name,raw_json,revision from cloud_project_master"):
            self.result = [self.project, *self.other_projects]
        elif query.startswith("select vendor_id,vendor_name,recognition_aliases,revision from cloud_vendor_master"):
            self.result = [self.vendor, *self.other_vendors]
        elif query.startswith("select * from cloud_project_master"):
            self.result = [self.project]
        elif query.startswith("select * from cloud_vendor_master"):
            self.result = [self.vendor]
        elif query.startswith("select * from cloud_cost_code_dict"):
            self.result = [self.code]
        elif query.startswith("select * from cloud_contract_ledger_lines"):
            self.result = deepcopy(self.lines)
        elif query.startswith("select * from cloud_contract_ledger "):
            self.result = deepcopy(self.heads)
        elif query.startswith("select * from cloud_contract_row_overrides"):
            self.result = deepcopy(self.overrides)
        elif query.startswith("select 1 from business_api_entity_bindings"):
            self.result = deepcopy(self.bindings)
        else:
            self.result = []

    async def fetchall(self):
        return self.result

    async def fetchone(self):
        return self.result[0] if self.result else None


def run(coro):
    if sys.platform != "win32":
        return asyncio.run(coro)
    previous = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        return asyncio.run(coro)
    finally:
        asyncio.set_event_loop_policy(previous)


def test_parser_retains_source_and_has_price_independent_identity():
    first = module.parse_reviewed_contract_manifest(manifest())[0]
    second = module.parse_reviewed_contract_manifest(manifest(amount="13000.00"))[0]
    assert first["contract_id"] == second["contract_id"]
    assert first["line_id"] == second["line_id"]
    assert first["source_record_sha256"] != second["source_record_sha256"]
    assert first["contract_amount"] == "12000.00"
    assert first["contract_name"] == "06-11-0000 123 Test Street"
    assert "signed_date" not in first
    assert first["source_record"]["fields"]["Bid Amount"] == 9000


@pytest.mark.parametrize("change,error", [
    (lambda x: x["rows"][0]["source_record"]["fields"].pop("Negotiated / Final Amount"), "amount_invalid"),
    (lambda x: x["rows"][0]["source_record"]["fields"].update(Awarded="true"), "source_not_awarded"),
    (lambda x: x["rows"][0]["source_record"]["fields"].update({"Change Order": True}), "change_order"),
    (lambda x: x["rows"][0]["source_record"]["fields"].update({"Parent items": {"record_ids": ["recParent"]}}), "parent_requires"),
    (lambda x: x["rows"][0]["source_record"]["fields"].update({"Awarded Bidder (1)": "Someone Else"}), "vendor_group"),
    (lambda x: x["rows"][0]["source_record"]["fields"].update({"Cost Code": "06-11-0000 07-24-0000"}), "source_cost_code"),
    (lambda x: x["rows"][0].update(final_amount="12000.001"), "amount_decimal_string"),
    (lambda x: x["rows"][0].update(currency="CNY"), "currency"),
    (lambda x: x["rows"][0].update(vendor_revision=True), "master_revision"),
    (lambda x: x["rows"][0]["source_identity"].__setitem__(2, "another-base"), "source_identity"),
    (lambda x: x["rows"].append(deepcopy(x["rows"][0])), "duplicate_source"),
])
def test_parser_rejects_incomplete_ambiguous_or_unreviewed_input(change, error):
    data = manifest()
    change(data)
    with pytest.raises(ValueError, match=error):
        module.parse_reviewed_contract_manifest(data)


def test_duplicate_json_keys_are_not_silently_accepted():
    with pytest.raises(ValueError, match="duplicate_json_key"):
        module.parse_reviewed_contract_manifest('{"schema":"a","schema":"b"}')


@pytest.mark.parametrize("field,value", [
    ("Negotiated / Final Amount (1)", 12000),
    ("Total Amount per House", 6000),
    ("Total Amount per House (1)", 0),
])
def test_alternative_final_amounts_require_group_review_even_if_equal_or_zero(field, value):
    data = manifest()
    data["rows"][0]["source_record"]["fields"][field] = value
    with pytest.raises(ValueError, match="alternative_amount_requires_review"):
        module.parse_reviewed_contract_manifest(data)


def test_same_vendor_code_cannot_be_repeated_with_a_new_source_id():
    data = manifest()
    duplicate = deepcopy(data["rows"][0])
    duplicate["source_identity"][-1] = "recTest2"
    duplicate["source_record"]["record_id"] = "recTest2"
    data["rows"].append(duplicate)
    with pytest.raises(ValueError, match="duplicate_business_grain"):
        module.parse_reviewed_contract_manifest(data)


def test_target_hash_ignores_order_but_preserves_deleted_and_manual_changes():
    first = {"heads": [{"id": "2", "contract_amount": 12.1}, {"id": "1", "is_deleted": 1}],
             "lines": [{"id": "L1", "raw_json": '{"user_edited":true}'}], "overrides": []}
    equal = deepcopy(first)
    equal["heads"].reverse()
    equal["heads"][1]["contract_amount"] = Decimal("12.100")
    assert module.target_project_hash(first) == module.target_project_hash(equal)
    equal["lines"][0]["raw_json"] = '{"user_edited":false}'
    assert module.target_project_hash(first) != module.target_project_hash(equal)


def test_readonly_review_checks_master_and_manual_target_changes():
    rows = module.parse_reviewed_contract_manifest(manifest())
    cursor = TargetCursor()
    report = run(module.review_contract_targets(cursor, rows, org_id="local"))
    assert report["new_count"] == 1 and report["total_amount"] == "12000.00"
    assert all(query.startswith("select ") and "for update" not in query for query, _ in cursor.statements)
    cursor.vendor["revision"] += 1
    with pytest.raises(ValueError, match="master_changed"):
        run(module.review_contract_targets(cursor, rows, org_id="local"))
    cursor.vendor["revision"] -= 1
    cursor.heads.append({"id": "old", "contract_amount": 1, "vendor_id": "V2", "is_deleted": 1})
    with pytest.raises(ValueError, match="target_changed"):
        run(module.review_contract_targets(cursor, rows, org_id="local"))


@pytest.mark.parametrize("head", [
    {"id": "old", "vendor_id": "V1", "contract_amount": 1, "is_deleted": 1},
    {"id": "old", "vendor_id": "V2", "contract_amount": 12000, "is_deleted": 0},
    {"id": "old", "vendor_id": "", "contract_amount": 1, "is_deleted": 1},
])
def test_reviewed_snapshot_does_not_authorize_legacy_collision_or_revival(head):
    cursor = TargetCursor()
    cursor.heads = [head]
    cursor.lines = [{"id": "old-line", "contract_id": "old", "scope_cost_code": "06-11-0000"}]
    data = manifest()
    data["rows"][0]["expected_target_project_hash"] = module.target_project_hash({
        "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
    with pytest.raises(ValueError, match="existing_identity_requires_review"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))


def test_new_run_with_existing_binding_stops_and_tampered_derived_ids_stop():
    rows = module.parse_reviewed_contract_manifest(manifest())
    cursor = TargetCursor()
    cursor.bindings = [{"exists": 1}]
    with pytest.raises(ValueError, match="already_bound_use_original_run"):
        run(module.review_contract_targets(cursor, rows, org_id="local"))
    cursor.bindings = []
    rows[0]["contract_id"] = "some-other-id"
    with pytest.raises(ValueError, match="parsed_state_changed"):
        run(module.review_contract_targets(cursor, rows, org_id="local"))


def test_append_checks_entire_batch_before_writes_and_preserves_source_binding(monkeypatch):
    from business_api import contract_edit_history, financial_ledger_accounting
    from costflow.services.contract_index import _is_signed

    async def lock(cur, bodies, user):
        assert user.org_id == "local" and all(body.entity_type == "contract_ledger" for body in bodies)

    published = []

    async def publish(cur, rows, *, entity_type):
        published.append((entity_type, rows))

    monkeypatch.setattr(financial_ledger_accounting, "lock_accounting_mutation_scopes", lock)
    monkeypatch.setattr(contract_edit_history, "publish_cascade_line_revisions", publish)
    cursor = TargetCursor()
    rows = module.parse_reviewed_contract_manifest(manifest())
    user = SimpleNamespace(org_id="local")
    assert run(module.append_reviewed_contracts(cursor, rows, user=user)) == 1
    inserts = [(query, args) for query, args in cursor.statements if query.startswith("insert ")]
    assert len(inserts) == 3
    assert all("on conflict" not in query for query, _ in inserts)
    assert inserts[0][1][0] == rows[0]["contract_id"]
    assert inserts[0][1][6] == ""  # No invented signature date.
    assert inserts[0][1][10] == "中标" and _is_signed(inserts[0][1][10])
    assert inserts[2][1][4].obj["award_status"] == inserts[0][1][10]
    assert inserts[2][1][5].obj["award_status"] == inserts[0][1][10]
    assert inserts[1][1][4] == "12000.00"
    assert inserts[2][1][1] == rows[0]["provider_key"]
    assert {kind for kind, _ in published} == {"contract_ledger", "contract_ledger_line"}
    cursor = TargetCursor()
    cursor.bindings = [{"exists": 1}]
    with pytest.raises(ValueError, match="already_bound"):
        run(module.append_reviewed_contracts(cursor, rows, user=user))
    assert not any(query.startswith("insert ") for query, _ in cursor.statements)
    data = manifest()
    second = deepcopy(data["rows"][0])
    second["source_identity"][-1] = "recTest2"
    second["source_record"]["record_id"] = "recTest2"
    second["source_record"]["fields"]["Awarded Bidder"] = "Another Vendor"
    second.update(vendor_id="V2", vendor_name="Another Vendor")
    data["rows"].append(second)
    cursor = TargetCursor()
    with pytest.raises(ValueError, match="source_vendor_owner_not_unique"):
        run(module.append_reviewed_contracts(cursor, module.parse_reviewed_contract_manifest(data), user=user))
    assert not any(query.startswith("insert ") for query, _ in cursor.statements)


@pytest.mark.parametrize("project", [
    "123 Test", "123 Test St Unit 2", "123 Test St, Unit 2", "123 Test St, Phase 1",
    "123 Test St\n123 Other St", "123 Test St | 123 Other St", "123 Test St, 123 Other St",
    "123 Test St, Somewhere", "123 Test St, Elsewhere CA 94000",
])
def test_source_address_partial_compound_qualifier_or_wrong_city_is_not_an_owner(project):
    data = manifest()
    data["rows"][0]["source_record"]["fields"]["PROJECT"] = project
    cursor = TargetCursor()
    cursor.project["project_name"] = "123 Test Street, Somewhere, CA 94000"
    data["rows"][0]["project_name"] = cursor.project["project_name"]
    with pytest.raises(ValueError, match="source_project_"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))


def test_unique_complete_street_can_omit_location_and_use_accepted_aliases():
    data = manifest()
    cursor = TargetCursor()
    cursor.project.update(project_name="123 Test St, Somewhere, CA 94000", raw_json={"_api_name_aliases": ["123 Test Street"]})
    cursor.vendor.update(vendor_name="Canonical Vendor", recognition_aliases=["Test Vendor"])
    data["rows"][0].update(project_name=cursor.project["project_name"], vendor_name=cursor.vendor["vendor_name"])
    result = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert result["new_count"] == 1
    data["rows"][0]["source_record"]["fields"]["PROJECT"] = "123 Test Street, Somewhere CA 94000"
    assert run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))["new_count"] == 1


@pytest.mark.parametrize("kind", ["project", "vendor"])
def test_switching_to_another_valid_master_does_not_change_source_owner(kind):
    data = manifest()
    cursor = TargetCursor()
    old_master = deepcopy(getattr(cursor, kind))
    if kind == "project":
        cursor.other_projects.append(old_master)
        cursor.project.update(project_id="P2", project_name="456 Different Street")
        data["rows"][0].update(project_id="P2", project_name="456 Different Street")
    else:
        cursor.other_vendors.append(old_master)
        cursor.vendor.update(vendor_id="V2", vendor_name="Different Vendor")
        data["rows"][0].update(vendor_id="V2", vendor_name="Different Vendor")
    with pytest.raises(ValueError, match=f"source_{kind}_owner_not_unique"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))


@pytest.mark.parametrize("kind", ["project", "vendor"])
def test_duplicate_accepted_alias_does_not_prefer_exact_canonical_name(kind):
    cursor = TargetCursor()
    if kind == "project":
        cursor.other_projects.append({"project_id": "P2", "project_name": "456 Other Street",
            "raw_json": {"_api_name_aliases": ["123 Test St"]}})
    else:
        cursor.other_vendors.append({"vendor_id": "V2", "vendor_name": "Different Vendor",
            "recognition_aliases": ["TEST VENDOR"]})
    with pytest.raises(ValueError, match=f"source_{kind}_owner_not_unique"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(manifest()), org_id="local"))


def test_vendor_match_does_not_drop_legal_suffix_or_use_fuzzy_similarity():
    cursor = TargetCursor()
    cursor.vendor["vendor_name"] = "Test Vendor LLC"
    data = manifest()
    data["rows"][0]["vendor_name"] = "Test Vendor LLC"
    with pytest.raises(ValueError, match="source_vendor_owner_not_unique"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
