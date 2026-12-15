from copy import deepcopy

import pytest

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

INDEX = CostCodeIndex(
    [CostCodeEntry("06-11-0030", "Framing"), CostCodeEntry("08-50-0030", "Window")]
)
PROJECTS = ProjectResolver(
    ProjectIndex([Project("P1", "975 Berry Ave"), Project("P2", "100 Test Ave")])
)
VENDORS = VendorResolver(VendorIndex([Vendor("V1", "Example Contractor")]))


def test_priced_ramp_original_caption_precedes_derived_door_fragments():
    directory = ProjectResolver(ProjectIndex([
        Project("child", "975 Berry Ave, San Jose, CA 95112（100 Lot 1）"),
        Project("parent", "100 Test Ave"),
        Project("other", "205 Oak St"),
    ]))
    source = dict(source_key="ramp", source_record_id="line", amount="13.21",
                  payee="Example Contractor", sw_cost_code="06-11-0030 Framing",
                  desc_project="975 Berry Ave, San Jose, CA 95112 (100 Lot 1)",
                  sw_project_addr="975 Berry Ave, San Jose, CA 95112 | 100")

    def split(row):
        result = adapt_source_transaction(row, project_resolver=directory, vendor_resolver=VENDORS, code_index=INDEX)
        assert result.raw_source == row
        return [(d.project_id, d.amount_minor) for d in result.details]

    assert split(source) == [("child", 1321)]
    pair = "975 Berry Ave | 205 Oak St"
    assert split({**source, "desc_project": pair, "sw_project_addr": pair}) == [("child", 661), ("other", 660)]
    assert split({**source, "flow_split_amount": "10|3.21", "sw_project_addr": pair}) == [
        ("child", 1000), ("other", 321)]


def test_priced_site_qualifiers_preserve_one_actual_owner():
    from costflow.services.source_flow_details import _item_project_evidence

    resolver = ProjectResolver(ProjectIndex([
        Project("A", "975 Berry Ave (100 Lot 1)"), Project("B", "100 Test Ave"),
        Project("C", "N Example Ave Lot 2"), Project("D", "N Example Ave Lot 3"),
    ]))
    for entry, expected in [
        ({"project": "975 Berry Ave (Old 100 Test Ave) Lot 1"}, "A"),
        ({"project": "Multiple Projects", "work_description": "975 Berry Ave(Lot 1-100 Test Ave) Fuel"}, "A"),
        ({"project": "Multiple Projects (Team)", "work_description": "Framing Lot #2\nN Example Ave."}, "C"),
    ]:
        resolved = _item_project_evidence(entry, {}, resolver, single_item=False)
        assert [r.project_id for _, r in resolved] == [expected]


def source():
    # Minimized, supplier/identity-redacted source request 202609300017.
    # Original amounts, code labels, project and empty desc_details retained.
    return {
        "source_key": "speed_lark",
        "source_record_id": "redacted",
        "amount": "27426.21",
        "flow_split_amount": "26970.69|455.52",
        "sw_project_addr": "975 Berry Ave",
        "payee": "Example Contractor",
        "sw_cost_code": "06-11-0030 Framing Wood, Plastics, and Composites - Framing - Framing Subcontractor|08-50-0030 | Openings Material - Window - Window Subcontractor",
        "desc_details": "",
        "desc_reason": "Framing Works\nInvoice Amount: $26,970.69|Window and Sliding Works\nInvoice Amount: $455.52",
    }


def adapt(row, **kwargs):
    return adapt_source_transaction(
        row,
        project_resolver=PROJECTS,
        vendor_resolver=VENDORS,
        code_index=INDEX,
        **kwargs,
    )


def test_calendar_wraps_are_bound_to_one_verified_item():
    from costflow.integrations.approval_calendar import calendar_columns

    def box(x, y, label):
        return ([[x, y], [x + 45, y], [x + 45, y + 10], [x, y + 10]], label, 0.93)

    cells = [box(100 + i * 60, 30, day) for i, day in enumerate(("Mo", "Tu", "We", "Th", "Fr"))]
    cells += [box(100, 70, "97"), box(102, 90, "5 Ber"), box(103, 110, "ry Ave"),
              box(160, 80, "100 Test"), box(220, 80, "975 Berry"), box(280, 80, "100 Missing")]
    assert not calendar_columns(cells)
    columns = calendar_columns([box(0, 0, "Team Scope"), *cells])
    row = dict(source(), amount="9.01", sw_project_addr="Multiple Projects", sw_cost_code="", desc_reason="")
    schedule = {"basis": "calendar_columns", "sha256": "f" * 64, "columns": columns}
    entry = dict(source_item_id="crew", amount="9.01", project="Multiple Projects",
                 work_description="Cleaning", site_schedule=schedule)
    result = adapt(row, native_instance=True, structured_details=[entry])
    assert [(d.project_id, d.amount_minor) for d in result.details] == [("P1", 451), ("P2", 450)]
    schedule.pop("sha256")
    assert not any(d.project_id for d in adapt(row, native_instance=True, structured_details=[entry]).details)


def test_completed_work_prices_must_be_itemized_twice_and_balanced():
    index = CostCodeIndex([CostCodeEntry("09-90-0000", "Painting"), CostCodeEntry("02-40-0000", "Demolition")])
    memo = "Payment is only for the completed work items\n1. Interior Painting - $1,200\n2. Demolition - $300"
    entry = dict(project="975 Berry Ave", source_item_id="one", amount="1500", header_text={"Memo": memo},
                 work_description="Interior Painting - $1,200\nDemolition - $300")

    def read(memo):
        return adapt_source_transaction(dict(source(), amount="1500", sw_cost_code="", desc_reason=""),
            project_resolver=PROJECTS, vendor_resolver=VENDORS, code_index=index, native_instance=True,
            structured_details=[dict(entry, header_text={"Memo": memo})]).details

    assert [(d.code, d.amount_minor) for d in read(memo)] == [("09-90-0000", 120000), ("02-40-0000", 30000)]
    for other in ("", memo.replace("300", "400"), memo.replace("1,200", "1,,200")):
        assert [d.amount_minor for d in read(other)] == [150000]


def test_real_minimized_request_amount_relations():
    row = source()
    original = deepcopy(row)
    result = adapt(row)
    assert result.ready, result.reasons
    assert [r.amount_minor for r in result.details] == [2697069, 45552]
    assert [r.code for r in result.details] == ["06-11-0030", "08-50-0030"]
    assert "Framing Works" in result.details[0].work_description
    assert "Window and Sliding" in result.details[1].work_description
    assert sum(r.amount_minor for r in result.details) == 2742621
    assert row == original == result.raw_source


@pytest.mark.parametrize("label", ["Multiple Project", "Multiple Projects"])
def test_declared_multisite_work_keeps_short_originals_among_directory_sites(label):
    row = dict(source(), amount="10.01", sw_project_addr=label, sw_cost_code="", desc_reason="")
    work = "Gas reimbursement\n975 Berry Ave\n1025 N 5th\n100 Eowa\n100 Test Ave"

    def split(text):
        entry = dict(project=label, source_item_id="item", amount="10.01", work_description=text)
        result = adapt(row, native_instance=True, structured_details=[entry])
        assert result.ready and sum(d.amount_minor for d in result.details) == 1001
        return {d.project_id for d in result.details}

    assert split(work) == {"P1", "P2", "raw:1025 N 5th", "raw:100 Eowa"}
    assert split("975 Berry Ave\n100 Test Ave\n1 Sheets\n10 sets") == {"P1", "P2"}


@pytest.mark.parametrize("label", ["Multiple Project", "Multiple Projects", "Multiple Porjects"])
def test_bound_approval_schedule_preserves_repeated_invoices_and_residual_cents(label):
    row = dict(source(), amount="9.01", sw_project_addr=label, sw_cost_code="", desc_reason="")
    entry = dict(project=label, source_item_id="item", amount="9.01", work_description="Salary")

    def run(schedule, work="Salary"):
        return adapt(row, native_instance=True,
                     structured_details=[dict(entry, work_description=work, site_schedule=schedule)])

    priced = {"basis": "attachment_prices",
              "rows": [["975 Berry Ave", 300], ["100 Test Ave", 500], ["975 Berry Ave", 101]]}
    result = run(priced)
    assert result.ready, result.reasons
    assert [(d.project_id, d.amount_minor) for d in result.details] == [("P1", 300), ("P2", 500), ("P1", 101)]
    changed = adapt(row, native_instance=True, structured_details=[dict(entry, amount="2.10", site_schedule=priced)])
    assert changed.ready and [d.amount_minor for d in changed.details] == [300, 500, 101]
    assert len({d.source_item_id for d in result.details}) == 3
    times = dict(basis="attachment_time", unit="hours", workers=2, rows=[["975 Berry Ave", "8"], ["100 Test Ave", "16"]])
    assert [d.amount_minor for d in run(times, "2 Workers").details] == [300, 601]
    ledger = CostCodeIndex([CostCodeEntry("06-11-0000", "Framing"), CostCodeEntry("06-11-0010", "Framing Labor")])
    payroll = dict(entry, expense_types=["Labor", "Subcontractor"],
                   site_schedule=dict(priced, hourly_trades=["Framing", "Mixed", ""]))
    hourly = adapt_source_transaction(row, project_resolver=PROJECTS, vendor_resolver=VENDORS,
                                     code_index=ledger, native_instance=True, structured_details=[payroll])
    assert [d.code for d in hourly.details] == ["06-11-0010", "", ""]
    for invalid in (run(times, "1 Worker"), run(dict(priced, rows=priced["rows"][:2])), run({})):
        assert invalid.ready
        assert [(d.project_id, d.amount_minor) for d in invalid.details] == [("", 901)]


def test_unlabelled_register_requires_unique_invoices_and_reconciled_amounts(monkeypatch):
    from costflow.integrations import approval_site_schedule as schedule

    lines = [
        [1, "302-1", "10 Oak Rd", "due", 12, 12],
        [2, "302-2", "10 Oak Rd", "due", 10, 10],
        [3, "401-2", "28 Hill St", "due", 8.51, 8.51],
        [None, None, "TOTAL", None, None, 30.51],
    ]
    monkeypatch.setattr(schedule, "_tables", lambda _: [lines])
    assert schedule._read_schedule(b"", 3051)["rows"] == [
        ("10 Oak Rd", 1200), ("10 Oak Rd", 1000), ("28 Hill St", 851)]
    assert schedule._read_schedule(b"", 3050) is None
    for row, col, invalid in [(0, 4, 2), (1, 1, "302-1"), (3, 5, 29), (2, 0, 4)]:
        old, lines[row][col] = lines[row][col], invalid
        assert schedule._read_schedule(b"", 3051) is None
        lines[row][col] = old


def test_shared_timesheet_respects_individual_scope_and_blank_holiday(monkeypatch):
    from costflow.integrations import approval_site_schedule as schedule

    lines = [
        ["Project", "Worker", "Days", "Total days per worker"],
        ["10 Oak Rd", "Ana Lee", 1, 1.5],
        ["28 Hill St", "Ana Lee", 0.5, None],
        ["Holiday Pay", "Ana Lee", None, None],
        ["19 Park Ct", "Ana Wu", 2, 2],
    ]
    monkeypatch.setattr(schedule, "_tables", lambda _: [lines])
    actual = schedule._read_schedule(b"", 501, "Electric - Ana Lee\n1 Worker")
    assert actual["workers"] == 1
    assert dict(actual["rows"]) == {"10 Oak Rd": "1", "28 Hill St": "0.5"}
    assert schedule._read_schedule(b"", 501, "Ana\n1 Worker") is None
    assert schedule._read_schedule(b"", 501, "2 Workers")["workers"] == 2
    lines[1][3] = 2
    assert schedule._read_schedule(b"", 501, "2 Workers") is None


def test_crew_workbook_keeps_different_pay_rates_and_skips_only_reconciled_leave(monkeypatch):
    from costflow.integrations import approval_site_schedule as schedule

    hours = [
        ["Date", "Project", "Worker", "Hours"],
        ["2/2", "11 Main Ave", "Mia Ray", 4],
        ["2/2", "12 Main Ave", "Mia Ray", 4],
        ["2/3", "Sick Leave", "Mia Ray", None],
        ["2/2", "13 Main Ave", "Lin Chen Li", 8],
    ]
    payroll = [
        ["Workers", "Working Days", "Overtime", "Rate per day", "Total Amount"],
        ["Mia Ray", 1, 0, 150.01, 150.01],
        ["Li Lin Chen", 1, 0, 240, 240],
        [None, "Note: 1 day is equivalent to 8 hours.", None, None, None],
    ]
    monkeypatch.setattr(schedule, "_tables", lambda _: [hours, payroll])
    assert schedule._read_schedule(b"", 39001)["rows"] == [
        ("11 Main Ave", 7501), ("12 Main Ave", 7500), ("13 Main Ave", 24000)]
    assert schedule._read_schedule(b"", 39001, "1 Worker") is None
    assert schedule._read_schedule(b"", 39000) is None
    hours[1][-1] = 3
    assert schedule._read_schedule(b"", 39001) is None


def test_area_label_needs_matching_design_line_in_its_own_item():
    from costflow.services.source_flow_details import _item_project_evidence

    def matched(work):
        entry = {"project": "700 SF", "work_description": work}
        return [p.original_name for _, p in _item_project_evidence(entry, {}, PROJECTS, single_item=True)]

    assert matched("For record only\n700 SF ADU\nVanity mirror") == ["700 SF ADU"]
    assert not matched("Tile materials")
    assert not matched("850 SF ADU")


def test_approved_type_refines_one_trade_without_forcing_mixed_or_generic_work():
    from costflow.services.cost_code_utils import expense_control_code

    index = CostCodeIndex([CostCodeEntry("06-11-0000", "Framing"), CostCodeEntry("06-11-0010", "Framing Labor"),
                           CostCodeEntry("01-51-0013", "Temp Power"), CostCodeEntry("07-40-0000", "Roofing")])
    assert expense_control_code(["Labor", "Framing"], "Second draw", index) == "06-11-0010"
    assert expense_control_code(["Labor", "Material", "Framing"], "", index) == ""
    assert expense_control_code(["Roofing", "Framing"], "", index) == ""
    assert expense_control_code(["Finished Material"], "Store review", index) == ""
    assert expense_control_code([], "For Record Only (temp pole rental)\nN/A", index) == "01-51-0013"
    assert expense_control_code([], "Temp pole / toilet combo", index) == ""


def test_expense_recovery_keeps_retired_captions_with_their_own_amounts():
    row = dict(source(), sw_cost_code="009-0020 Interior Finishes Materials | 01-74-0023 | Final Cleaning")
    index = CostCodeIndex([CostCodeEntry("09-02-0020", "Interior Finishes Materials"),
                           CostCodeEntry("01-74-0012", "Final Cleaning")])
    result = adapt_source_transaction(row, project_resolver=PROJECTS, vendor_resolver=VENDORS, code_index=index)
    assert result.ready
    assert [(r.code, r.amount_minor) for r in result.details] == [
        ("09-02-0020", 2697069), ("01-74-0012", 45552)]


def test_native_priced_expenses_preserve_unlisted_selectors_and_balance_to_header():
    from costflow.cost_code_display import format_cost_code_display

    items = [{"source_item_id": str(i), "code": code, "amount": amount}
             for i, (code, amount) in enumerate([
                 ("99-12-010102 | Planning - Building Permit", "445"),
                 ("99-12-010103 Building Plan Check", "7231"),
                 ("99-12-020302 Fire Review", "790")])]
    before = deepcopy(items)
    result = adapt(dict(source(), amount="2780"), native_instance=True, structured_details=items)
    assert result.ready and items == before
    assert [(d.code, d.amount_minor, d.original_price_minor) for d in result.details] == [
        ("99-12-010102", 14613, 44500), ("99-12-010103", 237446, 723100), ("99-12-020302", 25941, 79000)]
    assert all(d.selected_code and d.price_basis == "proportional_original_item_prices" for d in result.details)
    first = result.details[0]
    assert format_cost_code_display(first.code, first.original_code_description).text == "99-12-010102 Planning - Building Permit"


def test_verified_credit_is_not_an_additional_charge_and_one_selector_takes_header():
    entries = [
        {"source_item_id": "a", "code": "08-50-0030", "amount": "2495.89"},
        {"source_item_id": "b", "code": "06-11-0030", "amount": "959.02", "work_description": "Credit Memo_CM0098"}]
    result = adapt(dict(source(), amount="1536.87"), native_instance=True, structured_details=entries)
    assert result.ready and [d.amount_minor for d in result.details] == [249589, -95902]
    single = adapt(dict(source(), amount="2595.89"), native_instance=True, structured_details=entries[:1])
    assert single.ready and single.details[0].amount_minor == 259589
    assert single.details[0].original_price_minor == 249589


def test_original_cost_evidence_is_item_local_even_when_header_mentions_a_different_trade():
    from costflow.cost_code import bundled_cost_codes

    row = dict(source(), desc_reason="Cabinet labor")
    items = [{"source_item_id": "b", "amount": "26970.69", "code": "NA",
              "work_description": "Purchase of window materials"},
             {"source_item_id": "a", "amount": "455.52", "work_description": "For record only"}]
    result = adapt_source_transaction(row, project_resolver=PROJECTS, vendor_resolver=VENDORS,
        native_instance=True, code_index=bundled_cost_codes(), structured_details=items)
    assert [(d.code, d.amount_minor) for d in result.details] == [("08-50-0020", 2697069), ("", 45552)]
    assert items[0]["code"] == "NA"


def test_native_expense_rejects_outside_code_and_uses_bound_parent_only():
    index = CostCodeIndex([CostCodeEntry("08-50-0000", "Window", level=2)])
    row = dict(source(), observed_expense_codes={"a": {"amount": "455.52", "code": "08-50-0000 Window"}})
    result = adapt_source_transaction(row, project_resolver=PROJECTS, vendor_resolver=VENDORS,
        native_instance=True, code_index=index, structured_details=[
            {"source_item_id": "b", "amount": "26970.69", "code": "01-41-0023 Fees"},
            {"source_item_id": "a", "amount": "455.52", "code": "NA"}])
    assert result.ready
    assert [(r.code, r.amount_minor) for r in result.details] == [("", 2697069), ("08-50-0000", 45552)]
    assert "item:0:source_code_outside_dictionary" in result.diagnostics


def test_labeled_unlisted_payment_requires_unchanged_source_description():
    label = "99-11-010108 Design - Architecture - Construction Administration"
    row = dict(source(), source_key="payment_lark", sw_cost_code="", desc_cost_code=label,
               raw_json={"流程描述COST CODE": label})
    items = [{"source_item_id": "a", "amount": row["amount"]}]
    result = adapt(row, native_instance=True, structured_details=items)
    assert result.ready and result.details[0].code == "99-11-010108"
    row["raw_json"] = {}
    assert not adapt(row, native_instance=True, structured_details=items).details[0].code
    assert "code" not in items[0]


def test_legal_matter_door_needs_one_directory_owner_and_cannot_be_a_case_number():
    from costflow.services.source_flow_details import _item_project_evidence

    def projects(text, resolver=PROJECTS):
        return [p.project_id for _, p in _item_project_evidence(
            {"work_description": text}, {}, resolver, single_item=True) if p.project_id]

    assert projects("Legal fee for 975 loan fraud case") == ["P1"]
    assert not projects("File 975 loan fraud case")
    shared = ProjectResolver(ProjectIndex([Project("P1", "975 Berry Ave"), Project("P2", "975 Oak St")]))
    assert not projects("975 potential fraud case", shared)


def test_catalogued_pair_precedes_repeated_door_in_work():
    from costflow.services.source_flow_details import _item_project_evidence

    resolver = ProjectResolver(ProjectIndex([
        Project("A", "101&103 Maple Ave, Salem, CA 95008"), Project("B", "103 Maple Ave, Salem, CA 95008"),
        Project("C", "110-120 S Oak Hills Dr, Salem, CA 95008")]))
    for text, owner in [("101 & 103 Maple Ave", "A"), ("101 & 103 Salem", "A"),
                        ("103 Maple Ave", "B"), ("110-120 S Oak", "C")]:
        found = _item_project_evidence({"project": text, "header_project": text, "work_description": text},
                                       {}, resolver, single_item=True)
        assert [p.project_id for _, p in found] == [owner]
    assert all(p.method != "catalog_pair" for p in resolver.field_projects("101 & 103 Oak Ave", project_field=True))


def test_qualified_locality_and_unique_unsuffixed_directory_street():
    projects = [Project("A", "81 Sunrise Vista, Newport, CA 92660"),
                Project("B", "50 Grove St, East Valley, CA 94043"),
                Project("C", "110 Main Rd, Sunnyvale, CA 94085")]
    resolver = ProjectResolver(ProjectIndex(projects, original_names=["91 W Cherry Ave"]))
    assert resolver.field_projects("81 Sunrise", project_field=True)[0].key == "A"
    assert resolver.field_projects("50 Grove St. East Valley, CA 94043", project_field=True)[0].key == "B"
    assert resolver.field_projects("91 W Cherry Sunnyvale", project_field=True)[0].key == "raw:91 W Cherry Ave"
    competing = ProjectResolver(ProjectIndex([*projects, Project("D", "81 Sunrise Hill, Irvine, CA 92660")]))
    assert not competing.field_projects("81 Sunrise", project_field=True)[0].project_id


def test_ticket_quantity_event_and_check_address_are_not_sites():
    from costflow.services.source_flow_details import _item_project_evidence

    entry = {"work_description": "2025 Annual Sponsor Luncheon, tickets (4 x $25)",
             "header_text": {"Memo": "Check payment details:\nExample\n975 Berry Ave"}}
    assert not _item_project_evidence(entry, {}, PROJECTS, single_item=True)
    assert not PROJECTS.field_projects("2025 Annual Sponsor Luncheon | 4 x", project_field=True)
    assert PROJECTS.field_projects("2025 Annual Dr", project_field=True)


def test_verified_contract_supplier_is_distinct_from_payment_recipient():
    row = source()
    row["payee"] = "Recipient Escrow Account"
    original = deepcopy(row)
    result = adapt(row, contract_supplier="Example Contractor")
    assert result.ready, result.reasons
    assert {item.supplier_key for item in result.details} == {"V1"}
    assert result.raw_source["payee"] == "Recipient Escrow Account"
    assert row == original == result.raw_source


@pytest.mark.parametrize("supplier", ["", "   ", {"value": "Example Contractor"}])
def test_invalid_explicit_supplier_does_not_fall_back_to_payee(supplier):
    result = adapt(source(), contract_supplier=supplier)
    assert result.ready is isinstance(supplier, str)
    assert all(not item.supplier_key for item in result.details)
    assert any("supplier_unresolved" in reason for reason in result.diagnostics)


def test_structured_lines_override_flat_arrays():
    row = source()
    entries = [
        {
            "source_item_id": "a",
            "project": "975 Berry Ave",
            "code": "06-11-0030 | Framing",
            "amount": "26970.69",
        },
        {
            "source_item_id": "b",
            "project": "100 Test Ave",
            "code": "08-50-0030 | Window",
            "amount": "455.52",
        },
    ]
    result = adapt(row, structured_details=entries)
    assert result.ready
    assert [r.project_id for r in result.details] == ["P1", "P2"]
    assert [r.amount_minor for r in result.details] == [2697069, 45552]
    assert result.raw_details == tuple(entries)


def test_observed_amount_precedes_percent_and_residual():
    row = source()
    row["amount"] = "10.01"
    entries = [
        {"source_item_id": "a", "project": "975 Berry Ave", "amount":"2.00", "allocation_percent":90},
        {"source_item_id": "b", "project": "100 Test Ave", "allocation_percent":"25%"},
        {"source_item_id": "c", "project": "975 Berry Ave"}]
    result = adapt(row, structured_details=entries)
    assert result.ready, result.reasons
    assert [r.amount_minor for r in result.details] == [200,250,551]
    assert result.raw_details == tuple(entries)


def test_mult_project_positional_real_amounts():
    row = source()
    row["sw_project_addr"] = "975 Berry Ave|100 Test Ave"
    result = adapt(row)
    assert result.ready
    assert [r.project_id for r in result.details] == ["P1", "P2"]
    assert [r.amount_minor for r in result.details] == [2697069, 45552]


def test_repeated_code_amounts_remain_separate():
    row = source()
    row["sw_cost_code"] = "06-11-0030 | Framing|06-11-0030 | Framing"
    result = adapt(row)
    assert result.ready
    assert len(result.details) == 2
    assert [r.amount_minor for r in result.details] == [2697069, 45552]


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("flow_split_amount", "26970.69|oops", "amount_missing_or_invalid"),
        ("flow_split_amount", "10|20", "detail_total_mismatch"),
        (
            "sw_project_addr",
            "975 Berry Ave|100 Test Ave|Other",
            "projects_amount_position_conflict",
        ),
    ],
)
def test_conflicts_remain_pending(field, value, reason):
    row = source()
    row[field] = value
    result = adapt(row)
    assert not result.ready
    assert any(reason in item for item in result.reasons)


def test_no_old_splits_as_input_and_no_invented_mean():
    row = source()
    row["flow_split_amount"] = ""
    row["split_rows"] = [{"split_amount": "9142.07"}] * 3
    result = adapt(row)
    assert result.ready, result.reasons
    assert [item.amount_minor for item in result.details] == [2742621]
    assert result.details[0].project_id == "P1"
    assert result.details[0].code == ""
    assert result.diagnostics == ("item:0:multiple_codes_without_item_amounts",)
    assert "Framing Works" in result.details[0].work_description
    assert "Window and Sliding" in result.details[0].work_description


def test_no_transaction_date_as_identity():
    row = source()
    row["source_key"] = "ramp"
    row["source_record_id"] = ""
    row["date"] = "2026-09-30"
    assert "source_identity_missing" in adapt(row).reasons


def test_source_item_ids_repeat_stably():
    assert adapt(source()).details == adapt(source()).details


def test_actual_flow_details_feed_shared_allocator_without_duplicate_amount():
    from costflow.services.contract_source_allocation import allocate_source_detail

    result = adapt(source())
    allocations = [
        allocation for detail in result.details for allocation in allocate_source_detail(detail, ())
    ]
    assert [item.amount_minor for item in allocations] == [2697069, 45552]
    assert sum(item.amount_minor for item in allocations) == result.total_minor


def test_wrong_code_flows_to_unique_single_contract_allocator():
    from costflow.services.contract_source_allocation import (
        ContractDetail,
        SourceContract,
        allocate_source_detail,
        assess_contract,
    )

    row = source()
    row.update(amount="100", flow_split_amount="", sw_cost_code="08-50-0030.5", desc_reason="")
    result = adapt(row)
    assert result.ready, result.reasons
    assert result.details[0].code == ""
    assert result.diagnostics == ("item:0:code_unrecognized",)
    contract = SourceContract(
        "C1",
        "table",
        "record",
        "V1",
        10000,
        True,
        ("P1",),
        ("06-11-0030",),
        (ContractDetail("L1", "P1", "06-11-0030", 10000, "source"),),
        True,
    )
    assessed = assess_contract(contract, frozenset(INDEX.by_code))
    allocations = allocate_source_detail(result.details[0], (assessed,))
    assert len(allocations) == 1
    assert allocations[0].contract_id == "C1"
    assert allocations[0].code == "06-11-0030"
    assert allocations[0].amount_minor == 10000
    assert result.raw_source["sw_cost_code"] == "08-50-0030.5"


def test_combined_door_source_cannot_charge_first_project():
    row = source()
    row.update(
        amount="100",
        flow_split_amount="",
        sw_cost_code="06-11-0030",
        desc_reason="",
        sw_project_addr="148 & 156 Crescent Ave.",
    )
    resolver = ProjectResolver(
        ProjectIndex([Project("S0247", "148 Crescent Ave"), Project("S0136", "156 Crescent Ave")])
    )
    result = adapt_source_transaction(
        row, project_resolver=resolver, vendor_resolver=VENDORS, code_index=INDEX
    )
    assert result.ready, result.reasons
    assert {r.project_id:r.amount_minor for r in result.details} == {"S0247":5000,"S0136":5000}


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("amount", ["50.01", "350.01"])
def test_known_project_total_with_multiple_scopes_reaches_contract_allocation(structured, amount):
    from costflow.schema import Record
    from costflow.services.contract_index import ContractIndex
    from costflow.services.contract_source_allocation import (
        ContractDetail,
        SourceContract,
        assess_contract,
        money_minor,
    )
    from costflow.split_engine import SplitEngine

    row = source()
    row.update(amount=amount, flow_split_amount="", desc_reason="First scope|Second scope")
    row["leaf_overrides_json"] = {"recognized_cost_code": "", "__amount_origin_v1": "manual"}
    row["is_user_modified"] = True
    original = deepcopy(row)
    entries = [{"source_item_id": "original-total", "project": row["sw_project_addr"],
                "code": row["sw_cost_code"], "work_description": row["desc_reason"], "amount": amount}]
    parsed = adapt(row, **({"structured_details": entries} if structured else {}))
    assert parsed.ready, parsed.reasons
    assert len(parsed.details) == 1 and parsed.details[0].amount_minor == money_minor(amount)
    assert parsed.details[0].code == ""
    assert parsed.diagnostics == ("item:0:multiple_codes_without_item_amounts",)
    assert row == original == parsed.raw_source
    if structured:
        assert parsed.raw_details == tuple(entries)
    contract = SourceContract("C1", "table", "record", "V1", 30000, True, ("P1",),
        ("06-11-0030", "08-50-0030"),
        (ContractDetail("L1", "P1", "06-11-0030", 10000, "source:1"),
         ContractDetail("L2", "P1", "08-50-0030", 20000, "source:2")), True)
    index = ContractIndex([])
    index.source_eligibilities = (assess_contract(contract, frozenset(INDEX.by_code)),)
    engine = SplitEngine(PROJECTS.index, INDEX)
    engine.set_contract_index(index)
    record = Record(1, 1, deepcopy(row), deepcopy(row))
    record.derived["source_flow_result"] = parsed
    rows = engine.auto_split(record)
    leaves = [item for item in rows if not any(other.parent_row_id == item.row_id for other in rows)]
    expected = [("06-11-0030", 5001)] if amount == "50.01" else [("06-11-0030",10000),("08-50-0030",25001)]
    assert [(item.recognized_cost_code, round(item.split_amount * 100)) for item in leaves] == expected
    assert sum(round(item.split_amount * 100) for item in leaves) == money_minor(amount)
    assert all(item.contract_allocation["contract_id"] == "C1" for item in leaves)
    assert all(item.contract_allocation["basis"].startswith("remaining_contract_amount:") for item in leaves)
    assert tuple(line.amount_minor for line in contract.details) == (10000, 20000)


def test_missing_contract_component_amounts_are_not_filled_from_known_flow_total():
    from costflow.services.contract_source_allocation import (
        ContractDetail,
        SourceContract,
        allocate_source_detail,
        assess_contract,
    )

    row = source()
    row["flow_split_amount"] = ""
    parsed = adapt(row)
    assert parsed.ready, parsed.reasons
    contract = SourceContract("C1", "table", "record", "V1", 30000, True, ("P1",),
        ("06-11-0030", "08-50-0030"),
        (ContractDetail("L1", "P1", "06-11-0030", None, "source:1"),
         ContractDetail("L2", "P1", "08-50-0030", None, "source:2")), True)
    assessment = assess_contract(contract, frozenset(INDEX.by_code))
    assert "detail_amount_missing_or_invalid" in assessment.reasons
    allocations = allocate_source_detail(parsed.details[0], (assessment,))
    assert len(allocations) == 1 and allocations[0].amount_minor == 2742621
    assert not allocations[0].contract_id and not allocations[0].assumed_average
    assert all(line.amount_minor is None for line in contract.details)


@pytest.mark.parametrize("project", ["975 Berry Ave", "345 Morse"])
def test_repeated_single_project_labels_do_not_require_item_amounts(project):
    row = source()
    row.update(flow_split_amount="", sw_project_addr=f"{project}|{project}")
    parsed = adapt(row)
    assert parsed.ready, parsed.reasons
    assert [(item.project_id, item.amount_minor) for item in parsed.details] == [
        ("P1" if project == "975 Berry Ave" else "raw:345 Morse", 2742621)]


@pytest.mark.parametrize("project", ["975 Berry Ave|100 Test Ave", "345 Morse|Other original name"])
def test_distinct_projects_without_item_amounts_share_once(project):
    row = source()
    row.update(flow_split_amount="", sw_project_addr=project)
    parsed = adapt(row)
    assert parsed.ready, parsed.reasons
    assert len({item.project_id for item in parsed.details}) == 2
    assert [item.amount_minor for item in parsed.details] == [1371311, 1371310]
    assert [item.code for item in parsed.details] == ["06-11-0030", "08-50-0030"]
    assert sum(item.amount_minor for item in parsed.details) == parsed.total_minor == 2742621


def test_ambiguous_codes_do_not_hide_real_source_nonconservation():
    row = source()
    row.update(flow_split_amount="20", amount="100")
    parsed = adapt(row)
    assert not parsed.ready and "detail_total_mismatch" in parsed.reasons
    assert [item.amount_minor for item in parsed.details] == [2000]
    assert parsed.total_minor == 10000


def test_known_project_amount_rows_survive_unknown_code_positions():
    row = source()
    row["sw_cost_code"] = "06-11-0030|08-50-0030|06-11-0030"
    row["sw_project_addr"] = "975 Berry Ave|100 Test Ave"
    original = deepcopy(row)
    parsed = adapt(row)
    assert parsed.ready, parsed.reasons
    assert [(item.project_id, item.amount_minor, item.code) for item in parsed.details] == [
        ("P1", 2697069, ""), ("P2", 45552, "")]
    assert len(parsed.diagnostics) == 2
    assert all("multiple_codes_without_item_amounts" in reason for reason in parsed.diagnostics)
    assert row == original == parsed.raw_source


def test_legacy_speed_original_form_retains_single_total_with_multiple_scopes():
    from costflow.integrations.source_flow_evidence import source_form_flow_result

    def rich(value):
        return [{"type": "text", "text": value}]

    row = {"source_key": "speed_lark", "source_record_id": "legacy-source", "request_no": "R1",
        "amount": "50.01", "raw_json": {"_original_form": {
            "schema": "costflow.original-form.v1", "source_identity": ["speed_lark", "legacy-source"],
            "unique_request_match": True, "source_id": "speed_2", "record": {
                "record_id": "rec1", "fields": {
                    "Request No.": rich("R1"), "Status": "Completed", "Amount": 50.01,
                    "Project": rich("975 Berry Ave"), "Payee's full name": rich("Example Contractor"),
                    "Cost Code": rich("06-11-0030|08-50-0030"),
                    "Details": rich("Details1|Details2"),
                    "Details-Work Schedule": rich("First work|Second work"),
                }}}}}
    original = deepcopy(row)
    parsed = source_form_flow_result(row, project_resolver=PROJECTS,
        vendor_resolver=VENDORS, code_index=INDEX)
    assert parsed.ready, parsed.reasons
    assert len(parsed.details) == 1
    detail = parsed.details[0]
    assert (detail.project_id, detail.supplier_key, detail.amount_minor, detail.code) == ("P1", "V1", 5001, "")
    assert detail.source_item_id == "speed_lark:legacy-source:original-total"
    assert detail.work_description == "First work|Second work"
    assert "item:0:multiple_codes_without_item_amounts" in parsed.diagnostics
    assert row == original == parsed.raw_source


@pytest.mark.parametrize("amount", ["50.01", "350.01"])
@pytest.mark.parametrize("missing_amounts", [None, "", " | "])
def test_modern_speed_known_total_without_item_amounts_reaches_allocator(amount, missing_amounts):
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from costflow.services.contract_source_allocation import (
        ContractDetail,
        SourceContract,
        allocate_source_detail,
        assess_contract,
        money_minor,
    )

    fields = {"Request No.": "R1", "Status": "Completed", "Confirm Total Amount": amount,
        "Project Name": "975 Berry Ave", "Vendor Name": "Example Contractor",
        "Payment Details": "Payment Details1|Payment Details2",
        "Payment Details-Hard Cost Cost Code": "06-11-0030|08-50-0030",
        "Payment Details-Reason for payment": "First work|Second work"}
    if missing_amounts is not None:
        fields["Payment Details-Amount"] = missing_amounts
    row = {"source_key": "speed_lark", "source_record_id": "modern-total", "request_no": "R1", "amount": amount,
        "leaf_overrides_json": {"recognized_cost_code": "", "__amount_origin_v1": "manual"},
        "raw_json": {"_original_form": {"schema": "costflow.original-form.v1", "source_id": "speed_3",
            "source_identity": ["speed_lark", "modern-total"], "unique_request_match": True,
            "record": {"record_id": "rec1", "fields": fields}}}}
    before = deepcopy(row)
    result = source_form_flow_result(row, project_resolver=PROJECTS, vendor_resolver=VENDORS, code_index=INDEX)
    assert result.ready, result.reasons
    assert len(result.details) == 1
    detail = result.details[0]
    assert (detail.project_id, detail.supplier_key, detail.amount_minor, detail.code) == ("P1", "V1", money_minor(amount), "")
    assert "First work" in detail.work_description and "Second work" in detail.work_description
    contract = SourceContract("C1", "table", "record", "V1", 30000, True, ("P1",),
        ("06-11-0030", "08-50-0030"),
        (ContractDetail("L1", "P1", "06-11-0030", 10000, "source:1"),
         ContractDetail("L2", "P1", "08-50-0030", 20000, "source:2")), True)
    allocations = allocate_source_detail(detail, (assess_contract(contract, frozenset(INDEX.by_code)),))
    expected = [5001] if amount == "50.01" else [10000, money_minor(amount)-10000]
    assert [item.amount_minor for item in allocations] == expected
    assert all(item.contract_id == "C1" for item in allocations)
    assert sum(item.amount_minor for item in allocations) == money_minor(amount)
    assert tuple(line.amount_minor for line in contract.details) == (10000, 20000)
    assert result.raw_source == row == before


@pytest.mark.parametrize("change,reason", [
    ({"Project Name": "975 Berry Ave|100 Test Ave"}, ""),
    ({"Confirm Total Amount": "99"}, "speed_source_total_changed"),
    ({"Confirm Total Amount": None}, "original_speed_requires_review"),
    ({"Payment Details-Amount": "100|"}, ""),
    ({"Payment Details-Amount": "0|0"}, "detail_total_mismatch"),
    ({"Payment Details-Amount": "bad|bad"}, "amount_missing_or_invalid"),
    ({"Payment Details-Amount": "100"}, "original_speed_requires_review"),
])
def test_modern_speed_missing_item_amount_fallback_keeps_real_conflicts_pending(change, reason):
    from costflow.integrations.source_flow_evidence import source_form_flow_result

    fields = {"Request No.": "R1", "Confirm Total Amount": "100", "Project Name": "975 Berry Ave",
        "Vendor Name": "Example Contractor", "Payment Details": "Payment Details1|Payment Details2",
        "Payment Details-Hard Cost Cost Code": "06-11-0030|08-50-0030", **change}
    row = {"source_key": "speed_lark", "source_record_id": "modern-total", "request_no": "R1", "amount": "100",
        "raw_json": {"_original_form": {"schema": "costflow.original-form.v1", "source_id": "speed_3",
            "source_identity": ["speed_lark", "modern-total"], "unique_request_match": True,
            "record": {"record_id": "rec1", "fields": fields}}}}
    before = deepcopy(row)
    result = source_form_flow_result(row, project_resolver=PROJECTS, vendor_resolver=VENDORS, code_index=INDEX)
    if reason:
        assert not result.ready and any(reason in value for value in result.reasons)
    else:
        assert result.ready, result.reasons
        assert [d.amount_minor for d in result.details] == ([10000, 0] if "Payment Details-Amount" in change else [5000, 5000])
    assert result.total_minor == 10000
    assert result.raw_source == row == before


def test_allocation_ambiguity_keeps_manual_leaf_and_markers():
    from costflow.schema import Record
    from costflow.services.contract_index import ContractIndex
    from costflow.split_engine import SplitEngine, SplitRow

    row = source()
    row["flow_split_amount"] = ""
    parsed = adapt(row)
    assert parsed.ready, parsed.reasons
    record = Record(1, 1, deepcopy(row), deepcopy(row))
    record.derived["source_flow_result"] = parsed
    manual = SplitRow("manual-leaf", 1, None, 0, 1, split_amount=1755.29,
        project_name="345 Morse", recognized_project_state="user", recognized_project_id="",
        recognized_cost_code="08-50-0030", recognized_cost_code_state="user",
        is_user_modified=True, warning_flags=["manual marker"])
    before = deepcopy(manual)
    record.derived["contract_manual_locks"] = {parsed.details[0].source_item_id: [manual.row_id]}
    engine = SplitEngine(PROJECTS.index, INDEX)
    engine.set_contract_index(ContractIndex([]))
    engine._install(1, [manual])
    result = engine.auto_split(record)
    assert result == [before]
    assert parsed.raw_source == row


def test_invalid_header_uses_only_its_own_detail_evidence_and_preserves_money():
    row = source()
    row.update(amount="100", sw_project_addr="Multiple Projects")
    entries = [
        {"source_item_id": "a", "project": "NA", "work_description": "Frame walls at 975 Berry Avenue", "amount": "60"},
        {"source_item_id": "b", "project": "payroll", "project_evidence": {"Remarks": "Job site: 1035 Walsh Ave"}, "amount": "30"},
        {"source_item_id": "c", "project": "NA", "work_description": "Vendor address: 975 Berry Ave", "amount": "10"},
    ]
    result = adapt(row, structured_details=entries)
    assert result.ready
    assert [(item.project_id, item.amount_minor) for item in result.details] == [
        ("P1", 6000), ("raw:1035 Walsh Ave", 3000), ("", 1000)]
    assert result.details[1].project_evidence == ("Remarks", "1035 Walsh Ave")
    assert result.raw_details == tuple(entries)


def test_one_amount_counts_each_distinct_site_once_and_retains_independent_lots():
    row = source()
    row.update(sw_project_addr="975 Berry Ave|975 Berry Avenue|100 Test Ave",
               amount="10.01", flow_split_amount="", desc_reason="", sw_cost_code="")
    result = adapt(row)
    assert result.ready
    assert len(result.details) == 2 and {d.project_id for d in result.details} == {"P1", "P2"}
    assert sorted(d.amount_minor for d in result.details) == [500, 501]
    details = [{"source_item_id": "a", "project": "125 Main St Lots 2 and 3", "amount": "10.01"}]
    result = adapt(row, structured_details=details)
    assert result.ready
    assert {d.project_id for d in result.details} == {"raw:125 Main St Lot 2", "raw:125 Main St Lot 3"}
    assert sum(d.amount_minor for d in result.details) == 1001


def test_directory_alias_and_undocumented_address_variants_are_order_independent():
    names = ["1035 WALSH", "1035 Walsh Avenue, Santa Clara, CA 95050", "1035 Walsh Ave"]
    for vocabulary in (names, list(reversed(names))):
        resolver = ProjectResolver(ProjectIndex([Project("S", "1116 Orchid Drive (1114 Orchid), Sunnyvale CA 94086")],
                                                original_names=vocabulary))
        for value in names:
            assert [r.key for r in resolver.field_projects(value, project_field=True)] == ["raw:1035 Walsh Ave"]
        assert [r.project_id for r in resolver.field_projects("Repairs at 1114 Orchid Dr", project_field=False)] == ["S"]
        for text in ("Invoice #1035", "NA", "$1,035", "Payroll - John Smith", "2026-09-15", "Vendor address: 1114 Orchid Dr"):
            assert not resolver.field_projects(text, project_field=True)


def test_short_work_order_address_does_not_adopt_the_job_as_a_street():
    names = ["173 Escuela Fix shower handle", "921 North Cedar Lot 3 replace the windows"]
    resolver = ProjectResolver(ProjectIndex([], original_names=names))
    for name, expected in zip(names, ("173 Escuela", "921 N Cedar Lot 3"), strict=True):
        for project_field in (True, False):
            assert [r.key for r in resolver.field_projects(name, project_field=project_field)] == ["raw:" + expected]
    assert not resolver.field_projects("Fix shower handle", project_field=False)
    assert not resolver.field_projects("Invoice 173 Fix shower handle", project_field=False)
    for caption in ("1 UNIT REMOVE ALL ROOF", "4 Extra Trusses and Engineering fix for Truss T2B Fee"):
        assert not resolver.field_projects(caption, project_field=True)
    assert [r.key for r in resolver.field_projects("144 Fix Mill Rd", project_field=True)] == ["raw:144 Fix Mill Rd"]


def test_uncatalogued_city_hint_needs_location_evidence():
    names = ["950 Cedar Ln, Fremont CA", "950 Cedar Lane, Fremont, CA 94536",
             "950 Cedar Ln, etc", "950 Cedar Lane, Main", "1 Side"]
    resolver = ProjectResolver(ProjectIndex([Project("D", "1 Other Ave, Fremont, CA 94536")],
                                             original_names=names))
    for name in names[:-1]:
        assert [p.key for p in resolver.field_projects(name, project_field=True)] == ["raw:950 Cedar Ln"]
    rows = resolver.field_projects("Print 1 Side for 950 Cedar Ln", project_field=False)
    assert [p.key for p in rows] == ["raw:950 Cedar Ln"]

def test_derived_address_hint_does_not_promote_receipt_numbers_or_standalone_digits():
    resolver = ProjectResolver(ProjectIndex(
        [Project("P25", "25 Cedar St"), Project("P14", "14 Oak Rd")],
        original_names=["7490 Rcpt"],
    ))
    row = {**source(), "sw_project_addr": "", "desc_reason": "",
           "desc_project_addr": "1 Tue Digital Marketing | 7490 rcpt | 25", "amount": "1600"}
    entries = [{"source_item_id": "item", "amount": "1600", "work_description": "Marketing invoice, Visa 7490 rcpt"}]
    def resolve():
        result = adapt_source_transaction(row, structured_details=entries, project_resolver=resolver,
                                          vendor_resolver=VENDORS, code_index=INDEX)
        assert result.ready, result.reasons
        return [(d.project_id, d.amount_minor) for d in result.details]
    assert resolve() == [("", 160000)]
    row["desc_project_addr"] += " | 14 Oak Road"
    assert resolve() == [("P14", 160000)]
    row.update(desc_project_addr="25")
    entries[0]["work_description"] = "Unclogging the sink for 25 office."
    assert resolve() == [("P25", 160000)]
    entries[0]["work_description"] = "Reimbursement at 25 percent"
    assert resolve() == [("", 160000)]
    row.update(desc_project_addr="", desc_project="25")
    assert resolve() == [("P25", 160000)]


def test_unregistered_and_empty_leaf_display_uses_the_authoritative_detail_name():
    from costflow.services.runtime_presentation import flow_display_aliases
    common = {"row_kind": "detail", "is_leaf": True, "level": 1, "project_name": "Multiple Projects",
              "recognized_project_state": "unmatched", "recognized_project_name": ""}
    for split, expected in (("1035 Walsh Ave", ""), ("", "")):
        assert flow_display_aliases({**common, "split_project_name": split})["recognized_project_name"] == expected
    assert flow_display_aliases({**common, "recognized_project_name": "1035 Walsh Ave"})["recognized_project_name"] == "1035 Walsh Ave"
    assert flow_display_aliases({**common, "split_project_name": "Old Street",
                                 "recognized_project_state": "manual_override"})["recognized_project_name"] == ""

def test_salary_rate_first_schedule_requires_complete_balanced_daily_entries():
    from costflow.services.source_flow_details import _explicit_daily_items

    entry = {"source_item_id": "native:1", "project": "Salary", "amount": "625",
             "work_description": "Salary $250/day x 2.5 Days\n1 Day at 975 Berry Ave\n1.5 days at 100 Test Ave"}
    result = _explicit_daily_items([entry], 62500, PROJECTS)
    assert [(r["project"], r["amount"]) for r in result] == [
        ("975 Berry Ave", "250"), ("100 Test Ave", "375.0")]
    for text in ("1 hour at 100 Test Ave", "1.5 days at unknown", "2 days at 100 Test Ave"):
        invalid = {**entry, "work_description": entry["work_description"].replace("1.5 days at 100 Test Ave", text)}
        assert _explicit_daily_items([invalid], 62500, PROJECTS) == [invalid]
