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
        elif query.startswith(("select 1 from business_api_entity_bindings", "select * from business_api_entity_bindings")):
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


def registration_manifest():
    data = manifest()
    old = data["rows"][0]
    fields = old["source_record"]["fields"]
    fields.update({"PROJECT": "Lot 2 and Lot 3", "Cost Code": "06-11-0000 / 07-24-0000"})
    fields.pop("Negotiated / Final Amount")
    data["schema"] = module.SCHEMA_V2
    data["rows"] = [{
        "source_identity": old["source_identity"], "source_record": old["source_record"],
        "project_id": "", "project_name": "Lot 2 and Lot 3", "project_revision": None,
        "vendor_id": "", "vendor_name": "Test Vendor", "vendor_revision": None,
        "contract_amount": None, "amount_field": None, "vendor_field": "Awarded Bidder", "currency": "USD",
        "allocations": [], "expected_target_ledger_hash": old["expected_target_project_hash"],
    }]
    return data


def test_registration_keeps_unknown_money_and_multiscope_unallocated_and_accepts_full_batch():
    data = registration_manifest()
    for number in range(2, 724):
        row = deepcopy(data["rows"][0])
        row["source_identity"][-1] = f"recTest{number}"
        row["source_record"]["record_id"] = row["source_identity"][-1]
        data["rows"].append(row)
    rows = module.parse_reviewed_contract_manifest(data)
    assert len(rows) == 723
    assert all(row["contract_amount"] is None and row["line_id"] is None and row["project_id"] == "" for row in rows)
    assert len({row["contract_id"] for row in rows}) == 723
    report = run(module.review_contract_targets(TargetCursor(), rows, org_id="local"))
    assert report["unknown_amount_count"] == report["unassigned_project_count"] == report["new_count"] == 723
    assert report["created_line_ids"] == [] and report["total_amount"] == "0.00"


def test_registration_preserves_existing_manual_source_and_other_conflicts_without_losing_new_rows():
    data = registration_manifest()
    for number in (2, 3):
        row = deepcopy(data["rows"][0])
        row["source_identity"][-1] = f"recTest{number}"
        row["source_record"]["record_id"] = row["source_identity"][-1]
        data["rows"].append(row)
    initial = module.parse_reviewed_contract_manifest(data)
    cursor = TargetCursor()
    cursor.heads = [
        {"id": "manual-source-target", "is_deleted": 0, "contract_amount": Decimal("999.99"),
         "raw_json": {"source_identity": data["rows"][0]["source_identity"], "user_edited": True}},
        {"id": initial[1]["contract_id"], "is_deleted": 1, "raw_json": ""},
    ]
    snapshot_hash = module.target_project_hash({"heads": cursor.heads, "lines": [], "overrides": []})
    for row in data["rows"]:
        row["expected_target_ledger_hash"] = snapshot_hash
    report = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert (report["already_present_count"], report["conflict_count"], report["new_count"]) == (1, 1, 1)
    assert report["already_present"][0]["existing_contract_id"] == "manual-source-target"
    assert report["created_contract_ids"] == [initial[2]["contract_id"]]
    assert not any(query.startswith(("insert", "update", "delete")) for query, _ in cursor.statements)


def test_registration_unknown_project_requires_existing_organization_import_role():
    from business_api.secure_file_imports import ImportAuthorizationError

    rows = module.parse_reviewed_contract_manifest(registration_manifest())
    with pytest.raises(ImportAuthorizationError, match="project_scope_denied"):
        run(module.append_reviewed_contracts(TargetCursor(), rows,
            user=SimpleNamespace(org_id="local", role="editor", project_ids=["P1"])))


def test_registration_marks_withheld_source_final_for_visible_amount_review(monkeypatch):
    import json

    from business_api import contract_edit_history, financial_ledger_accounting

    async def no_side_effect(*args, **kwargs):
        return None

    monkeypatch.setattr(financial_ledger_accounting, "lock_accounting_mutation_scopes", no_side_effect)
    monkeypatch.setattr(contract_edit_history, "publish_cascade_line_revisions", no_side_effect)
    data = registration_manifest()
    data["rows"][0]["source_record"]["fields"]["Negotiated / Final Amount"] = 37500
    cursor = TargetCursor()
    result = run(module.append_reviewed_contracts(cursor, module.parse_reviewed_contract_manifest(data),
        user=SimpleNamespace(org_id="local", role="admin", project_ids=[])))
    assert result["rows_imported"] == 1 and result["created_line_ids"] == []
    head_args = next(args for query, args in cursor.statements if query.startswith("insert into cloud_contract_ledger("))
    assert head_args[5] is None and "source_amount_review_required" in head_args[7]
    raw = json.loads(head_args[-1])
    assert raw["source_amount_review_required"] is True
    assert raw["source_record"]["fields"]["Negotiated / Final Amount"] == 37500


def test_registration_reviews_same_original_project_supplier_and_existing_code_without_amount_guessing():
    data = registration_manifest()
    cursor = TargetCursor()
    cursor.vendor.update(vendor_name="Canonical Vendor", recognition_aliases=["Test Vendor"])
    cursor.heads = [{"id": "old-trade", "project_id": "Lot 2 and Lot 3", "vendor_name": "Canonical Vendor",
                     "contract_name": "Different historical wording", "contract_amount": 123, "is_deleted": 1,
                     "raw_json": {"project_ids": ["Lot 2 and Lot 3"]}}]
    cursor.lines = [{"id": "old-line", "contract_id": "old-trade", "scope_cost_code": "06-11-0000", "is_deleted": 1}]
    data["rows"][0]["expected_target_ledger_hash"] = module.target_project_hash({
        "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
    report = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert report["new_count"] == 0 and report["conflict_count"] == 1
    assert report["conflicts"][0]["possible_existing_contract_ids"] == ["old-trade"]
    cursor.heads[0]["project_id"] = "Different Project"
    cursor.heads[0]["raw_json"] = {}
    data["rows"][0]["expected_target_ledger_hash"] = module.target_project_hash({
        "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
    report = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert report["new_count"] == 1 and report["conflict_count"] == 0


def test_registration_operator_candidate_only_holds_known_target_and_never_adopts_it():
    data = registration_manifest()
    cursor = TargetCursor()
    cursor.heads = [{"id": "historical-target", "contract_name": "Another spelling and code",
                     "project_id": "P1", "vendor_name": "Other display name", "raw_json": "", "is_deleted": 0}]
    data["rows"][0]["expected_target_ledger_hash"] = module.target_project_hash({
        "heads": cursor.heads, "lines": [], "overrides": []})
    data["rows"][0]["review_target_ids"] = ["historical-target"]
    report = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert report["new_count"] == report["already_present_count"] == 0 and report["conflict_count"] == 1
    assert report["conflicts"][0]["reason"] == "operator_identified_existing_contract_requires_review"
    assert report["conflicts"][0]["existing_contract_id"] is None
    assert not any(query.startswith(("insert", "update", "delete")) for query, _ in cursor.statements)
    data["rows"][0]["review_target_ids"] = ["nonexistent-target"]
    with pytest.raises(ValueError, match="review_target_missing"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))


@pytest.mark.parametrize("document_kind", ["attachment", "drive"])
def test_shared_source_document_requires_grain_review_without_amount_deduplication(document_kind):
    data = registration_manifest()
    original = data["rows"][0]
    data["rows"] = []
    for number, amount in enumerate(("100.00", "200.00", "100.00"), 1):
        row = deepcopy(original)
        row["source_identity"][-1] = row["source_record"]["record_id"] = f"recDocument{number}"
        row.update(contract_amount=amount, amount_field="Negotiated / Final Amount")
        fields = row["source_record"]["fields"]
        fields["Negotiated / Final Amount"] = float(amount)
        file_id = "shared-file" if number < 3 else "different-file"
        if document_kind == "attachment":
            fields["Contract"] = [{"file_token": file_id}]
        elif number == 1:
            fields["Signed Contract Attachment"] = {"link": f"https://drive.google.com/file/d/{file_id}/view"}
        else:
            fields["Signed Contract Attachment (1)"] = f"https://drive.google.com/open?id={file_id}"
        data["rows"].append(row)
    parsed = module.parse_reviewed_contract_manifest(data)
    report = run(module.review_contract_targets(TargetCursor(), parsed, org_id="local"))
    assert report["created_contract_ids"] == [parsed[2]["contract_id"]]
    assert report["conflict_count"] == 2
    assert {item["reason"] for item in report["conflicts"]} == {"source_shared_contract_document_grain_requires_review"}


def test_change_order_flag_alone_does_not_reject_contract_registration():
    data = registration_manifest()
    data["rows"][0]["source_record"]["fields"]["Change Order"] = True
    report = run(module.review_contract_targets(TargetCursor(), module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert report["new_count"] == 1 and report["conflict_count"] == 0


def test_registration_native_unique_lot_match_and_ambiguous_parent_children():
    data = registration_manifest()
    row = data["rows"][0]
    cursor = TargetCursor()
    cursor.project.update(project_name="123 Test Street")
    row["source_record"]["fields"]["PROJECT"] = "123 Test Street Lot 2"
    row.update(project_id="P1", project_name="123 Test Street", project_revision=2)
    assert run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data),
                                              org_id="local"))["new_count"] == 1
    cursor.other_projects.append({"project_id": "P2", "project_name": "123 Test Street Lot 3",
                                  "revision": 2, "raw_json": {"parent_id": "P1"}})
    with pytest.raises(ValueError, match="source_project_owner_not_unique"):
        run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    row.update(project_id="", project_name="123 Test Street Lot 2", project_revision=None)
    cursor.heads = [{"id": "old-lot-contract", "project_id": "P2", "vendor_name": "Test Vendor",
                     "contract_name": "Original different wording", "is_deleted": 0, "raw_json": {}}]
    cursor.lines = [{"id": "old-lot-line", "contract_id": "old-lot-contract", "scope_cost_code": "06-11-0000"}]
    row["expected_target_ledger_hash"] = module.target_project_hash({
        "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
    review = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert review["conflicts"][0]["possible_existing_contract_ids"] == ["old-lot-contract"]


def test_registration_native_multiple_confirmed_projects_do_not_select_first():
    projects = [{"project_id": "P1", "project_name": "123 Test Street"},
                {"project_id": "P2", "project_name": "456 Other Street"}]
    matched = module._registration_project_match("123 Test Street | 456 Other Street",
                                                module._registration_project_index(projects))
    assert matched["project_id"] == "" and matched["possible_project_ids"] == {"P1", "P2"}


def _morse_projects():
    return [{"project_id": "S0027", "project_name": "346 Morse Ave, Unit 1, Sunnyvale CA 94085",
             "revision": 4, "raw_json": {"_api_name_aliases": ["346 Morse Ave Sunnyvale CA 94085"]}},
            {"project_id": "S0266", "project_name": "346 Morse Ave, Unit 2 (344 Morse Ave)",
             "revision": 4, "raw_json": {"_api_name_aliases": ["344 Morse Ave Sunnyvale CA 94085"]}}]


def test_registration_historical_address_alias_preserves_uid_after_unit_display_change():
    projects = _morse_projects()
    index = module._registration_project_index(projects)
    assert module._registration_project_match("346 Morse Ave", index)["project_id"] == "S0027"
    assert module._registration_project_match("344 Morse Ave", index)["project_id"] == "S0266"
    assert module._registration_project_match(projects[1]["project_name"], index)["project_id"] == "S0266"
    assert module._registration_project_match("346 Morse Ave Unit 2", index)["project_id"] != "S0027"
    data = registration_manifest()
    data["rows"][0]["source_record"]["fields"]["PROJECT"] = "346 Morse Ave"
    data["rows"][0].update(project_id="S0027", project_name=projects[0]["project_name"], project_revision=4)
    cursor = TargetCursor()
    cursor.project, cursor.other_projects = projects[0], projects[1:]
    assert run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data),
                                              org_id="local"))["new_count"] == 1


@pytest.mark.parametrize("conflict", ["historical", "current"])
def test_registration_historical_address_alias_conflicting_owner_remains_ambiguous(conflict):
    projects = _morse_projects()
    if conflict == "historical":
        projects[1]["raw_json"]["_api_name_aliases"].append("346 Morse Avenue, Sunnyvale CA 94085")
    else:
        projects.append({"project_id": "S9999", "project_name": "346 Morse Avenue Sunnyvale CA 94085"})
    for source in ("346 Morse Ave", "346 Morse Avenue"):
        match = module._registration_project_match(source, module._registration_project_index(projects))
        assert match["project_id"] == "" and match["state"] == "ambiguous"
        assert match["possible_project_ids"] == {"S0027", "S0266" if conflict == "historical" else "S9999"}


def test_registration_historical_address_alias_does_not_strip_qualified_or_incomplete_names():
    assert module._unqualified_address_alias_core("346 Morse Ave Sunnyvale CA 94085") == "346 morse ave"
    for value in ("346 Morse", "346 Morse Ave Sunnyvale", "346 Morse Ave Unit 2",
                  "346 Morse Ave Unit2 Sunnyvale CA 94085", "346 Morse Ave UnitA Sunnyvale CA 94085",
                  "346 Morse Ave, Lot A, Sunnyvale CA 94085",
                  "346 Morse Ave | 344 Morse Ave", "346 Morse Ave\nSunnyvale CA 94085"):
        assert module._unqualified_address_alias_core(value) == ""


def test_source_review_reason_withholds_only_selected_source_and_rejects_unknown_reason():
    data = registration_manifest()
    data["rows"][0]["review_source_reason"] = "source_explicit_cancellation"
    report = run(module.review_contract_targets(TargetCursor(), module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert report["new_count"] == 0 and report["conflicts"][0]["reason"] == "source_explicit_cancellation"
    data["rows"][0]["review_source_reason"] = "invented_reason"
    with pytest.raises(ValueError, match="review_source_reason"):
        module.parse_reviewed_contract_manifest(data)


def test_native_vendor_punctuation_expands_collision_review_without_merging_companies():
    data = registration_manifest()
    row = data["rows"][0]
    row["vendor_name"] = row["source_record"]["fields"]["Awarded Bidder"] = "E Rivas"
    cursor = TargetCursor()
    cursor.heads = [{"id": "hampton-old", "project_id": row["project_name"], "vendor_name": "E. Rivas",
                     "contract_name": "Prior plumbing scope", "is_deleted": 0, "raw_json": {}}]
    cursor.lines = [{"id": "hampton-old-line", "contract_id": "hampton-old", "scope_cost_code": "06-11-0000"}]

    def review():
        row["expected_target_ledger_hash"] = module.target_project_hash({
            "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
        return run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))

    matched = review()
    assert matched["new_count"] == matched["already_present_count"] == 0
    assert matched["conflicts"][0]["possible_existing_contract_ids"] == ["hampton-old"]
    cursor.heads[0]["vendor_name"] = "Different Plumbing Company"
    assert review()["new_count"] == 1
    row["vendor_name"] = row["source_record"]["fields"]["Awarded Bidder"] = "E Rivas Inc"
    cursor.heads[0]["vendor_name"] = "E. Rivas LLC"
    assert review()["new_count"] == 1
    assert not any(query.startswith(("insert", "update", "delete")) for query, _ in cursor.statements)


def test_reviewed_independent_scope_keeps_same_document_units_visible_without_bypassing_old_contracts():
    from costflow.services.contract_index import _dedup_ledger_contracts
    from costflow.services.contract_matching import LedgerContract

    data = registration_manifest()
    original = data["rows"][0]
    data["rows"] = []
    for number in (1, 2):
        row = deepcopy(original)
        row["source_identity"][-1] = row["source_record"]["record_id"] = f"recIndependent{number}"
        row.update(contract_amount="14000.00", amount_field="Negotiated / Final Amount",
                   reviewed_independent_scope={"source_field": "SOW", "label": f"Unit {number}"})
        row["source_record"]["fields"].update({"SOW": f"Framing Unit {number}", "Negotiated / Final Amount": 14000,
            "Signed Contract Attachment": {"link": "https://drive.google.com/file/d/SharedUnits/view"}})
        data["rows"].append(row)
    parsed = module.parse_reviewed_contract_manifest(data)
    cursor = TargetCursor()
    review = run(module.review_contract_targets(cursor, parsed, org_id="local"))
    assert review["new_count"] == 2 and review["conflict_count"] == 0
    native = [LedgerContract(contract_id=row["contract_id"], name=row["contract_name"],
        project=row["project_name"], vendor=row["vendor_name"], amount=float(row["contract_amount"])) for row in parsed]
    assert len(_dedup_ledger_contracts(native)) == 2
    assert sum(contract.amount for contract in _dedup_ledger_contracts(native)) == 28000
    cursor.heads = [{"id": "existing-base-scope", "project_id": parsed[0]["project_name"],
        "vendor_name": parsed[0]["vendor_name"], "contract_name": parsed[0]["contract_name"].rsplit(" | ", 1)[0],
        "is_deleted": 0, "raw_json": {}}]
    for row in data["rows"]:
        row["expected_target_ledger_hash"] = module.target_project_hash({"heads": cursor.heads, "lines": [], "overrides": []})
    review = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert review["new_count"] == 0 and review["conflict_count"] == 2
    data["rows"][0]["reviewed_independent_scope"]["label"] = "Unit 3"
    with pytest.raises(ValueError, match="independent_scope_not_in_source"):
        module.parse_reviewed_contract_manifest(data)


def test_native_parent_child_codes_and_verified_scope_only_request_existing_contract_review():
    data = registration_manifest()
    row = data["rows"][0]
    row["project_name"] = row["source_record"]["fields"]["PROJECT"] = "123 Test Street"
    row["vendor_name"] = row["source_record"]["fields"]["Awarded Bidder"] = "Lams Drywall Inc."
    row["source_record"]["fields"].update({"Cost Code": [{"text": "09-29-0000"}], "SOW": "Main house drywall"})
    row["reviewed_independent_scope"] = {"source_field": "SOW", "label": "Main house"}
    cursor = TargetCursor()
    cursor.project["raw_json"] = {"_api_name_aliases": ["Woodland historical title"]}
    cursor.heads = [{"id": "existing-main", "project_id": "Woodland historical title", "vendor_name": "Lam's Drywall",
                     "contract_name": "Drywall/Sheetrock", "is_deleted": 0, "raw_json": {"user_edited": True}}]
    cursor.lines = [{"id": "manual-zero", "contract_id": "existing-main", "scope_cost_code": "09-29-0030",
                     "split_amount": 0, "raw_json": {"user_edited": True}}]

    def review():
        row["expected_target_ledger_hash"] = module.target_project_hash({
            "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
        return run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))

    original_lines = deepcopy(cursor.lines)
    report = review()
    assert report["conflicts"][0]["possible_existing_contract_ids"] == ["existing-main"]
    assert report["new_count"] == report["already_present_count"] == 0
    assert cursor.lines == original_lines  # The stored zero is not an invitation to fill an amount.
    cursor.lines[0]["scope_cost_code"] = "09-30-0030"
    assert review()["new_count"] == 1
    cursor.heads[0]["contract_name"] = "Main house agreed scope"
    assert review()["conflict_count"] == 1
    cursor.heads[0]["vendor_name"] = "Different Drywall Company"
    assert review()["new_count"] == 1
    assert module._native_cost_code_candidate_match("09-29-0030", "09-29-0000")
    assert not module._native_cost_code_candidate_match("09-29-0030", "09-29-0010")
    assert not any(query.startswith(("insert", "update", "delete")) for query, _ in cursor.statements)


def test_independent_scope_field_type_rejects_invalid_json_shape_cleanly():
    data = registration_manifest()
    data["rows"][0]["reviewed_independent_scope"] = {"source_field": [], "label": "Unit 1"}
    with pytest.raises(ValueError, match="independent_scope_evidence"):
        module.parse_reviewed_contract_manifest(data)


@pytest.mark.parametrize("old_evidence, expected_new", [
    ("different_trade", 3), ("same_trade", 0), ("unknown_trade", 0),
    ("shared_proposal", 0), ("same_code", 0), ("old_scope_matches", 0), ("manual_edit", 0),
])
def test_generic_address_caption_preserves_real_scope_and_document_collisions(old_evidence, expected_new):
    data = registration_manifest()
    original = data["rows"][0]
    original["project_name"] = "20860 McClellan Rd"
    original["source_record"]["fields"].update({"PROJECT": original["project_name"],
        "Description": original["project_name"], "Cost Code": "", "Trade/Materials Needed": ["Exterior Glass Railing"]})
    old_record = {"record_id": "recOldStair", "fields": {"PROJECT": original["project_name"],
        "Trade/Materials Needed": ["Stair Railing"], "Proposals": [{"file_token": "stair-document"}]}}
    if old_evidence == "same_trade":
        old_record["fields"]["Trade/Materials Needed"] = ["Exterior Glass Railing"]
    elif old_evidence == "unknown_trade":
        old_record["fields"].pop("Trade/Materials Needed")
    elif old_evidence == "shared_proposal":
        old_record["fields"]["Proposals"] = [{"file_token": "exterior-document"}]
    elif old_evidence == "old_scope_matches":
        old_record["fields"]["SOW"] = "Lot 2 / Lot 3 / Lot 4"
    cursor = TargetCursor()
    cursor.heads = [{"id": "existing-stair", "project_id": original["project_name"], "vendor_name": "Test Vendor",
        "contract_name": original["project_name"], "is_deleted": 0,
        "raw_json": {"source_record": old_record, "source_record_sha256": module.digest(old_record),
                     "user_edited": old_evidence == "manual_edit"}}]
    data["rows"] = []
    for lot, amount in ((2, 12873), (3, 13373), (4, 12873)):
        row = deepcopy(original)
        row["source_identity"][-1] = row["source_record"]["record_id"] = f"recExteriorLot{lot}"
        row.update(contract_amount=f"{amount}.00", amount_field="Negotiated / Final Amount",
                   reviewed_independent_scope={"source_field": "SOW", "label": f"Lot {lot}"})
        row["source_record"]["fields"].update({"SOW": f"Exterior Glass Railing Post System Lot {lot}",
            "Negotiated / Final Amount": amount, "Contract": [{"file_token": "exterior-document"}]})
        if old_evidence == "same_code":
            row["source_record"]["fields"]["Cost Code"] = "05-00-0000"
            cursor.heads[0]["contract_name"] = "05-00-0000 " + original["project_name"]
            cursor.lines = [{"id": "old-stair-line", "contract_id": "existing-stair", "scope_cost_code": "05-00-0000"}]
        row["expected_target_ledger_hash"] = module.target_project_hash({
            "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
        data["rows"].append(row)
    report = run(module.review_contract_targets(cursor, module.parse_reviewed_contract_manifest(data), org_id="local"))
    assert report["new_count"] == expected_new and report["conflict_count"] == 3 - expected_new
    assert all(item["possible_existing_contract_ids"] == ["existing-stair"] for item in report["conflicts"])
    assert not any(query.startswith(("insert", "update", "delete")) for query, _ in cursor.statements)


def test_native_suggested_project_only_withholds_collision_never_assigns_or_fills_zero():
    data = registration_manifest()
    row = data["rows"][0]
    row["project_name"] = row["source_record"]["fields"]["PROJECT"] = "2316 Loma Prieta"
    row["vendor_name"] = row["source_record"]["fields"]["Awarded Bidder"] = "Golden Gate Group"
    row["source_record"]["fields"]["Cost Code"] = "23-00-0000"
    cursor = TargetCursor()
    cursor.project.update(project_id="S0010", project_name="2316 Loma Prieta Ln Menlo Park CA 94025")
    cursor.heads = [{"id": "existing-mechanical", "project_id": "S0010", "vendor_name": "Golden Gate Group",
                     "contract_name": "Mechanical / HVAC", "is_deleted": 0, "raw_json": {"user_edited": True}}]
    cursor.lines = [{"id": "manual-zero", "contract_id": "existing-mechanical", "scope_cost_code": "23-70-0030",
                     "split_amount": 0}]
    row["expected_target_ledger_hash"] = module.target_project_hash({
        "heads": cursor.heads, "lines": cursor.lines, "overrides": []})
    index = module._registration_project_index([cursor.project])
    assert module._registration_project_match(row["project_name"], index)["project_id"] == ""
    assert module._legacy_project_candidate_ids(row["project_name"], index) == {"S0010"}
    parsed = module.parse_reviewed_contract_manifest(data)
    report = run(module.review_contract_targets(cursor, parsed, org_id="local"))
    assert report["conflicts"][0]["possible_existing_contract_ids"] == ["existing-mechanical"]
    assert parsed[0]["project_id"] == "" and cursor.lines[0]["split_amount"] == 0
    assert not any(query.startswith(("insert", "update", "delete")) for query, _ in cursor.statements)
