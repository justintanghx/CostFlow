import pytest

from costflow.cost_code import CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.services.contract_index import ContractIndex
from costflow.services.contract_source_allocation import (
    ContractDetail,
    ContractEligibility,
    FlowDetail,
    SourceContract,
)
from costflow.services.source_flow_details import SourceFlowResult
from costflow.split_engine import SplitEngine
from tests.source_contract_financial_fixtures import persisted_source
from tests.test_contract_source_allocation import SCOPE_CONFLICT_CASES


def mixed_co_case(index):
    import json
    from pathlib import Path

    return json.loads((Path(__file__).parent / "fixtures/mixed_co_original_source.json").read_text(
        encoding="utf8"))["cases"][index]



def kirk_source_case():
    """Minimized five original item texts from request 202609180071 readback."""

    from costflow.services.contract_source_records import source_contract_id

    source = mixed_co_case(0)["source"]
    amounts = ("16200", "2250", "18810", "12864.16", "46575")
    work = ("Flowrite Inc.\nExcavate next to existing Carport", "Storm Drain - Traffic Control",
            "Storm Drain - Manhole", 'Storm Drain 15" RCP', 'Storm Drain - 12" HDPE')
    invoice = ("16,200.00", "2,250.00", "18,810.00", "12,864.159", "46,575")
    descriptions = [f"{title}\nContract Amount: $261,820.00\nCO Contract Amount: $44,514.49\n"
                    f"Invoice Amount: ${paid}\nInvoice Number: 26-0909" for title, paid in zip(work, invoice, strict=True)]
    source.update(record_key="speed_lark:request:202609180071", source_record_id="7144436442577564052",
        request_no="202609180071", amount="96699.16", payee="FLOWRITE INC.")
    original = source["raw_json"]["_original_form"]
    original["source_identity"] = ["speed_lark", source["source_record_id"]]
    fields = original["record"]["fields"]
    fields.update({"Request No.": source["request_no"], "Vendor Name": source["payee"],
        "Project Name": [{"text": "|".join(["125 Kirk Ave."] * 5), "type": "text"}],
        "Payment Details": [{"text": "|".join(f"Payment Details{i}" for i in range(1, 6)), "type": "text"}],
        "Confirm Total Amount": 96699.16,
        "Payment Details-Amount": [{"text": "|".join(amounts), "type": "text"}],
        "Payment Details-Reason for payment": [{"text": "|".join(descriptions), "type": "text"}],
        "Payment Details-Hard Cost Cost Code": [{"text": "|".join([""] * 5), "type": "text"}]})
    identity = ["tenant", "international", "base", "table", "kirk-existing-agreement"]
    cid = source_contract_id(identity)
    contract = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "VEN-0885", 26415000, True,
        ("raw:125 Kirk Ave.",), ("32-00-0000",),
        (ContractDetail("kirk-line", "raw:125 Kirk Ave.", "32-00-0000", 26415000, "source_single_project_single_code"),),
        True, scope="Off Site Improvements | On Site Improvements")
    packet = {"schema": "costflow.source-contract.v1", "source_identity": identity,
        "source_contract": persisted_source(contract), "pending_reasons": []}
    return source, contract, packet


def replay_kirk_source():
    from business_api.flow_leaf_projection import _automatic_projection_rows
    from costflow.cost_code import CostCodeEntry
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from costflow.project_map import ProjectResolver, Vendor, VendorIndex, VendorResolver
    from costflow.services.contract_source_allocation import assess_contract

    source, contract, packet = kirk_source_case()
    projects = ProjectIndex([])
    codes = CostCodeIndex([CostCodeEntry("32-00-0000", "Exterior Improvements")])
    parsed = source_form_flow_result(source, project_resolver=ProjectResolver(projects),
        vendor_resolver=VendorResolver(VendorIndex([Vendor("VEN-0885", "FLOWRITE INC.")])), code_index=codes)
    assert parsed.ready, parsed.reasons
    ci = ContractIndex([])
    ci.source_eligibilities = (assess_contract(contract, frozenset(codes.by_code)),)
    assert ci.source_eligibilities[0].eligible
    engine = SplitEngine(projects, codes)
    engine.set_contract_index(ci)
    record = Record(int(source["source_record_id"]), 1, {"amount": source["amount"]}, {"amount": source["amount"]})
    record.derived["source_flow_result"] = parsed
    rows = _automatic_projection_rows(source, engine.auto_split(record), output_revision=1, project_identities={})
    return source, contract, packet, parsed, rows


def test_kirk_five_invoice_summaries_do_not_identify_every_item_as_change_order():
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts

    source, contract, packet, parsed, rows = replay_kirk_source()
    leaves = [row for row in rows if row.is_leaf]
    assert len(leaves) == 5 and parsed.total_minor == 9669916
    assert sum(round(row.split_amount * 100) for row in leaves) == 9669916
    assert all(row.recognized_cost_code == "32-00-0000" for row in leaves)
    assert all(row.contract_allocation["contract_id"] == contract.contract_id for row in leaves)
    assert all("invoice_relation_state" not in row.contract_allocation["source_work"] for row in leaves)
    assert all(not row.recognized_project_id and row.project_name == "125 Kirk Ave." for row in leaves)
    ledger = LedgerContract(contract.contract_id, source_packet=packet, **_physical(contract))
    keys = [LeafKey(row.row_id, row.recognized_cost_code, amount=row.split_amount,
        project_id="raw:125 Kirk Ave.", vendor_id="VEN-0885", contract_allocation=row.contract_allocation) for row in leaves]
    result = match_contracts(keys, [ledger], cost_code_dictionary={"32-00-0000"})
    assert len(result.contracts_by_row) == 5 and not result.uncontracted_by_code
    assert contract.total_minor == 26415000 and source["amount"] == "96699.16"


def replay_mixed_co_case(case):
    from business_api.flow_leaf_projection import _automatic_projection_rows
    from costflow.cost_code import CostCodeEntry
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from costflow.project_map import ProjectResolver, Vendor, VendorIndex, VendorResolver
    from costflow.services.contract_source_records import assess_source_contract_packet

    source, contract = case["source"], case["contract"]
    projects = ProjectIndex([Project(case["project_id"], case["project_name"])])
    codes = CostCodeIndex([CostCodeEntry("09-29-0030", "Sheetrock"), CostCodeEntry("09-29-0000", "Drywall")])
    parsed = source_form_flow_result(source, project_resolver=ProjectResolver(projects),
        vendor_resolver=VendorResolver(VendorIndex([Vendor("VEN-0122", "Lams Drywall")])), code_index=codes)
    assert parsed.ready, parsed.reasons
    assessment = assess_source_contract_packet(contract["contract_raw_json"]["_source_contract"],
        contract_id=contract["contract_id"], dictionary=codes.by_code)
    assert assessment.eligible, assessment.reasons
    engine = SplitEngine(projects, codes)
    ci = ContractIndex([])
    ci.source_eligibilities = (assessment,)
    engine.set_contract_index(ci)
    record = Record(int(source["source_record_id"]), 1, {"amount": source["amount"]}, {"amount": source["amount"]})
    record.derived["source_flow_result"] = parsed
    rows = _automatic_projection_rows(source, engine.auto_split(record), output_revision=1, project_identities={})
    return parsed, assessment, rows


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("code_scope", ["captured", "unknown", "different_codes"])
def test_mixed_co_original_components_keep_base_and_change_separate(index, code_scope):
    import json
    from copy import deepcopy
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts

    case = mixed_co_case(index)
    if code_scope != "captured":
        code = "99-99-9999|99-99-9999" if code_scope == "unknown" else "09-29-0000|09-29-0030"
        case["source"]["raw_json"]["_original_form"]["record"]["fields"]["Payment Details-Hard Cost Cost Code"][0]["text"] = code
    saved = deepcopy(case)
    parsed, assessment, rows = replay_mixed_co_case(case)
    leaves = [row for row in rows if row.is_leaf]
    assert len(leaves) == 2
    base, change = sorted(leaves, key=lambda row: row.sort_order)
    assert base.split_amount * 100 == case["base_minor"]
    assert base.contract_allocation["code"] == "09-29-0000"
    assert base.recognized_cost_code == ("09-29-0030" if code_scope == "captured" else "09-29-0000")
    if code_scope == "captured":
        assert base.contract_allocation["source_work"]["expense_code"] == "09-29-0030"
    assert base.contract_allocation["contract_id"] == case["contract"]["contract_id"]
    assert not base.warning_flags
    assert change.split_amount * 100 == case["co_minor"]
    assert change.recognized_cost_code == ("" if code_scope == "unknown" else "09-29-0030")
    assert change.contract_allocation["basis"] == "source_contract_change_order_conflict"
    assert not change.contract_allocation["contract_id"]
    assert sum(int(row.split_amount * 100) for row in leaves) == parsed.total_minor
    contract = LedgerContract(assessment.contract.contract_id,
        source_packet=case["contract"]["contract_raw_json"]["_source_contract"], **_physical(assessment.contract))
    for row in leaves:
        # JSON round-trip is the persisted metadata shape, including tuple/list conversion.
        metadata = json.loads(json.dumps(asdict(row)))["contract_allocation"]
        leaf = LeafKey(row.row_id, row.recognized_cost_code, amount=row.split_amount,
            project_id=case["project_id"], vendor_id="VEN-0122", contract_allocation=metadata)
        matched = match_contracts([leaf], [contract], cost_code_dictionary={"09-29-0000", "09-29-0030"})
        assert matched.allocations_by_row[row.row_id][0].contract_id == metadata["contract_id"]
        assert metadata["source_work"]["description"] == parsed.details[row.sort_order - 1].work_description
    assert case == saved


@pytest.mark.parametrize("damage", ["single_item", "invoice_mismatch", "duplicate_co", "repeated_same_co", "invalid_co", "equal_amounts", "different_scope"])
def test_mixed_co_relation_is_not_guessed_from_leaf_amount(damage):
    from costflow.services.contract_source_allocation import allocate_source_detail

    case = mixed_co_case(0)
    source = case["source"]
    fields = source["raw_json"]["_original_form"]["record"]["fields"]
    reason = fields["Payment Details-Reason for payment"][0]["text"]
    if damage == "single_item":
        fields["Payment Details"][0]["text"] = "Payment Details1"
        fields["Payment Details-Amount"][0]["text"] = "19350"
        fields["Payment Details-Reason for payment"][0]["text"] = reason.split("|")[0]
    elif damage == "invoice_mismatch":
        fields["Payment Details-Reason for payment"][0]["text"] = reason.replace("19,350.00", "19,351.00")
    elif damage in {"duplicate_co", "repeated_same_co", "invalid_co"}:
        other = "851.00" if damage == "duplicate_co" else "850.00" if damage == "repeated_same_co" else "1" * 80
        fields["Payment Details-Reason for payment"][0]["text"] = reason.replace(
            "Change Order Amount: $850.00", f"Change Order Amount: $850.00\nChange Order Amount: ${other}")
    elif damage == "equal_amounts":
        source["amount"] = "1700"
        fields["Confirm Total Amount"] = 1700
        fields["Payment Details-Amount"][0]["text"] = "850|850"
        fields["Payment Details-Reason for payment"][0]["text"] = reason.replace("19,350.00", "1,700.00")
    else:
        fields["Project Name"][0]["text"] = "1151 Hazel Ave|Other Original Project"
    parsed, assessment, _ = replay_mixed_co_case(case)
    if damage in {"invoice_mismatch", "repeated_same_co"}:
        assert all(item.invoice_components for item in parsed.details)
        allocations = [allocate_source_detail(item, (assessment,))[0] for item in parsed.details]
        assert allocations[0].contract_id == assessment.contract.contract_id
        assert not allocations[1].contract_id
        return
    assert not any(item.invoice_components for item in parsed.details)
    allocations = [allocate_source_detail(item, (assessment,))[0] for item in parsed.details]
    if damage == "single_item":
        # One conserved original amount plus summary totals does not prove a lost CO item.
        assert allocations[0].contract_id == assessment.contract.contract_id
        assert allocations[0].amount_minor == 1935000
    elif damage == "different_scope":
        assert allocations[0].contract_id == assessment.contract.contract_id
        assert not allocations[1].contract_id  # Never borrow a contract across projects.
    else:
        assert all(not row.contract_id for row in allocations)
        assert all(item.invoice_relation_state == "mixed_unresolved" for item in parsed.details)


@pytest.mark.parametrize("field,value", [("recognized_project_id", "other-project"),
    ("recognized_cost_code", "09-29-0010"), ("split_amount", 123.45)])
def test_mixed_co_reprojection_preserves_manual_three_fields(monkeypatch, field, value):
    from copy import deepcopy
    from dataclasses import replace

    from business_api.flow_leaf_projection import _merge_manual_projection_rows

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    _, _, rows = replay_mixed_co_case(mixed_co_case(0))
    base = next(row for row in rows if row.is_leaf and row.sort_order == 1)
    updates = {field: value, "is_user_modified": True, "historical_contract_reset": True}
    if field == "recognized_project_id":
        updates["recognized_project_state"] = "user"
    elif field == "recognized_cost_code":
        updates["recognized_cost_code_state"] = "user"
    else:
        updates["amount_origin"] = "manual"
    manual = [replace(row, **updates) if row.row_id == base.row_id else row for row in rows]
    saved = deepcopy(manual)
    output = _merge_manual_projection_rows(rows, manual, source_bound=True)
    actual = next(row for row in output if row.row_id == base.row_id)
    assert getattr(actual, field) == value
    assert not actual.contract_allocation  # Do not retain attribution to the replaced scope.
    assert [row for row in output if row.row_id != base.row_id] == [
        row for row in rows if row.row_id != base.row_id]
    assert manual == saved


def test_mixed_co_persisted_relation_is_identity_bound_and_used_by_normal_sync():
    from copy import deepcopy

    from business_api.flow_leaf_projection import automatic_leaf_allocation
    from costflow.services.contract_matching import LeafKey
    from costflow.services.contract_source_allocation import _source_contract_conflict

    parsed, assessment, rows = replay_mixed_co_case(mixed_co_case(0))
    base = next(row for row in rows if row.is_leaf and row.sort_order == 1)
    metadata = deepcopy(base.contract_allocation)
    metadata.update(contract_id="", code="09-29-0030", contract_line_ids=[])
    leaf = LeafKey(base.row_id, "09-29-0030", amount=base.split_amount,
        project_id=base.recognized_project_id, vendor_id="VEN-0122", contract_allocation=metadata)
    assert automatic_leaf_allocation(leaf, (assessment,))["code"] == "09-29-0000"
    work = metadata["source_work"]
    components = work.pop("invoice_components")
    assert automatic_leaf_allocation(leaf, (assessment,)) is None
    for identity, relation in ((parsed.details[1].source_item_id, components), ("other", components),
                               (parsed.details[0].source_item_id, [components[0], components[0]])):
        assert _source_contract_conflict(work["description"], (assessment.contract,),
            source_item_id=identity, invoice_components=relation,
            invoice_relation_state="bound") == "source_contract_change_order_conflict"


@pytest.mark.parametrize("amount,total,scope,work,reason", SCOPE_CONFLICT_CASES)
def test_original_speed_form_allocation_reaches_split_and_manual_overlay(amount, total, scope, work, reason):
    from copy import deepcopy
    from dataclasses import replace

    from business_api.flow_leaf_projection import (
        _automatic_projection_rows,
        _merge_manual_projection_rows,
    )
    from costflow.cost_code import CostCodeEntry
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from costflow.project_map import ProjectResolver, Vendor, VendorIndex, VendorResolver

    projects = ProjectIndex([Project("P1", "975 Berry Ave")])
    codes = CostCodeIndex([CostCodeEntry("03-31-0030", "Foundation"), CostCodeEntry("03-00-0000", "Foundation")])
    def rich(value):
        return [{"text": value, "type": "text"}]
    source = {"source_key": "speed_lark", "record_key": "speed_lark:request:R1",
        "source_record_id": "1", "request_no": "R1", "amount": str(amount / 100),
        "raw_json": {"_original_form": {"schema": "costflow.original-form.v1",
            "source_identity": ["speed_lark", "1"], "unique_request_match": True,
            "source_id": "speed_3", "record": {"record_id": "rec1", "fields": {
                "Request No.": rich("R1"), "Status": "Approved", "Vendor Name": rich("Example Contractor"),
                "Project Name": rich("975 Berry Ave"), "Confirm Total Amount": amount / 100,
                "Payment Details": rich("Payment Details1"), "Payment Details-Amount": rich(str(amount / 100)),
                "Payment Details-Hard Cost Cost Code": rich("03-31-0030 Foundation"),
                "Payment Details-Reason for payment": rich(work)}}}}}
    saved = deepcopy(source)
    parsed = source_form_flow_result(source, project_resolver=ProjectResolver(projects),
        vendor_resolver=VendorResolver(VendorIndex([Vendor("V1", "Example Contractor")])), code_index=codes)
    assert parsed.ready, parsed.reasons
    assert parsed.details[0].work_description == work and source == saved
    engine = SplitEngine(projects, codes)
    ci = ContractIndex([])
    ci.source_eligibilities = (ContractEligibility(SourceContract("c1", "table", "rec-contract", "V1",
        total, True, ("P1",), ("03-00-0000",),
        (ContractDetail("line", "P1", "03-00-0000", total, "source"),), True, scope=scope), ()),)
    engine.set_contract_index(ci)
    record = Record(1, 1, {"amount": str(amount / 100)}, {"amount": str(amount / 100)})
    record.derived["source_flow_result"] = parsed
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == amount / 100
    assert not rows[0].warning_flags and rows[0].contract_allocation["contract_id"] == "c1"
    assert rows[0].contract_allocation["source_work"] == {
        "source_item_id": parsed.details[0].source_item_id, "description": work, "expense_code": "03-31-0030"}
    assert rows[0].recognized_cost_code == "03-31-0030"
    assert rows[0].contract_allocation["code"] == "03-00-0000"
    automatic = _automatic_projection_rows(source, rows, output_revision=2, project_identities={})[0]
    manual = replace(automatic, recognized_project_state="user", recognized_cost_code="03-00-0000",
        recognized_cost_code_state="user", is_user_modified=True, historical_contract_reset=True,
        contract_allocation={}, warning_flags=())
    output = _merge_manual_projection_rows([automatic], [manual], source_bound=True)[0]
    assert output.split_amount == manual.split_amount and output.recognized_project_id == manual.recognized_project_id
    assert output.recognized_cost_code == "03-00-0000"
    assert not output.contract_allocation and source == saved
    same = replace(manual, recognized_cost_code="03-31-0030")
    retained = _merge_manual_projection_rows([automatic], [same], source_bound=True)[0]
    assert retained.contract_allocation["contract_id"] == "c1" and source == saved


def test_conflict_remains_uncontracted_in_facts_and_explicit_manual_choice_is_preserved():
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import allocate_source_detail
    from costflow.services.contract_source_records import source_contract_id

    identity = ["tenant", "international", "base", "table", "review-base"]
    cid = source_contract_id(identity)
    source = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "V1", 4600000, True,
        ("P1",), ("07-40-0000",), (ContractDetail("line", "P1", "07-40-0000", 4600000, "source"),),
        True, scope="Roofing")
    packet = {"schema": "costflow.source-contract.v1", "source_identity": identity,
        "source_contract": persisted_source(source), "pending_reasons": []}
    contract = LedgerContract(cid, source_packet=packet, **_physical(source))
    work = "Roofing Works\nChange Order: Downspout Damage Repair\nCO Contract Amount: $807.75"
    detail = FlowDetail("original", "P1", "V1", 80775, "07-40-0000", work)
    allocation = allocate_source_detail(detail, (ContractEligibility(source, ()),))[0]
    leaf = LeafKey("row", detail.code, amount=807.75, project_id="P1", vendor_id="V1", detail=work)
    for metadata in ({}, {**asdict(allocation), "supplier_key": "V1"}):
        leaf.contract_allocation = metadata
        result = match_contracts([leaf], [contract], cost_code_dictionary={detail.code})
        assert not result.contracts_by_row
        assert result.uncontracted_by_code == {detail.code: 807.75}
        assert result.allocations_by_row["row"][0].basis == "source_contract_change_order_conflict"
    manual = match_contracts([leaf], [contract], {"row": [cid]}, cost_code_dictionary={detail.code})
    assert manual.contracts_by_row["row"]["contract_id"] == cid


@pytest.mark.parametrize("amount,total,scope,work,reason", SCOPE_CONFLICT_CASES)
@pytest.mark.parametrize("item_bound", [False, True])
def test_persisted_base_allocation_is_not_vetoed_by_invoice_text(amount, total, scope, work, reason, item_bound):
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import FlowAllocation
    from costflow.services.contract_source_records import source_contract_id

    identity = ["tenant", "international", "base", "table", "old-success"]
    cid = source_contract_id(identity)
    code = "03-00-0000"
    source = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "V1", total, True,
        ("P1",), (code,), (ContractDetail("line", "P1", code, total, "source"),), True, scope=scope)
    contract = LedgerContract(cid, source_packet={"schema": "costflow.source-contract.v1",
        "source_identity": identity, "source_contract": persisted_source(source), "pending_reasons": []}, **_physical(source))
    allocation = asdict(FlowAllocation("speed_lark:1:0", "P1", code, amount, cid, ("line",), "original_work_description"))
    if item_bound:
        allocation["source_work"] = {"source_item_id": "speed_lark:1:0", "description": work}
    # The three cached persisted requests have empty desc_details and these
    # complete desc_reason values; authority_jobs uses this exact concatenation.
    leaf = LeafKey("row", code, amount=amount / 100, project_id="P1", vendor_id="V1",
        detail=" ".join(("", work)), contract_allocation=allocation)
    result = match_contracts([leaf], [contract], cost_code_dictionary={code})
    assert result.contracts_by_row["row"]["contract_id"] == cid
    assert not result.ambiguous_row_ids and not result.uncontracted_by_code


def test_item_bound_work_does_not_borrow_sibling_change_order_or_stale_warning():
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import FlowAllocation
    from costflow.services.contract_source_records import source_contract_id

    identity = ["tenant", "international", "base", "table", "valid-progress"]
    cid = source_contract_id(identity)
    code = "07-40-0000"
    source = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "V1", 4600000, True,
        ("P1",), (code,), (ContractDetail("line", "P1", code, 4600000, "source"),), True, scope="Roofing")
    contract = LedgerContract(cid, source_packet={"schema": "costflow.source-contract.v1",
        "source_identity": identity, "source_contract": persisted_source(source), "pending_reasons": []}, **_physical(source))
    allocation = asdict(FlowAllocation("source:one", "P1", code, 460000, cid, ("line",), "original_work_description"))
    allocation["source_work"] = {"source_item_id": "source:one",
        "description": "Roofing Works\nContract Amount: $46,000.00"}
    leaf = LeafKey("row", code, amount=4600, project_id="P1", vendor_id="V1",
        detail="Other item: Change Order: Downspout Damage Repair", contract_allocation=allocation)
    def match(overrides=None):
        return match_contracts([leaf], [contract], overrides, cost_code_dictionary={code})
    assert match().contracts_by_row["row"]["contract_id"] == cid
    allocation["source_work"]["source_item_id"] = "source:other"
    assert not match().contracts_by_row
    allocation["source_work"]["source_item_id"] = "source:one"
    leaf.warning_flags = ("source_contract_change_order_conflict",)
    assert match().contracts_by_row["row"]["contract_id"] == cid
    assert match({"row": [cid]}).contracts_by_row["row"]["contract_id"] == cid
    assert match({"row": []}).uncontracted_by_code == {code: 4600}


def _physical(source):
    return {"amount": source.total_minor / 100, "project_id": source.projects[0],
        "vendor_id": source.supplier_key,
        "physical_lines": [{"line_id": d.line_id, "line_project_id": d.project_id,
            "scope_cost_code": d.code, "split_amount": d.amount_minor / 100} for d in source.details]}



def included_change_contract(*, same_code=False):

    from costflow.services.contract_matching import LedgerContract
    from costflow.services.contract_source_records import source_contract_id

    identity = ["tenant", "international", "base", "table", "included-change"]
    cid = source_contract_id(identity)
    change_code = "06-11-0030" if same_code else "08-50-0030"
    source = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "V1", 11000, True,
        ("P1",), ("06-11-0030", change_code),
        (ContractDetail("base", "P1", "06-11-0030", 10000, "source.base", "Base frame installation"),
         ContractDetail("change", "P1", change_code, 1000, "source.change", "Extra window")), True, scope="Framing")
    packet = {"schema": "costflow.source-contract.v1", "source_identity": identity,
              "source_contract": persisted_source(source), "pending_reasons": []}
    return source, LedgerContract(cid, source_packet=packet, **_physical(source))


@pytest.mark.parametrize("same_code", [False, True])
def test_included_change_detail_survives_split_and_persisted_matcher(same_code):
    from costflow.services.contract_matching import LeafKey, match_contracts
    from costflow.services.contract_source_allocation import assess_contract

    source, ledger = included_change_contract(same_code=same_code)
    codes = frozenset(source.codes)
    assessment = assess_contract(source, codes)
    assert assessment.eligible
    engine = SplitEngine(ProjectIndex([Project("P1", "975 Berry Ave")]), CostCodeIndex([]))
    ci = ContractIndex([])
    ci.source_eligibilities = (assessment,)
    engine.set_contract_index(ci)
    record = Record(1, 1, {"amount": "110"}, {"amount": "110"})
    work = "Framing\nExtra window\nCO Contract Amount: $10.00"
    record.derived["source_flow_result"] = SourceFlowResult(("speed", "r1"), 11000,
        (FlowDetail("base-item", "P1", "V1", 10000, source.codes[0], "Base frame installation"),
         FlowDetail("change-item", "P1", "V1", 1000, source.codes[1], work)), (), {}, ())
    leaves = [row for row in engine.auto_split(record) if row.level == 3]
    assert len(leaves) == 2 and sum(row.split_amount for row in leaves) == 110
    assert {row.contract_allocation["contract_id"] for row in leaves} == {source.contract_id}
    assert {tuple(row.contract_allocation["contract_line_ids"]) for row in leaves} == {("base",), ("change",)}
    keys = [LeafKey(row.row_id, row.recognized_cost_code, amount=row.split_amount,
        project_id="P1", vendor_id="V1", contract_allocation=row.contract_allocation) for row in leaves]
    result = match_contracts(keys, [ledger], cost_code_dictionary=codes)
    assert len(result.contracts_by_row) == 2 and not result.uncontracted_by_code
    assert not result.ambiguous_row_ids
    assert sum(result.incurred_by_code.values()) == 110


def test_auto_split_source_terminal_preserves_multiple_contracts_and_money():
    engine = SplitEngine(ProjectIndex([Project("P1", "975 Berry Ave")]), CostCodeIndex([]))
    ci = ContractIndex([])
    ci.source_eligibilities = tuple(ContractEligibility(SourceContract(
        str(i), 'table', str(i), 'V1', 10000, True, ('P1',), ('06-11-0030',),
        (ContractDetail(str(i), 'P1', '06-11-0030', 10000, 'source'),), True), ()) for i in range(2))
    engine.set_contract_index(ci)
    record = Record(1, 1, {'amount': '101.01', 'payee': 'unchanged'}, {'amount': '101.01'})
    record.derived['source_flow_result'] = SourceFlowResult(('speed', 'r1'), 10101,
        (FlowDetail('original-item', 'P1', 'V1', 10101, '06-11-0030'),), (), {}, ())
    rows = engine.auto_split(record)
    leaves = [r for r in rows if r.level == 3]
    assert len(leaves) == 2
    assert {r.recognized_project_name for r in leaves} == {"975 Berry Ave"}
    assert [r.split_amount for r in leaves] == [100.00, 1.01]
    assert {r.contract_allocation["contract_id"] for r in leaves} == {'0', '1'}
    assert record.raw['amount'] == '101.01' and record.raw['payee'] == 'unchanged'
    assert [r.row_id for r in engine.auto_split(record)] == [r.row_id for r in rows]

def test_source_pending_preserves_original_total_without_equal_splits():
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(2, 2, {'amount': '9.99'}, {'amount': '9.99'})
    record.derived['source_flow_result'] = SourceFlowResult(('speed', 'r2'), 999, (), ('missing_details',), {}, ())
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 9.99
    assert rows[0].warning_flags == ['missing_details']


def test_manual_item_keeps_intentional_delta_other_item_refreshes():
    from costflow.split_engine import SplitRow
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(3, 3, {'amount': '20'}, {'amount': '20'})
    old = SplitRow('old-leaf', 3, '3-L1', 3, 1, split_amount=12,
                   recognized_cost_code='06-11-0030', recognized_cost_code_state='user')
    engine._install(3, [old])
    record.derived['source_flow_result'] = SourceFlowResult(('speed', 'r3'), 2000,
        (FlowDetail('a', 'P1', 'V1', 1000, '06-11-0030'),
         FlowDetail('b', 'P1', 'V1', 1000, '08-50-0030')), (), {}, ())
    record.derived['contract_manual_locks'] = {'a': ['old-leaf']}
    rows = engine.auto_split(record)
    leaves = [row for row in rows if row.level == 3]
    assert sorted(row.split_amount for row in leaves) == [10, 12]
    assert record.derived['contract_manual_delta_minor'] == 200
    assert record.raw['amount'] == '20'

def test_source_match_does_not_redistribute_existing_allocation():
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import FlowAllocation
    from costflow.services.contract_source_records import source_contract_id
    contracts = []
    for index in range(2):
        identity = ['tenant', 'international', 'base', 'table', f'rec{index}']
        cid = source_contract_id(identity)
        source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
            ('P1',), ('06-11-0030',), (ContractDetail(f'l{index}', 'P1', '06-11-0030', 10000, 'source'),), True)
        packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
                  'source_contract': persisted_source(source), 'pending_reasons': []}
        contracts.append(LedgerContract(cid, source_packet=packet, **_physical(source)))
    leaf = LeafKey('row', '06-11-0030', amount=10, project_id='P1', vendor_id='V1')
    result = match_contracts([leaf], contracts, cost_code_dictionary={'06-11-0030'})
    assert [(r.contract_id,r.amount_minor) for r in result.allocations_by_row['row']] == [
        (min(c.contract_id for c in contracts),1000)]
    assert result.incurred_by_code['06-11-0030'] == 200
    allocation = FlowAllocation('item', 'P1', '06-11-0030', 1000, contracts[0].contract_id, ('l0',))
    leaf.contract_allocation = {**asdict(allocation), "amount_origin": "manual_source_amount",
        "observed_source_total_minor": 2000, "effective_source_total_minor": 1000,
        "manual_source_delta_minor": -1000}
    result = match_contracts([leaf], contracts, cost_code_dictionary={'06-11-0030'})
    assert len(result.allocations_by_row['row']) == 1
    assert result.allocations_by_row['row'][0].contract_id == contracts[0].contract_id
    assert result.incurred_by_code['06-11-0030'] == 200


def test_source_index_keeps_same_signature_different_signed_contracts():

    from costflow.cost_code import CostCodeEntry
    from costflow.services.contract_index import _dedup_ledger_contracts
    from costflow.services.contract_matching import LedgerContract
    from costflow.services.contract_source_records import source_contract_id
    contracts = []
    for i in range(2):
        identity = ['tenant', 'international', 'base', 'table', f'rec{i}']
        cid = source_contract_id(identity)
        source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
            ('P1',), ('06-11-0030',),
            (ContractDetail(f'l{i}', 'P1', '06-11-0030', 10000, 'source'),),
            True, 'Framing', f'2026-01-0{i+1}')
        packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
                  'source_contract': persisted_source(source), 'pending_reasons': []}
        contracts.append(LedgerContract(cid, name='Same', project='Display Project',
            vendor='Supplier', source_packet=packet, **_physical(source)))
    kept = _dedup_ledger_contracts(contracts + [contracts[0]])
    assert len(kept) == 2
    index = ContractIndex.build(kept, CostCodeIndex([CostCodeEntry('06-11-0030')]), None)
    assert len(index.recognized) == 2
    assert all(c.source_bound for c in index.recognized)
    assert index.commitment_for_project('Display Project') == {'06-11-0030': 200}
    assert index.names_by_project_code
    assert index.align('Display Project', '06-11-0030', 'V1') is None


def test_allocation_survives_local_dao_export_and_hydration(tmp_path):
    from costflow.db import Database, SplitRowDAO
    from costflow.services.split_cache import split_row_to_persist_dict
    from costflow.split_engine import SplitRow
    db = Database(str(tmp_path / 'allocation.db'))
    try:
        allocation = {'source_item_id': 'raw-item', 'project_id': 'P1', 'code': '06-11-0030',
                      'amount_minor': 1000, 'contract_id': 'c1', 'contract_line_ids': ['l1'],
                      'supplier_key': 'V1', 'basis': 'exact_cost_code', 'assumed_average': False}
        row = SplitRow('row', 1, None, 3, 0, split_amount=10, contract_allocation=allocation)
        dao = SplitRowDAO(db)
        dao.replace_for_record(1, [split_row_to_persist_dict(row)])
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        engine.hydrate_from_db_rows(dao.for_record(1))
        assert engine.rows_by_record[1][0].contract_allocation == allocation
        exported = engine.to_dict_rows(1)[0]
        assert exported['contract_allocation'] == allocation
        dao.upsert_one(exported)
        engine.hydrate_from_db_rows(dao.for_record(1))
        assert engine.rows_by_record[1][0].contract_allocation == allocation
    finally:
        db.close()


def test_source_manual_selection_clear_and_unmapped_multiselect():
    from dataclasses import asdict

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import FlowAllocation
    from costflow.services.contract_source_records import source_contract_id
    contracts = []
    for i in range(2):
        identity = ['tenant', 'international', 'base', 'table', f'manual{i}']
        cid = source_contract_id(identity)
        source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
            ('P1',), ('06-11-0030',), (ContractDetail(f'ml{i}', 'P1', '06-11-0030', 10000, 'source'),), True)
        packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
                  'source_contract': persisted_source(source), 'pending_reasons': []}
        contracts.append(LedgerContract(cid, source_packet=packet, **_physical(source)))
    leaf = LeafKey('manual-row', '06-11-0030', amount=12.34, project_id='P1')
    def match(ids):
        return match_contracts([leaf], contracts, {'manual-row': ids}, cost_code_dictionary={'06-11-0030'})
    cid = contracts[0].contract_id
    result = match([cid])
    assert result.contracts_by_row['manual-row']['contract_id'] == cid
    assert result.allocations_by_row['manual-row'][0].amount_minor == 1234
    assert not result.ambiguous_row_ids
    cleared = match([])
    assert not cleared.contracts_by_row and not cleared.ambiguous_row_ids
    assert cleared.uncontracted_by_code == {'06-11-0030': 12.34}
    assert 'manual-row' in match(['stale-old-id']).ambiguous_row_ids
    assert 'manual-row' in match([c.contract_id for c in contracts]).ambiguous_row_ids
    leaf.contract_allocation = {'allocations': [
        asdict(FlowAllocation('item', 'P1', '06-11-0030', amount, contract.contract_id, (f'ml{i}',), 'manual'))
        for i,(amount,contract) in enumerate(zip([1000,234], contracts, strict=True))]}
    result = match([c.contract_id for c in contracts])
    assert len(result.allocations_by_row['manual-row']) == 2
    assert sum(a.amount_minor for a in result.allocations_by_row['manual-row']) == 1234
    leaf.code = '08-50-0030'
    assert 'manual-row' in match([cid]).ambiguous_row_ids


def test_physical_ledger_drift_disqualifies_without_legacy_fallback():

    from costflow.cost_code import CostCodeEntry
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_records import source_contract_id
    identity = ['tenant', 'international', 'base', 'table', 'physical']
    cid = source_contract_id(identity)
    source = SourceContract(cid, '|'.join(identity[:-1]), identity[-1], 'V1', 10000, True,
        ('P1',), ('06-11-0030',), (ContractDetail('line', 'P1', '06-11-0030', 10000, 'source'),), True)
    packet = {'schema': 'costflow.source-contract.v1', 'source_identity': identity,
              'source_contract': persisted_source(source), 'pending_reasons': []}
    contract = LedgerContract(cid, source_packet=packet, **_physical(source))
    dictionary = CostCodeIndex([CostCodeEntry('06-11-0030')])
    leaf = LeafKey('row', '06-11-0030', amount=10, project_id='P1', vendor_id='V1')
    assert ContractIndex.build([contract], dictionary, None).source_eligibilities[0].eligible
    for field, invalid in [('amount', 101), ('vendor_id', 'other'), ('physical_lines', [])]:
        prior = getattr(contract, field)
        setattr(contract, field, invalid)
        index = ContractIndex.build([contract], dictionary, None)
        assert index.source_mode and not index.recognized
        assert not index.source_eligibilities[0].eligible
        result = match_contracts([leaf], [contract], cost_code_dictionary=dictionary.by_code)
        assert not result.contracts_by_row and not result.incurred_by_code
        setattr(contract, field, prior)
    contract.physical_lines[0]['project_id'] = 'wrong-header'
    assert not ContractIndex.build([contract], dictionary, None).source_eligibilities[0].eligible
    contract.physical_lines[0].pop('project_id')
    contract.physical_lines[0]['split_amount'] = 99
    assert not ContractIndex.build([contract], dictionary, None).source_eligibilities[0].eligible


def test_manual_supplier_precedes_original_supplier_and_blank_stays_independent():
    from dataclasses import replace
    engine = SplitEngine(ProjectIndex([Project("P1", "Project")]), CostCodeIndex([]))
    index = ContractIndex([])
    original = SourceContract("c1", "table", "rec", "V1", 10000, True, ("P1",), ("06-11-0030",),
        (ContractDetail("l1", "P1", "06-11-0030", 10000, "source"),), True)
    index.source_eligibilities = (ContractEligibility(original, ()), ContractEligibility(
        replace(original, contract_id="c2", source_record_id="rec2", supplier_key="V2", details=(replace(original.details[0], line_id="l2"),)), ()))
    engine.set_contract_index(index)
    record = Record(9, 9, {"amount": "10", "payee": "original recipient"}, {"amount": "10"})
    record.derived.update(recognized_vendor_state="user", recognized_vendor_id="V2",
        source_flow_result=SourceFlowResult(("speed", "r"), 1000,
            (FlowDetail("item", "P1", "V1", 1000, "06-11-0030"),), (), {}, ()))
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].contract_allocation["contract_id"] == "c2"
    assert rows[0].contract_allocation["supplier_key"] == "V2"
    record.derived["recognized_vendor_id"] = ""
    rows = engine.auto_split(record)
    assert len(rows) == 1 and not rows[0].contract_allocation["contract_id"]
    assert rows[0].contract_allocation["supplier_key"] == ""
    assert record.raw["payee"] == "original recipient"


def test_source_amount_manual_single_item_changes_effective_only():
    engine = SplitEngine(ProjectIndex([Project("P1", "2316 Loma Prieta Ln")]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(41, 1, {"amount": "2316.8232024"}, {"amount": "700"})
    observed = SourceFlowResult(("speed_lark", "41"), 231682,
        (FlowDetail("source-item", "P1", "", 231682, "01-45-0070"),), (), {}, ())
    record.derived.update(source_flow_result=observed, source_amount_is_manual=True,
                          source_amount_manual_value="700")
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 700
    assert rows[0].recognized_cost_code == "01-45-0070"
    assert rows[0].contract_allocation["amount_minor"] == 70000
    assert rows[0].contract_allocation["amount_origin"] == "manual_source_amount"
    assert rows[0].contract_allocation["observed_source_total_minor"] == 231682
    assert rows[0].contract_allocation["manual_source_delta_minor"] == -161682
    assert record.derived["contract_manual_delta_minor"] == -161682
    assert observed.total_minor == observed.details[0].amount_minor == 231682
    assert record.raw["amount"] == "2316.8232024"


def test_source_amount_manual_multiple_items_never_redistributes():
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    record = Record(42, 1, {"amount": "20"}, {"amount": "7"})
    observed = SourceFlowResult(("speed_lark", "42"), 2000,
        (FlowDetail("a", "P1", "", 1000, "01-45-0070"),
         FlowDetail("b", "P2", "", 1000, "01-45-0070")), (), {}, ())
    record.derived.update(source_flow_result=observed, source_amount_is_manual=True,
                          source_amount_manual_value="7")
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 7
    assert rows[0].recognized_project_id == "" and rows[0].recognized_cost_code == ""
    assert rows[0].warning_flags == ["manual_source_amount_allocation_required"]
    assert [d.amount_minor for d in observed.details] == [1000, 1000]


def test_manual_source_amount_zero_and_blank_do_not_fall_back():
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    for value, expected_warning in (("0", None), ("", "manual_source_amount_invalid")):
        record = Record(43, 1, {"amount": "20"}, {"amount": value})
        record.derived.update(source_flow_result=SourceFlowResult(("speed_lark", "43"), 2000,
            (FlowDetail("a", "P1", "", 2000, "01-45-0070"),), (), {}, ()),
            source_amount_is_manual=True, source_amount_manual_value=value)
        rows = engine.auto_split(record)
        assert sum(row.split_amount for row in rows if row.level in (0, 3)) == 0
        if expected_warning:
            assert expected_warning in rows[0].warning_flags
            assert rows[0].recognized_project_id == ""
        else:
            assert rows[0].contract_allocation["amount_origin"] == "manual_source_amount"


@pytest.mark.parametrize("same_code", [False, True])
@pytest.mark.parametrize("all_covered", [False, True])
def test_local_change_candidates_agree_before_persisting_allocations(all_covered, same_code):
    from dataclasses import asdict, replace

    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
    from costflow.services.contract_source_allocation import (
        FlowAllocation,
        allocate_source_detail,
        assess_contract,
    )
    from costflow.services.contract_source_records import source_contract_id

    first, first_ledger = included_change_contract(same_code=same_code)
    identity = ["tenant", "international", "base", "table", "included-change-second"]
    change_amount = 1000 if all_covered else 2000
    second = replace(first, contract_id=source_contract_id(identity), source_record_id=identity[-1],
        total_minor=20000 + change_amount, details=(
            replace(first.details[0], line_id="base-second", amount_minor=20000),
            replace(first.details[1], line_id="change-second", amount_minor=change_amount)))
    second_ledger = LedgerContract(second.contract_id, source_packet={
        "schema": "costflow.source-contract.v1", "source_identity": identity,
        "source_contract": persisted_source(second), "pending_reasons": []}, **_physical(second))
    work = "Framing\nExtra window\nCO Contract Amount: $10.00"
    item = FlowDetail("change-item", "P1", "V1", 1500, first.codes[1], work)
    allocations = allocate_source_detail(item, tuple(assess_contract(c, frozenset(first.codes))
        for c in (first, second)))
    assert sum(row.amount_minor for row in allocations) == 1500
    if all_covered:
        assert [row.amount_minor for row in allocations] == [1000, 500]
        assert {row.contract_id for row in allocations} == {first.contract_id, second.contract_id}
    else:
        assert len(allocations) == 1 and not allocations[0].contract_id
        assert allocations[0].code == first.codes[1]
    leaves = [LeafKey(f"change-{i}", row.code, amount=row.amount_minor / 100, project_id="P1", vendor_id="V1",
        contract_allocation={**asdict(row), "source_work": {"source_item_id": item.source_item_id, "description": work}})
        for i, row in enumerate(allocations)]
    base = FlowAllocation("base-item", "P1", first.codes[0], 10000, first.contract_id, ("base",), "exact_cost_code")
    leaves.append(LeafKey("base", first.codes[0], amount=100, project_id="P1", vendor_id="V1", contract_allocation=asdict(base)))
    matched = match_contracts(leaves, [first_ledger, second_ledger], cost_code_dictionary=frozenset(first.codes))
    assert matched.contracts_by_row["base"]["contract_id"] == first.contract_id
    for i, row in enumerate(allocations):
        assert matched.allocations_by_row[f"change-{i}"][0] == row
    assert not matched.ambiguous_row_ids


def test_ordinary_payment_keeps_existing_broad_work_selection():
    from costflow.services.contract_source_allocation import allocate_source_detail, assess_contract

    source, _ = included_change_contract(same_code=True)
    item = FlowDetail("ordinary", "P1", "V1", 1500, source.codes[0], "Framing\nExtra window")
    rows = allocate_source_detail(item, (assess_contract(source, frozenset(source.codes)),))
    assert len(rows) == 1 and rows[0].amount_minor == 1500
    assert rows[0].contract_line_ids == ("base", "change")


@pytest.mark.parametrize("background_changes", ["CO Contract Amount: $10.00",
    "CO Contract Amount: $10.00\nCO Contract Amount: $11.00"])
def test_shared_summary_without_any_original_co_item_keeps_normal_attribution(background_changes):
    case = mixed_co_case(0)
    source = case["source"]
    source["amount"] = "100"
    fields = source["raw_json"]["_original_form"]["record"]["fields"]
    fields["Confirm Total Amount"] = 100
    fields["Payment Details-Amount"][0]["text"] = "40|60"
    work = "Framing\nContract Amount: $100.00\n" + background_changes
    fields["Payment Details-Reason for payment"][0]["text"] = "|".join([work, work])
    parsed, assessment, rows = replay_mixed_co_case(case)
    assert parsed.total_minor == 10000
    assert [item.amount_minor for item in parsed.details] == [4000, 6000]
    assert all(not item.invoice_components and not item.invoice_relation_state for item in parsed.details)
    leaves = [row for row in rows if row.is_leaf]
    assert len(leaves) == 2 and sum(row.split_amount for row in leaves) == 100
    assert all(row.contract_allocation["contract_id"] == assessment.contract.contract_id for row in leaves)
    assert all("invoice_relation_state" not in row.contract_allocation["source_work"] for row in leaves)
