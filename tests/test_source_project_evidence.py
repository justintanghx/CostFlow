"""Anonymous original-form shapes, never historical allocation inputs."""
from copy import deepcopy

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import (
    ProjectIndex,
    ProjectResolver,
    VendorIndex,
    VendorResolver,
    make_project,
)
from costflow.services.source_flow_details import adapt_source_transaction


def assert_no_project_expense(result):
    assert result.ready and len(result.details) == 1
    assert result.details[0].project_id == ""
    assert result.details[0].amount_minor == result.total_minor
    assert "item:0:no_project_name" in result.diagnostics


def resolver(extra=()):
    return ProjectResolver(ProjectIndex([
        make_project("A", "123 Maple Avenue, Example City"),
        make_project("B", "456 Birch Street, Example City"),
        make_project("ALL", "All projects"), *extra,
    ]))


def test_narrative_office_and_prefixed_dwelling_do_not_depend_on_prior_leaf_captions():
    office = make_project("office", "310 North Cedar Blvd, Ste 200, Example City")
    site = make_project("house", "232 Orchard Pl, Example City")
    label = "232 B-ADU Orchard Dr. Example City, CA"
    for history in ([], ["310 North Cedar Blvd"]):
        matcher = ProjectResolver(ProjectIndex([office, site], original_names=[label, *history]))
        hits = matcher.field_projects("Moving from 310 N Cedar Blvd", project_field=False)
        assert [p.project_id for p in hits] == ["office"]
        route = matcher.field_projects("Moving from 310 N Cedar Blvd to 20123 Maple St", project_field=False)
        assert [(p.project_id, p.original_name) for p in route] == [("office", ""), ("", "20123 Maple St")]
        assert [p.project_id for p in matcher.field_projects(label, project_field=True)] == ["house"]
        assert not any(p.project_id for p in matcher.field_projects(
            label.replace("Example City", "Other City"), project_field=True))
    matcher = resolver([office, make_project("other", "310 North Cedar Blvd, Ste 500, Example City")])
    assert not any(p.project_id for p in matcher.field_projects("310 N Cedar Blvd", project_field=True))
    units = resolver([make_project(letter, f"232 Orchard Pl ADU Unit {letter}, Example City") for letter in "AB"])
    assert [p.project_id for p in units.field_projects("232 B-ADU Orchard Pl", project_field=True)] == ["B"]


def adapt(project, amounts="11.13", work="", *, projects=None, total=None):
    from decimal import Decimal
    row = {"source_key": "speed_lark", "source_record_id": "anonymous-source",
           "sw_project_addr": project, "flow_split_amount": amounts,
           "amount": total or str(sum(Decimal(v) for v in amounts.split("|"))),
           "sw_cost_code": "01-01-0001", "desc_reason": work}
    original = deepcopy(row)
    result = adapt_source_transaction(row, project_resolver=projects or resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])),
        code_index=CostCodeIndex([CostCodeEntry("01-01-0001", "Example work")]))
    assert row == original == result.raw_source
    assert sum(item.amount_minor for item in result.details) == sum(
        int(Decimal(value) * 100) for value in amounts.split("|"))
    return result


def test_whole_site_plural_and_abbreviated_dwelling():
    from costflow.project_addresses import site_mentions

    assert [hit.project_id for hit in resolver().field_projects(
        "123 Maple Avenue, All Lots, Example City", project_field=True)] == ["A"]
    assert site_mentions("123 Maple Rd Lots", project_field=True)[0].part == ""
    assert site_mentions("123 Maple Rd Lot S", project_field=True)[0].part == "lot S"
    assert site_mentions("123 Maple ADU", project_field=True)[0].part == "adu"


@pytest.mark.parametrize("instruction", ["send the check to:", "mail to:"])
def test_remittance_block_does_not_split_the_expense(instruction):
    work = f"Permit fee\n{instruction}\nPayments department\n456 Birch St, Suite 2"
    result = adapt("123 Maple Avenue", work=work)
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("A", 1113)]
    resumed = resolver().field_projects(work + "\nJob site: 123 Maple Avenue", project_field=False)
    assert [item.project_id for item in resumed] == ["A"]


@pytest.mark.parametrize("count", [1, 10])
def test_label_annotations_preserve_original_item_amounts(count):
    amounts = "|".join(str(i + 1) + ".13" for i in range(count))
    labels = "|".join(["123 Maple Ave || New Construction"] * count)
    result = adapt(labels, amounts)
    assert result.ready, result.reasons
    assert [item.project_id for item in result.details] == ["A"] * count
    assert [item["project"] for item in result.raw_details] == ["123 Maple Ave || New Construction"] * count


def test_empty_middle_position_is_not_annotation():
    result = adapt("123 Maple Ave||456 Birch St", "11|22|33")
    assert result.ready and "item:1:no_project_name" in result.diagnostics
    assert [item.project_id for item in result.details] == ["A", "", "B"]


@pytest.mark.parametrize("label,expected", [
    ("123 Maple Ave || 456 Birch St", [("A", 557), ("B", 556)]),
    ("123 Maple Ave || All projects", [("A", 1113)]),
    ("123 Maple Ave || Multiple Projects", [("A", 1113)]),
    ("123 Maple Ave||New Construction", [("A", 1113)]),
])
def test_scope_labels_split_only_distinct_sites(label, expected):
    result = adapt(label)
    assert result.ready
    assert [(item.project_id, item.amount_minor) for item in result.details] == expected


def test_placeholder_is_never_fuzzy_project_but_explicit_authority_is_preserved():
    index = resolver().index
    assert not index.resolve_one("Multiple Projects").is_matched
    assert ProjectResolver(index, aliases={"Multiple Projects": "ALL"}).resolve_token("Multiple Projects").project_id == "ALL"
    assert ProjectResolver(index, ignores=["Multiple Projects"]).resolve_token("Multiple Projects").state == "ignored"
    exact = resolver([make_project("EXACT", "Multiple Projects")])
    assert exact.resolve_token("Multiple Projects").project_id == "EXACT"
    assert_no_project_expense(adapt("Multiple Projects"))


def test_thirteen_real_items_use_their_own_unique_address():
    projects = resolver([make_project(f"P{i}", f"{700+i} Cedar Avenue") for i in range(13)])
    result = adapt("Multiple Projects", "|".join(str(i + 1) + ".17" for i in range(13)),
                   "|".join(f"{700+i} Cedar Ave\nMonthly invoice" for i in range(13)), projects=projects)
    assert result.ready, result.reasons
    assert [item.project_id for item in result.details] == [f"P{i}" for i in range(13)]


def test_missing_project_single_item_reason_can_identify_unique_address():
    result = adapt("", work="Coverage increase for 123 Maple project as requested.")
    assert result.ready, result.reasons
    assert result.details[0].project_id == "A"


@pytest.mark.parametrize("project,work,expected", [
    ("", "123 Maple Ave and 456 Birch St", [("A", 557), ("B", 556)]),
    ("", "123 Maple Ave and 999 Unknown St", [("A", 557), ("raw:999 Unknown St", 556)]),
    ("", "Invoice 123 for work", [("", 1113)]),
    ("Labor", "1 day at 123 Maple Ave", [("A", 1113)]),
    ("Unknown Explicit Project", "123 Maple Ave", [("A", 1113)]),
])
def test_detail_sites_and_invalid_project_field(project, work, expected):
    result = adapt(project, work=work)
    assert result.ready
    assert [(item.project_id, item.amount_minor) for item in result.details] == expected


def test_mismatched_total_stays_pending_but_multiple_sites_share_one_total():
    assert not adapt("Multiple Projects", "11|22", "123 Maple Ave|456 Birch St", total="40").ready
    result = adapt("Multiple Projects", "11", "123 Maple Ave|456 Birch St")
    assert result.ready
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("A", 550), ("B", 550)]


def test_compact_address_uses_unique_exact_core_not_fuzzy_guess():
    projects = resolver()
    original = "123Maple Ave., Example City"
    result = projects.resolve_token(original)
    assert result.project_id == "A" and result.raw_token == original
    assert adapt(original).details[0].project_id == "A"
    duplicate = resolver([make_project("DUPLICATE", "123 Maple Avenue, Other City")])
    assert duplicate.resolve_token(original).project_id == "A"
    assert duplicate.resolve_token("123Maple Ave").state == "ambiguous"
    unrecognized = adapt(original, projects=duplicate)
    assert unrecognized.ready, unrecognized.reasons
    assert unrecognized.details[0].project_id == "A"
    assert not projects.resolve_token("123Mople Ave").project_id


def test_shared_resolver_supports_contract_label_without_flow_specific_path():
    result = resolver().resolve_token("123 Maple Ave || New Construction")
    assert result.project_id == "A", result
    assert not resolver().resolve_token("123 Maple Ave || 456 Birch St").project_id


def test_source_placeholder_and_label_keep_manual_alias_and_ignore():
    label = "123 Maple Ave || New Construction"
    for token in ("Multiple Projects", label):
        manual = ProjectResolver(resolver().index, aliases={token: "B"})
        assert adapt(token, work="123 Maple Ave", projects=manual).details[0].project_id == "B"
        ignored = ProjectResolver(resolver().index, ignores=[token])
        assert_no_project_expense(adapt(token, work="123 Maple Ave", projects=ignored))


def test_contract_mapper_uses_same_labels_and_whole_contract_gate():
    from costflow.integrations.lark_api_registry import BitableTarget
    from costflow.integrations.sfh_contract_mapping import SFH_BINDINGS, SFHContractMapper
    from costflow.project_map import Vendor
    schema = [{"field_id": b.field_id, "field_name": b.role, "type": b.field_type}
              for b in SFH_BINDINGS]
    mapper = SFHContractMapper(
        BitableTarget("z1wxnr4c1l", "V58pbeYEaahd9HsGjKdu1ifgsCc", "tblFzApsj6DGcpo0"), schema,
        project_resolver=resolver(), vendor_resolver=VendorResolver(VendorIndex([Vendor("V", "Example Vendor")])),
        code_index=CostCodeIndex([CostCodeEntry("01-01-0001", "Example work")]))
    row = {"record_id": "recAnonymous", "fields": {
        "scope": ["Example work"], "codes": [{"type": "text", "text": "01-01-0001"}],
        "final": 27.13, "vendor": "Example Vendor", "project": "123 Maple Ave || New Construction",
        "awarded": True, "date": 1704067200000}}
    original = deepcopy(row)
    mapped = mapper.map_record(row)
    assert mapped["eligible"], mapped["issues"]
    assert mapped["project_id"] == "A" and mapped["amount"] == "27.13"
    assert row == original
    row["fields"]["project"] = "123 Maple Ave || 456 Birch St"
    assert not mapper.map_record(row)["eligible"]


@pytest.mark.parametrize("schedule,header,total,ready", [
    ("7 days at 123|2 days at 456", "9 days *200", "1800", True),
    ("7 days at 123|2 days at 456", "9 days *200", "1801", False),
    ("7 days at 123|1 day at 456", "9 days *200", "1800", False),
    ("7 days at 123|16h at 456", "9 days *200", "1800", False),
    ("7 days at 123|2 days at 456", "7 days *200+2 days *300", "2000", False),
    ("7 days at 123|2 days at 999", "9 days *200", "1800", False),
    ("7 days at 123|2 days at 456|extra work", "9 days *200", "1800", False),
])
def test_item_amount_is_conserved_when_daily_rate_proof_is_incomplete(schedule, header, total, ready):
    row = {"source_key": "speed_lark", "source_record_id": "anonymous-daily", "amount": total}
    entry = {"source_item_id": "original-total", "project": "Labor", "amount": total,
             "work_description": f"Example worker {header}\n{schedule}"}
    original = deepcopy(entry)
    result = adapt_source_transaction(row, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]), structured_details=[entry])
    assert result.ready and entry == original
    assert sum(item.amount_minor for item in result.details) == result.total_minor
    assert [item.project_id for item in result.details] == ["A", "raw:999" if "999" in schedule else "B"]
    if ready:
        assert [item.amount_minor for item in result.details] == [140000, 40000]
        assert all(item["amount_basis"] == "explicit_days_times_daily_rate" for item in result.raw_details)
    else:
        assert all(item.get("amount_basis") != "explicit_days_times_daily_rate" for item in result.raw_details)
        if "16h" in schedule or "999" in schedule:
            assert [item.amount_minor for item in result.details] == [140000, 40000]


@pytest.mark.parametrize("packet_valid", [True, False])
def test_official_packet_without_contracts_uses_real_master_and_real_amounts(packet_valid):
    from business_api.flow_leaf_projection import _record_from_source
    from costflow.services.contract_index import ContractIndex
    from costflow.split_engine import SplitEngine
    from tests.test_source_flow_evidence import payment_source

    source = payment_source()
    packet = source["raw_json"]["_original_form"]
    packet["record"]["fields"].update({
        "Payment Details (Project Expense - Hard Cost)-Project": "123 Maple Ave",
        "Payment Details (Project Expense - Hard Cost)-Amount": "31.17|68.83",
        "Payment Details (Project Expense - Hard Cost)-Cost Code": "06-11-0030|06-11-0030",
        "Payment Details (Project Expense - Hard Cost)-Reason for payment": "First work|Second work",
    })
    if not packet_valid:
        packet["source_identity"] = ["payment_lark", "wrong-source"]
    original = deepcopy(source)
    legacy = ProjectIndex([make_project("LEGACY-NAME", "123 Maple Avenue")])
    engine = SplitEngine(legacy, CostCodeIndex([CostCodeEntry("06-11-0030", "Example work")]))
    engine.set_source_project_index(resolver().index)
    empty = ContractIndex([])
    empty.vendor_resolver = VendorResolver(VendorIndex([]))
    engine.set_contract_index(empty)
    record = _record_from_source(source)
    rows = engine.auto_split(record)
    leaves = [row for row in rows if not any(other.parent_row_id == row.row_id for other in rows)]
    assert not empty.source_mode and source == original
    assert sum(round(row.split_amount * 100) for row in leaves) == 10000
    assert record.derived["source_flow_result"].ready is packet_valid
    if packet_valid:
        assert [round(row.split_amount * 100) for row in leaves] == [3117, 6883]
        assert all(row.recognized_project_id == "A" for row in leaves)
        assert all(not row.contract_allocation.get("contract_id") for row in leaves)
    else:
        assert len(leaves) == 1 and not leaves[0].recognized_project_id
        assert "original_form_binding_unverified" in leaves[0].warning_flags
    assert engine.project_index is legacy
    from costflow.schema import Record

    legacy_values = {"amount": "15", "sw_project_addr": "123 Maple Avenue", "sw_cost_code": "06-11-0030"}
    legacy_record = Record(99, 99, dict(legacy_values), dict(legacy_values))
    legacy_rows = engine.auto_split(legacy_record)
    assert "source_flow_result" not in legacy_record.derived
    assert legacy_rows[0].recognized_project_id == "LEGACY-NAME"


def test_exact_compact_master_name_precedes_ambiguous_street_core():
    index = ProjectIndex([
        make_project("A", "123Maple Avenue, Example City"),
        make_project("B", "123 Maple Avenue, Another City"),
    ])
    exact = index.resolve_one("123Maple Avenue, Example City")
    assert exact.is_matched and exact.matched.project_id == "A"
    assert exact.method == "exact_name"
    abbreviated = index.resolve_one("123Maple Ave")
    assert not abbreviated.is_matched
    assert {item.project_id for item in abbreviated.ambiguous} == {"A", "B"}


@pytest.mark.parametrize("ordinal", ["1st", "2nd", "3rd", "4th", "9th", "11th", "21st"])
def test_ordinal_street_name_is_not_a_joined_door(ordinal):
    from costflow.project_map import _spaced_address_door

    label = f"{ordinal} Street"
    assert _spaced_address_door(label) == label
    projects = resolver([make_project("ORDINAL", f"7682-7692 {ordinal} Street, Example City")])
    match = projects.resolve_token(label)
    assert match.project_id == "ORDINAL" and match.method == "exact_name"
    assert adapt(label, projects=projects).details[0].project_id == "ORDINAL"


def test_joined_door_repair_still_resolves_berry_address():
    projects = resolver([make_project("BERRY", "975 Berry Avenue, Example City")])
    match = projects.resolve_token("975Berry Ave")
    assert match.project_id == "BERRY" and match.method == "norm_core"
    assert not projects.resolve_token("975Borry Ave").project_id

def test_nested_site_identity_survives_source_allocation_and_cannot_cross_lots():
    projects = resolver([make_project("L4U2", "N Example Ave Lot 4 Unit 2"),
                         make_project("L6U2", "N Example Ave Lot 6 Unit 2")])
    result = adapt("N Example Ave, ; Lot 04 Unit 02|N Example Ave Lot 06 Unit 2",
                   "12.34|23.45", projects=projects)
    assert [(item.project_id, item.amount_minor) for item in result.details] == [
        ("L4U2", 1234), ("L6U2", 2345)]


@pytest.mark.parametrize("quantity", ["1 Sheets", "10 sets", "1 Cleaning Session", "1 Lumber"])
def test_quantity_cannot_supply_project_for_a_real_amount(quantity):
    assert_no_project_expense(adapt(quantity))


def test_pending_whole_amount_keeps_unanimous_project_and_original_warning():
    from business_api.flow_leaf_projection import _record_from_source
    from costflow.split_engine import SplitEngine

    record = _record_from_source({"source_key": "speed_lark", "record_key": "pending-project"})
    engine = SplitEngine(resolver().index, CostCodeIndex([]))
    result = adapt("123 Maple Ave|123 Maple Ave", "11|22", total="40")
    record.derived["source_flow_result"] = result
    leaf, = engine.auto_split(record)
    assert (leaf.recognized_project_id, leaf.split_amount, leaf.warning_flags) == (
        "A", 40, ["detail_total_mismatch"])
    assert not leaf.contract_allocation
    record.derived["source_flow_result"] = adapt("123 Maple Ave|456 Birch St", "11|22", total="40")
    leaf, = engine.auto_split(record)
    assert (leaf.recognized_project_id, leaf.split_amount, leaf.warning_flags) == (
        "", 40, ["detail_total_mismatch"])


def test_scope_of_work_lot_uses_same_accounting_parent_as_expense():
    from costflow.integrations.sfh_contract_mapping import _source_single_lot

    projects = resolver([make_project("PARENT", "999 Silver Way", participates_in_cost=True),
                         make_project("CHILD", "999 Silver Way - Lot 04", parent_id="PARENT",
                                      participates_in_cost=False)])
    lot, contract = _source_single_lot("Lot 4: framing", "999 Silver Way", projects)
    assert lot == "4"
    assert contract.project_id == adapt("999 Silver Way Lot 04", projects=projects).details[0].project_id == "PARENT"


def test_itemized_lot_charges_preserve_each_amount_and_shared_lots():
    project = "123 Maple Avenue"
    work = ("Property schedule\n\n123 Maple Avenue 4 Birch St - Lot 1\nAmount Due: $21.31"
            "\n\n123 Maple Avenue 6 Birch St - Lots 2 & 3\nAmount Due: $10.01"
            "\n\nTotal Due: $31.32")
    entry = {"project": project, "work_description": work, "source_item_id": "original", "amount": "31.32"}
    result = adapt_source_transaction({"source_key": "payment_lark", "source_record_id": "example",
        "amount": "31.32"}, project_resolver=resolver(), vendor_resolver=VendorResolver(VendorIndex([])),
        code_index=CostCodeIndex([]), structured_details=[entry])
    assert result.ready and result.raw_details == (entry,)
    assert [(leaf.project_id, leaf.amount_minor) for leaf in result.details] == [
        ("raw:123 Maple Ave Lot 1", 2131), ("raw:123 Maple Ave Lot 2", 501), ("raw:123 Maple Ave Lot 3", 500)]


def test_shared_parent_and_work_package_address_resolve_to_the_observed_base():
    index = ProjectIndex([make_project("P", "810 Sample Road"),
        make_project("W", "810 Sample Road - Horizontal", parent_id="P"),
        make_project("C", "810 Sample Road Lot 4", parent_id="P", participates_in_cost=True),
        make_project("U", "810 Other Road")])
    projects = ProjectResolver(index)
    for caption in ("810 Sample Rd", "810 Sample Road"):
        assert [p.project_id for p in projects.field_projects(caption, project_field=True)] == ["P"]
    assert [p.project_id for p in projects.field_projects("810 Sample Road LOT 04", project_field=True)] == ["C"]
    assert [p.project_id for p in projects.field_projects("810 Other Rd", project_field=True)] == ["U"]

def test_original_timesheet_amounts_precede_weights_and_partial_sites_keep_their_share():
    row = {"source_key": "speed_lark", "source_record_id": "bound-wages", "amount": "100"}
    entry = {"source_item_id": "wages", "project": "Labor", "amount": "100",
             "work_description": "1 day at 123 $60\n2 days at 456\n2 days at 999"}
    result = adapt_source_transaction(row, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]), structured_details=[entry])
    assert result.ready
    assert [(r.project_id, r.amount_minor) for r in result.details] == [("A", 6000), ("B", 2000), ("raw:999", 2000)]


def test_slash_list_in_bound_item_shares_only_its_own_cents():
    row = {"source_key": "speed_lark", "source_record_id": "declared-sites", "amount": "40"}
    entries = [{"source_item_id": "one", "project": "123/456/999", "amount": "30"},
               {"source_item_id": "two", "project": "123 Maple Avenue", "amount": "10"}]
    result = adapt_source_transaction(row, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]), structured_details=entries)
    assert result.ready
    assert [(r.project_id, r.amount_minor) for r in result.details] == [
        ("A", 1000), ("B", 1000), ("raw:999", 1000), ("A", 1000)]

def test_bound_multi_project_dollar_amounts_precede_equal_fallback():
    row = {"source_key": "payment_lark", "source_record_id": "allocated", "amount": "100"}
    entry = {"source_item_id": "native:1", "project": "123 Maple Avenue | 456 Birch Street",
             "amount": "100", "work_description": "123 Maple Avenue $75 + 456 Birch Street $25"}
    result = adapt_source_transaction(row, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]), structured_details=[entry])
    assert result.ready
    assert [(r.project_id, r.amount_minor) for r in result.details] == [("A", 7500), ("B", 2500)]

def test_slash_and_inline_rates_keep_all_observed_payroll_sites():
    row = {"source_key": "speed_lark", "source_record_id": "inline-wages", "amount": "300"}
    entries = [{"source_item_id": "s", "project": "Salary", "amount": "300",
                "work_description": "Salary 123/1 Day/456 2 Days"}]
    for text in ("Salary 123/1 Day/456 2 Days", "1day*$100 at123\n456 2days*100"):
        entries[0]["work_description"] = text
        result = adapt_source_transaction(row, project_resolver=resolver(),
            vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]), structured_details=entries)
        assert result.ready and [(r.project_id, r.amount_minor) for r in result.details] == [("A", 10000), ("B", 20000)]

def test_named_design_and_intersection_require_location_and_keep_distinct_scopes():
    index = ProjectResolver(ProjectIndex([make_project("site", "123 Oak Ave, San Jose, CA 95129")]))
    for text in ("2 Story 797 SF Pre-Approved ADU, San Jose",
                 "797SF 2-Story Pre-approved ADU for the City of San Jose"):
        assert [m.original_name for m in index.field_projects(text, project_field=True)] == [
            "797 SF 2-Story Pre-approved ADU, San Jose"]
    assert [m.original_name for m in index.field_projects("N. Birch Ave and Oak Ave\nSan Jose", project_field=True)] == [
        "N Birch Ave & Oak Ave, San Jose"]
    assert not index.field_projects("797 SF ADU", project_field=True)

def test_ramp_full_project_caption_refines_shortened_import_field():
    row = {"source_key": "ramp", "source_record_id": "card-line", "amount": "23.95",
           "sw_project_addr": "1000 SF for City of San Jose",
           "raw_json": {"canonical": {"project": "1000SF 2-Story ADU for City of San Jose"}}}
    original = deepcopy(row)
    result = adapt_source_transaction(row, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]))
    assert result.ready and [(r.project_id, r.amount_minor) for r in result.details] == [
        ("raw:1000 SF 2-Story ADU for City of San Jose", 2395)]
    assert result.raw_source == row == original

def test_conflicting_per_site_notes_retain_sites_and_authoritative_item_total():
    row = {"source_key": "speed_lark", "source_record_id": "rate-conflict", "amount": "100"}
    entry = {"source_item_id": "item", "project": "Labor", "amount": "100",
             "work_description": "2 days at 123 $80\n1 day at 456 $40"}
    result = adapt_source_transaction(row, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]), structured_details=[entry])
    assert result.ready and [(r.project_id, r.amount_minor) for r in result.details] == [("A", 5000), ("B", 5000)]
    assert "item:0:stated_project_amounts_conflict_equal_share" in result.diagnostics

def test_declared_job_door_uses_only_corroborated_site_evidence():
    names = ["706 Cedar Avenue, Fremont, CA 94538", "706 Cedar Ave", "706 pallets", "706 Elm Road"]
    index = ProjectIndex([], original_names=names, door_evidence_names=names[:-1])
    projects = ProjectResolver(index)
    assert [hit.key for hit in projects.declared_site_projects("706")] == ["raw:706 Cedar Ave"]
    index.observe_original_names(["706 Elm Road"])
    assert [hit.key for hit in projects.declared_site_projects("706")] == ["raw:706"]
    assert not projects.field_projects("706", project_field=False)

    projects = ProjectResolver(ProjectIndex([make_project("C", "706 Cedar Avenue, Fremont, CA")],
                                             door_evidence_names=["706 Elm Road"]))
    assert [hit.key for hit in projects.declared_site_projects("706")] == ["raw:706"]
    projects = ProjectResolver(ProjectIndex([], original_names=["89 Hill Rd Lot 1", "89 Hill Rd Lot 2"]))
    assert [hit.key for hit in projects.declared_site_projects("89")] == ["raw:89"]


def test_declared_lots_share_a_street_but_keep_their_unit():
    projects = resolver([make_project("one", "874 Spruce Rd Lot 1"),
                         make_project("two", "874 Spruce Rd Lot 2")])
    assert [p.project_id for p in projects.field_projects("Spruce_Lot 02", project_field=True)] == ["two"]
    assert [p.project_id for p in projects.field_projects("Spruce Lot 1", project_field=True)] == ["one"]


def test_repeated_shared_caption_binds_explicit_cents_to_each_native_item():
    caption = "Multiple Projects\n- 123 Maple Ave = $2.99\n- 456 Birch St = $3.00\nTotal = 5.99"
    entries = [{"source_item_id": str(pos), "project": caption, "work_description": site, "amount": "3.00"}
               for pos, site in enumerate(["456 Birch St", "123 Maple Ave"])]
    source = {"source_key": "payment_lark", "source_record_id": "expense", "amount": "5.99"}
    result = adapt_source_transaction(source, project_resolver=resolver(), vendor_resolver=VendorResolver(VendorIndex([])),
                                      structured_details=entries, native_instance=True, code_index=CostCodeIndex([]))
    assert result.ready
    assert [(d.project_id, d.amount_minor) for d in result.details] == [("B", 300), ("A", 299)]
    assert all(e["amount"] == "3.00" for e in entries)


def test_payroll_street_and_numbered_dwelling_keep_the_actual_scope():
    index = resolver([make_project("X", "710 Cedar Ave, Sunnyvale"),
                      make_project("Y", "730 Cedar Ave, Sunnyvale"),
                      make_project("U", "710 Cedar Ave ADU, Sunnyvale")])
    assert [p.key for p in index.declared_site_projects("cedar")] == ["raw:Cedar Ave"]
    assert [p.key for p in index.declared_site_projects("710 ADU")] == ["U"]


def test_percentage_door_schedule_preserves_cents_and_raw_source():
    entry = {"source_item_id": "a", "project": "123（30%）456（70%）", "amount": "10.01"}
    result = adapt_source_transaction({"source_key": "speed_lark", "source_record_id": "w", "amount": "10.01"},
        project_resolver=resolver(), vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]),
        structured_details=[entry])
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("A", 300), ("B", 701)]
    assert result.ready and entry["amount"] == "10.01"


def test_repeated_invoice_total_is_allocated_once_to_distinct_native_sites():
    result = adapt_source_transaction({"source_key": "payment_lark", "source_record_id": "i", "amount": "8.15"},
        project_resolver=resolver(), vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]),
        native_instance=True, structured_details=[{"source_item_id": n, "project": p, "amount": "8.15"}
            for n, p in [("one", "123 Maple Ave"), ("two", "456 Birch St")]])
    assert result.ready and [(d.project_id, d.amount_minor) for d in result.details] == [("A", 408), ("B", 407)]


def test_city_license_does_not_take_a_street_with_the_same_name():
    index = resolver([make_project("S", "27 Elmwood Blvd, Palo Alto, CA 94301"),
                      make_project("T", "415 Walnut St, Elmwood, CA 94111")])
    result = adapt("Elmwood", work="Annual business license renewal", projects=index)
    assert_no_project_expense(result)


def test_short_street_label_does_not_displace_bound_delivery_sites():
    result = adapt("Cedar", work="Pick up from 123 Maple Ave and deliver to 456 Birch St",
                   projects=resolver([make_project("C", "912 Cedar Rd, Example City")]))
    assert {d.project_id for d in result.details} == {"A", "B"}

def test_recorded_development_lots_select_the_accounting_address_before_allocation():
    development = make_project("base", "500 Maple Avenue")
    first = make_project("first", "71 Orchard Rd, Example, CA 90001 (500 Lot 1)")
    second = make_project("second", "73 Orchard Rd, Example, CA 90001 (500 Lot 2)")
    development.default_project_id = first.project_id
    index = ProjectIndex([development, first, second],
                         source_aliases={"500 maple ave lot 5b": first.project_id})
    projects = ProjectResolver(index)
    for label, expected in [("500 Maple Avenue", "first"), ("500 Maple Ave Lot 02", "second"),
                            ("500 Maple Ave Lot 5B", "first")]:
        details = adapt(label, projects=projects).details
        assert [(detail.project_id, detail.amount_minor) for detail in details] == [(expected, 1113)]
    assert not any(hit.project_id for hit in projects.field_projects("500 Maple Ave Lot 9", project_field=True))


def test_directory_and_history_bind_variants_without_crossing_a_second_street():
    index = ProjectIndex([make_project("road", "00 Cedar Road"), make_project("other", "0 Cedarbrook Way"),
                          make_project("ordinal", "34 Tenth Avenue")],
                         original_names=["0 Cedar Rd", "34 10th Ave"])
    projects = ProjectResolver(index)
    for label, expected in [("0 Cedar Dr", "road"), ("34 10th Ave", "ordinal"),
                            ("0 Cedarbrook Way", "other")]:
        assert [p.project_id for p in projects.field_projects(label, project_field=True)] == [expected]


def test_cadastral_siblings_remain_independent_with_shared_property_expenses():
    directory = [make_project("parent", "West Acorn Drive, Redwood City, CA 94061", participates_in_cost=True)]
    for lot in (1, 2):
        directory.append(make_project(str(lot),
            f"W Acorn Dr Lot {lot} / {100 + lot} Aspen Way (APN: 010-12-{lot:03d})", parent_id="parent"))
    projects = ProjectResolver(ProjectIndex(directory))
    single = adapt("W Acorn Lot 2_Supplies_900123", projects=projects)
    assert [(d.project_id, d.amount_minor) for d in single.details] == [("2", 1113)]
    qualified = adapt("W Acorn Dr, Redwood City, CA 94061 (Lot 2)", projects=projects)
    assert [(d.project_id, d.amount_minor) for d in qualified.details] == [("2", 1113)]
    shared = adapt("W Acorn, Lot 1 & 2 - New Electric Service", projects=projects)
    assert sorted((d.project_id, d.amount_minor) for d in shared.details) == [("1", 557), ("2", 556)]


def test_same_apartment_number_canonicalizes_repetitions_and_different_door_lists():
    names = ["240 Cassia Blvd", "240 Cassia Blvd Apt 010, Apt 10", "240 Cassia Blvd Unit 10"]
    projects = ProjectResolver(ProjectIndex([], original_names=names))
    assert [[p.key for p in projects.field_projects(n, project_field=True)] for n in names] == [
        ["raw:240 Cassia Blvd Unit 10"]] * 3
    qualified_only = ProjectResolver(ProjectIndex([], original_names=names[1:]))
    assert qualified_only.field_projects(names[0], project_field=True)[0].key == 'raw:240 Cassia Blvd Unit 10'
    assert qualified_only.field_projects('240 Cassia Blvd Unit 11', project_field=True)[0].key.endswith('Unit 11')
    separate = ProjectResolver(ProjectIndex([], original_names=names + ["240 Cassia Blvd Unit 11"]))
    assert separate.field_projects(names[-1], project_field=True)[0].key != separate.field_projects(
        "240 Cassia Blvd Unit 11", project_field=True)[0].key


def test_unit_bills_to_registered_parcel_unless_directory_has_its_own_unit():
    parent = make_project("P", "West Acorn Drive", participates_in_cost=True)
    parcel = make_project("L", "W Acorn Dr Lot 6 / 103 Aspen Way (APN: 010-12-006)", parent_id="P")
    bill = "W Acorn Dr (Lot 6-Unit 2)"
    projects = ProjectResolver(ProjectIndex([parent, parcel]))
    assert [(d.project_id, d.amount_minor) for d in adapt(bill, projects=projects).details] == [("L", 1113)]
    unit = make_project("U", "W Acorn Dr Lot 6 Unit 2", parent_id="L", participates_in_cost=True)
    projects = ProjectResolver(ProjectIndex([parent, parcel, unit]))
    assert [d.project_id for d in adapt("W Acorn Dr Lot 6 Unit 2", projects=projects).details] == ["U"]


def test_confirmed_lot_alias_changes_only_the_qualified_source_address():
    projects = ProjectResolver(ProjectIndex(
        [make_project("base", "217 Aspen Way"), make_project("lot", "221 Aspen Way")],
        original_names=["217 Aspen Way Lot 2", "217 Aspen Way"],
        source_aliases={"217 aspen way lot 2": "lot", "217 (221) aspen way": "lot"}))
    for caption in ("217 Aspen Way (Lot 02) ADU", "217 (221) Aspen Way - New Utility Service"):
        assert [d.project_id for d in adapt(caption, projects=projects).details] == ["lot"]
    assert [d.project_id for d in adapt("217 Aspen Way", projects=projects).details] == ["base"]
    assert [p.project_id for p in projects.declared_site_projects("217")] == ["base"]


def test_compact_road_and_street_only_lot_require_unique_source_evidence():
    directory = [make_project("A", "17 Aspen Ave, San Jose, CA 95128")]
    project = ProjectResolver(ProjectIndex(directory, original_names=["17 Aspen Ave, SJ, CA 95128"]))
    assert project.field_projects("AspenAve", project_field=True)[0].project_id == "A"
    project = ProjectResolver(ProjectIndex(directory, original_names=["83 Aspen Ave Lot 6", "17 Aspen Ave Lot 1"]))
    assert not project.field_projects("AspenAve", project_field=True)
    # Two directory doors require the lot-specific historical caption.
    project = ProjectResolver(ProjectIndex(directory + [make_project("B", "83 Aspen Ave")],
                                           original_names=["83 Aspen Ave Lot 6", "17 Aspen Ave Lot 1"]))
    assert project.field_projects("Aspen Lot 6", project_field=True)[0].key == project.field_projects(
        "83 Aspen Ave Lot 6", project_field=True)[0].key


def test_amount_field_with_bilingual_work_uses_attested_street():
    projects = ProjectResolver(ProjectIndex([], original_names=["450 E Juniper Dr"]))
    record = adapt("500", amounts="500", work="450 E Juniper泳池清洁", projects=projects)
    assert [(item.project_id, item.amount_minor) for item in record.details] == [("raw:450 E Juniper Dr", 50000)]


def test_listing_inspection_uses_subject_property_before_remittance_address():
    record = adapt("Inspection Services LLC", work="Internal listing expense for 72, Aspen Lane, Albany, "
                   "California 94706. Send the check to 95 Aspen Lane, Albany, CA 94706.")
    assert [(item.project_id, item.amount_minor) for item in record.details] == [("raw:72 Aspen Ln", 1113)]

    multiple = adapt("Inspection Services LLC", work="External listing expense for 72 Aspen Lane, Albany, "
                     "CA 94706, 95 Aspen Lane, Albany, CA 94706. Payment due next week.")
    assert {item.project_id for item in multiple.details} == {"raw:72 Aspen Ln", "raw:95 Aspen Ln"}


def test_bond_reference_requires_one_property_and_distinguishes_shared_policies():
    from costflow.project_addresses import property_references
    directory = [make_project("A", "31 Aspen Avenue"), make_project("B", "41 Juniper Drive")]
    captions = [("bond:1234567", "31 Aspen Ave"), ("bond:2345678", "41 Juniper Dr")]
    index = ProjectIndex(directory, reference_captions=captions)
    result = adapt("", work="Subdivision tax bond number: 1234567", projects=ProjectResolver(index))
    assert [item.project_id for item in result.details] == ["A"]
    raw = ProjectResolver(ProjectIndex([], reference_captions=captions))
    assert adapt("", work="Subdivision tax bond number: 1234567", projects=raw).details[0].project_id == "raw:31 Aspen Ave"
    assert property_references("Builder Risk Policy Number: ER123456 / ER789012") == {
        "policy:ER123456", "policy:ER789012"}
    assert not property_references("Employer health policy number: ER123456")
    conflict = ProjectIndex(directory, reference_captions=captions + [("bond:1234567", "41 Juniper Dr")])
    assert not adapt("", work="Subdivision tax bond number: 1234567",
                     projects=ProjectResolver(conflict)).details[0].project_id


def test_generic_multi_header_keeps_qualified_item_and_stated_shift_amounts():
    parent = make_project("P", "West Acorn Drive", participates_in_cost=True)
    lot = make_project("L", "W Acorn Dr Lot 6 / 103 Aspen Way (APN: 010-12-006)", parent_id="P")
    projects = ProjectResolver(ProjectIndex([parent, lot, make_project("A", "81 Dogwood Street"),
                                              make_project("B", "72 Juniper Drive")]))
    detail = adapt("Multiple Projects", work="W Acorn - Lot 6 Subfloor Framing", projects=projects)
    assert [(d.project_id, d.amount_minor) for d in detail.details] == [("L", 1113)]
    wages = adapt("Salary", amounts="440", work="Wages 2.2*$200 NOV1-15\n81 *2day\n72 *0.2day", projects=projects)
    assert [(d.project_id,d.amount_minor) for d in wages.details] == [("A",40000), ("B",4000)]


def test_single_material_quantity_separates_warehouse_from_identified_site():
    projects = ProjectResolver(ProjectIndex([make_project("A", "710 Aspen Way")]))
    delivery = adapt("3 for 710， 27 for warehouse", amounts="1738.98", work="Nails for ADU_12345", projects=projects)
    assert [(d.project_id, d.amount_minor) for d in delivery.details] == [("A", 17390), ("", 156508)]

def test_old_combined_leaf_replays_original_payment_items_and_preserves_explicit_clear():
    from business_api.flow_leaf_projection import _record_from_source
    from costflow.recovery.legacy_master_recognition import restore_project_rows
    from costflow.split_engine import SplitEngine, SplitRow
    from tests.test_source_flow_evidence import payment_source

    source = payment_source()
    source["raw_json"]["_original_form"]["record"]["fields"].update({
        "Payment Details (Project Expense - Hard Cost)-Project": "123 Maple Ave|456 Birch St",
        "Payment Details (Project Expense - Hard Cost)-Amount": "31.17|68.83",
        "Payment Details (Project Expense - Hard Cost)-Cost Code": "06-11-0030|06-11-0030",
    })
    record = _record_from_source(source)
    engine = SplitEngine(resolver().index, CostCodeIndex([CostCodeEntry("06-11-0030", "Example work")]))
    root = SplitRow("old", record.record_id, None, 0, 0, project_name="old combined caption", split_amount=100)
    engine._install(record.record_id, [root])
    assert restore_project_rows(engine, [record]) == [record.record_id]
    leaves = [r for r in engine.rows_by_record[record.record_id] if r.level == 3]
    assert [(r.recognized_project_id, r.split_amount) for r in leaves] == [("A", 31.17), ("B", 68.83)]
    leaves[0].recognized_project_state = "user"
    leaves[0].project_name = leaves[0].recognized_project_id = leaves[0].recognized_project_name = ""
    leaves[1].recognized_project_name = "stale"
    assert restore_project_rows(engine, [record]) == [record.record_id]
    restored = engine.rows_by_record[record.record_id]
    assert [(r.recognized_project_name, r.split_amount) for r in restored if r.level == 3] == [
        ("", 31.17), ("456 Birch Street, Example City", 68.83)]
    assert restore_project_rows(engine, [record]) == []


def test_contract_reference_uses_same_accounting_destination_for_stored_id_and_caption():
    from business_api.source_contract_import import (
        contract_project_identity,
        contract_project_resolver,
    )

    rows = [{"project_id": "parent", "project_name": "180 Aspen Ave", "show_in_cost_summary": True},
            {"project_id": "child", "project_name": "180 Aspen Ave Unit B",
             "raw_json": {"_api_parent_id": "parent"}, "show_in_cost_summary": False}]
    names = {r["project_id"]: r["project_name"] for r in rows}
    reader = contract_project_resolver(rows)
    assert contract_project_identity("child", names, reader) == contract_project_identity("180 Aspen Ave Unit B", names, reader)
    assert contract_project_identity("child", names, reader) == ("parent", "180 Aspen Ave")
    raw = "raw:180 Aspen Ave Unit B"
    assert contract_project_identity(raw, names, reader, source_bound=True) == (raw, raw[4:])
    assert contract_project_identity(raw, names, reader) == ("parent", "180 Aspen Ave")


def test_alternate_doors_and_abbreviated_ordinal_share_the_directory_address():
    catalog = [
        make_project("PAIR", "11891(11893) Berlyn Dove Ct, Jurupa Valley, CA 91752"),
        make_project("STREET", "669 17th Ave, Menlo Park, CA 94025"),
        make_project("LOOKALIKE", "17 Th Ave"),
        make_project("ALMADEN", "882 South Almaden Ave, San Jose, CA 95110"),
    ]
    finder = ProjectResolver(ProjectIndex(catalog, door_evidence_names=["882 S Almaden Ave, San Jose, CA 95110"]))
    for text, key in (
        ("11893 Berlyn Dove Ct\\nINV00494", "PAIR"),
        ("669 17 TH Ave Menlo Park CA", "STREET"),
        ("882 Unit 2 S Almaden Ave San Jose, CA 9511", "ALMADEN"),
    ):
        assert [item.project_id for item in finder.field_projects(text, project_field=True)] == [key]


def test_child_number_in_address_label_obeys_the_project_accounting_option():
    parent = make_project("PARENT", "125 Kirk Ave, San Jose, CA 95127")
    child = make_project("CHILD", "125 Kirk Ave - 17", "PARENT")
    parent.participates_in_cost = True
    child.participates_in_cost = False
    catalog = [parent, child, make_project("OTHER", "17 Th Ave")]
    for separate, expected in ((False, "PARENT"), (True, "CHILD")):
        child.participates_in_cost = separate
        finder = ProjectResolver(ProjectIndex(catalog))
        assert [item.project_id for item in finder.field_projects(
            "125 Kirk Ave | 17", project_field=True,
        )] == [expected]
        result = adapt("125 Kirk Ave | 17", projects=finder)
        assert [(detail.project_id, detail.amount_minor) for detail in result.details] == [(expected, 1113)]


def test_year_prefix_requires_an_independently_witnessed_street():
    finder = ProjectResolver(ProjectIndex([
        make_project("PLAIN", "3604 Green Acre Rd, Oakland, CA 94619"),
        make_project("RANGE", "2024-2028 Cedar Ave, Oakland, CA 94619"),
    ]))
    assert [hit.project_id for hit in finder.field_projects(
        "2024-3604 Green Acre Rd, Oakland, CA 94619", project_field=True,
    )] == ["PLAIN"]
    assert [hit.project_id for hit in finder.field_projects(
        "2024-2028 Cedar Ave, Oakland, CA 94619", project_field=True,
    )] == ["RANGE"]
    assert [hit.original_name for hit in finder.field_projects(
        "2024-3604 Other Rd", project_field=True,
    )] == ["2024-3604 Other Rd"]


def test_descriptive_double_bar_keeps_the_parcel_number_attached():
    parent = make_project("PARENT", "N Capitol Ave, San Jose, CA 95127")
    one = make_project("LOT1", "N Capitol Ave Lot 1 / 2710 Gay Avenue (APN: 484-16-169)", "PARENT")
    four = make_project("LOT4", "N Capitol Ave Lot 4 / 140 N Capitol (APN: 484-16-167)", "PARENT")
    finder = ProjectResolver(ProjectIndex([parent, one, four]))
    for text, project_id in (
        ("N Capitol Ave || Lot 1 (APN: 484-16-169), SFH", "LOT1"),
        ("N Capitol Ave || Lot 4A, SB9 Unit 1 SFH", "LOT4"),
    ):
        assert [hit.project_id for hit in finder.field_projects(text, project_field=True)] == [project_id]


def test_closed_lot_range_allocates_to_each_registered_lot():
    parent = make_project("PARENT", "West Cedar Ave, Example City")
    lots = [make_project(f"LOT{number}",
                         f"West Cedar Ave Lot {number} / {100 + number} Oak Avenue (APN: 01-{number})",
                         parent.project_id) for number in range(1, 5)]
    finder = resolver([parent, *lots])
    result = adapt("West Cedar Ave || Lot 01-4", "92500.01", projects=finder)
    assert [(item.project_id, item.amount_minor) for item in result.details] == [
        ("LOT1", 2312501), ("LOT2", 2312500), ("LOT3", 2312500), ("LOT4", 2312500),
    ]
    unresolved = adapt("West Cedar Ave || Lot 3-6", projects=finder)
    assert len(unresolved.details) == 1
    assert unresolved.details[0].project_id == "raw:West Cedar Ave Lot 3-6"


def test_lot_range_uses_numbered_children_and_their_accounting_parent():
    parent = make_project("PARENT", "719 Fir Avenue, Example City", participates_in_cost=True)
    children = [make_project(f"L{number}", f"719 Fir Ave - {number:02}", parent.project_id,
                             participates_in_cost=False) for number in range(1, 5)]
    result = adapt("719 Fir Ave, Lot 1-4", projects=resolver([parent, *children]))
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("PARENT", 1113)]


def test_global_project_uses_a_site_from_the_same_expense_first():
    result = adapt("All Projects", work="Job site: 123 Maple Avenue")
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("A", 1113)]
    assert [item.project_id for item in adapt("All Projects", work="office overhead").details] == ["ALL"]


def test_slash_after_zip_cannot_create_a_house_number():
    result = adapt("123 Maple Ave, Example City, CA 94555/456 Birch St, Example City, CA 94556")
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("A", 557), ("B", 556)]


def test_derived_summary_cannot_add_a_zip_as_a_third_header_site():
    header = "123 Maple Ave, Example City, CA 94555 & 456 Birch St, Example City, CA 94556"
    source = {"source_key": "speed_lark", "source_record_id": "original", "amount": "15",
              "sw_project_addr": header, "desc_project_addr": "94555 Birch St | 456 Birch St | 123 Maple Ave"}
    result = adapt_source_transaction(source, project_resolver=resolver(),
        vendor_resolver=VendorResolver(VendorIndex([])), code_index=CostCodeIndex([]),
        structured_details=[{"source_item_id": "original", "amount": "15", "project": header,
                             "header_project": header, "work_description": "Shared site expense"}])
    assert [(item.project_id, item.amount_minor) for item in result.details] == [("A", 750), ("B", 750)]


def test_verified_street_zip_can_correct_locality_without_merging_other_doors():
    known = make_project("KNOWN", "550 Grove Ave, Alpha City, CA 94555")
    index = ProjectIndex([known], original_names=[
        "550 Grove Ave, Gamma City, CA 94555", "550 Grove Ave, Alpha City, CA 94555",
    ])
    finder = ProjectResolver(index)
    assert [hit.project_id for hit in finder.declared_site_projects("550")] == ["KNOWN"]
    assert [hit.project_id for hit in finder.field_projects(
        "550 Grove Ave, Gamma City, CA 94555", project_field=True)] == ["KNOWN"]
    for label in ("550 Grove Ave, Gamma City, CA 94556", "551 Grove Ave, Alpha City, CA 94555"):
        assert not any(hit.project_id for hit in finder.field_projects(label, project_field=True))


def test_short_address_does_not_unify_confirmed_different_cities():
    catalog = [
        make_project("A", "874 Camino De Oro, Mountain View, CA 94040"),
        make_project("B", "874 Camino De Oro, San Jacinto, CA 92582"),
    ]
    finder = ProjectResolver(ProjectIndex(catalog))
    assert [hit.project_id for hit in finder.field_projects(
        "874 Camino De Oro, Mountain View, CA 94040", project_field=True,
    )] == ["A"]
    assert [hit.project_id for hit in finder.field_projects(
        "874 Camino De Oro, San Jacinto, CA 92582", project_field=True,
    )] == ["B"]
    assert all(not hit.project_id for hit in finder.field_projects("874 Camino De Oro", project_field=True))


def test_civic_ranges_and_combined_development():
    finder = resolver([make_project("C", "111 & 113 Oak St, Example City, CA 94555")])
    assert [h.original_name for h in finder.field_projects("801–805 Elm St", project_field=True)] == ["801-805 Elm St"]
    assert [h.project_id for h in finder.field_projects(
        "111 & 113 Oak St, Oak, CA 9455", project_field=True)] == ["C"]
    assert len(finder.field_projects("111 & 115 Oak St, Oak, CA 9455", project_field=True)) != 1


def test_declared_adu_requires_unambiguous_unit_evidence():
    base = make_project("MAIN", "301 Birch Ct, Example City")
    adu = make_project("SECOND", "301 Birch Ct, Example City (ADU)")
    history = ["301 Birch Ct ADU Unit 2", "301 Birch Ct Unit 2"]
    finder = ProjectResolver(ProjectIndex([base, adu], original_names=history))
    for label in ("301 ADU", "301 Birch Ct ADU Unit 2", "301 Birch Ct Unit 2"):
        assert [h.project_id for h in finder.declared_site_projects(label)] == ["SECOND"]
    assert not any(h.project_id == "SECOND" for h in finder.declared_site_projects("301 Birch Ct Unit 3"))
    other = make_project("THIRD", "301 Birch Ct Unit 2")
    finder = ProjectResolver(ProjectIndex([base, adu, other], original_names=history))
    assert [h.project_id for h in finder.declared_site_projects("301 Birch Ct Unit 2")] == ["THIRD"]


def test_explicit_travel_list_keeps_city_only_share_unallocated():
    result = adapt("123,456,Other City", work="Gas consumption")
    assert [(d.project_id, d.amount_minor) for d in result.details] == [("A", 371), ("B", 371), ("", 371)]


def test_resubmission_requires_matching_form_evidence_not_just_a_similar_door():
    from costflow.services.source_flow_details import source_reference_captions

    def row(request, address, amount, status="Approved"):
        return dict(source_key="speed_lark", request_no=request, payee="Carpentry Supplies",
                    source_record_id=request, sw_project_addr=address, amount=amount, status=status)

    def resolve(case, peers):
        finder = ProjectResolver(ProjectIndex([make_project("F", "7123 Faircrest Lake Cmn, Example City")],
                                 reference_captions=source_reference_captions([case, *peers])))
        result = adapt_source_transaction(case, project_resolver=finder, vendor_resolver=VendorResolver(VendorIndex([])),
            code_index=CostCodeIndex([]), structured_details=[{"source_item_id": "x", "amount": case["amount"],
                                                             "project": case["sw_project_addr"]}])
        return result.details[0].project_id

    wrong = row("202609020001", "7124 Faircrest Lk", 235, "Rejected")
    approved = row("202609020002", "7123 Faircrest", 235)
    assert resolve(wrong, [approved]) == "F"
    for field, value in (("payee", "Other Payee"), ("amount", 236), ("request_no", "202609030002")):
        assert resolve(wrong, [{**approved, field: value}]) != "F"
    assert resolve({**wrong, "status": "Approved"}, [approved]) != "F"

    old = [row(f"20260902000{i}", "7123 Faircrest Lake Cmn", price) for i, price in enumerate([54, 91, 312])]
    batch = [row(f"20261001000{i}", "71230 Faircrest Lake Cmn", price) for i, price in enumerate([54, 91, 312])]
    assert resolve(batch[0], old + batch[1:]) == "F"
    assert resolve(batch[0], old[:2] + batch[1:]) != "F"
