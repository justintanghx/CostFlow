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
    assert not result.ready
    assert "multiple_items_without_real_amounts" in result.reasons
    assert all(item.amount_minor != 914207 for item in result.details)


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
    assert not result.ready
    assert not result.details[0].project_id
    assert "item:0:multiple_projects_without_item_amounts" in result.reasons
