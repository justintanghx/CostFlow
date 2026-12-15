"""Preserve complete protected groups when source allocation IDs are replaced."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from business_api.flow_leaf_projection import (
    _manual_projection_rows,
    _manual_rows,
    _merge_manual_projection_rows,
    _pack_manual_projection_rows,
)
from costflow.schema import record_id_for_key
from tests.source_contract_financial_fixtures import persisted_source
from tests.test_contract_projection_protection import leaf


def test_recover_native_prices_from_balanced_average_preserves_only_proven_project():
    from business_api.flow_leaf_projection import _restore_native_rows

    items = [{"source_item_id": "a", "work_description": "Labor\nOld site.", "amount": 112},
             {"source_item_id": "b", "project": "Other", "amount": 8}]
    raw = {"amount": 120, "raw_json": {"_original_form": {"native_details": items}}}
    automatic = [leaf(row_id=i["source_item_id"], split_amount=i["amount"], is_user_modified=False,
                      contract_allocation={"source_item_id": "source:" + i["source_item_id"]}) for i in items]
    saved = [leaf(row_id=str(n), split_amount=40, split_basis="平均拆分", is_user_modified=False)
             for n in range(3)]
    saved[0] = replace(saved[0], recognized_project_state="user", is_user_modified=True,
                       project_name="Old site", recognized_project_id="manual", recognized_project_name="Chosen",
                       protected_fields=("recognized_project_id",))
    result = _restore_native_rows(raw, automatic, saved)
    assert [r.split_amount for r in result] == [112, 8]
    assert result[0].recognized_project_id == "manual" and result[1] == automatic[1]
    assert result[0].contract_allocation["source_item_id"] == "source:a"
    legacy = [replace(saved[0], amount_origin="legacy_unknown"), *saved[1:]]
    assert _restore_native_rows(raw, automatic, legacy) is None
    assert _restore_native_rows(raw, automatic, legacy, {saved[0].row_id}) == result
    assert _restore_native_rows(raw, automatic, [replace(saved[0], amount_origin="manual"), *saved[1:]]) is None
    items[1]["project"] = "Old site"
    assert _restore_native_rows(raw, automatic, saved) is None


def test_retained_project_edit_keeps_only_protected_fields_and_refreshes_selector():
    from business_api.flow_leaf_projection import _refresh_fragment_codes
    from costflow.cost_code import CostCodeEntry, CostCodeIndex

    index = CostCodeIndex([CostCodeEntry("21-13-0030", "Sprinkler Subcontractor")])
    old = leaf(recognized_project_state="user", protected_fields=("recognized_project_id",),
               contract_allocation={"contract_id": "old", "code": "03-00-0000"})
    items = [{"source_item_id": "i1", "code": "21-13-0030 Sprinkler Subcontractor"}]
    raw = {"raw_json": {"_original_form": {"native_details": items}}}
    locked = replace(old, recognized_cost_code="", recognized_cost_code_state="user")
    updated, kept = _refresh_fragment_codes(raw, [], [old, locked], index)
    assert kept == locked
    assert updated.recognized_project_id == old.recognized_project_id and updated.split_amount == old.split_amount
    assert updated.recognized_cost_code == updated.contract_allocation["source_work"]["expense_code"] == "21-13-0030"
    assert not updated.contract_allocation["contract_id"]
    assert _refresh_fragment_codes(raw, [], [updated], index) == [updated]
    items.append({"source_item_id": "i2", "code": "09-02-0010 Other"})
    assert _refresh_fragment_codes(raw, [], [old], index) == [old]


@pytest.mark.parametrize("authority", ["project", "reset", "automatic", "manual_code", "code_clear", "manual_contract", "contract_clear"])
def test_source_contract_review_survives_overlay_without_overriding_manual_authority(authority):
    from business_api.flow_leaf_projection import _merge_manual_leaf

    reason = "source_contract_change_order_conflict"
    automatic = leaf(is_user_modified=False, warning_flags=(reason,),
        contract_allocation={"source_item_id": "source", "contract_id": "", "basis": reason})
    manual = leaf(recognized_project_state="user", warning_flags=(),
        attribution_locked=authority in {"manual_contract", "contract_clear", "manual_code", "code_clear"},
        recognized_cost_code_state="user" if authority == "manual_code" else "confirmed",
        recognized_cost_code="" if authority == "code_clear" else "03-00-0000",
        protected_fields=(("attributed_contract",) if authority in {"manual_contract", "contract_clear"}
                          else ("recognized_cost_code",) if authority == "code_clear" else ()),
        historical_contract_reset=authority == "reset",
        automatic_contract_attribution=authority == "automatic",
        contract_allocation={"contract_id": "manual"} if authority == "manual_contract" else {})
    output = _merge_manual_leaf(automatic, manual)
    assert output.recognized_project_id == manual.recognized_project_id
    assert output.split_amount == manual.split_amount
    assert output.recognized_cost_code == manual.recognized_cost_code
    if authority in {"manual_contract", "contract_clear"}:
        assert reason not in output.warning_flags
        assert output.contract_allocation.get("contract_id") == manual.contract_allocation.get("contract_id")
    else:
        assert reason in output.warning_flags and not output.contract_allocation.get("contract_id")


def persisted_group(amounts=(690, 690), *, record_key="partial-manual"):
    rid = record_id_for_key(record_key)
    common = {"record_id": rid, "record_key": record_key, "level": 3,
        "parent_row_id": f"{rid}-L1", "project_name": "Raw project", "cost_code": "old-code",
        "recognized_project_id": "old-project", "recognized_project_state": "confirmed",
        "recognized_project_name": "Old Project", "recognized_cost_code": "old-code",
        "recognized_cost_code_state": "confirmed", "recognized_cost_code_desc": "Old Code",
        "is_user_modified": 0, "is_deleted": 0, "warning_flags": ["old-diagnostic"],
        "raw_json": {"materialized_from": "flow_projection"}, "leaf_overrides_json": {}}
    rows = [{**deepcopy(common), "row_id": f"{rid}-L1", "parent_row_id": None,
             "level": 1, "sort_order": 0, "split_amount": sum(amounts)}]
    rows += [{**deepcopy(common), "row_id": f"{rid}-L3-{i}", "sort_order": i + 1,
              "split_amount": amount} for i, amount in enumerate(amounts)]
    rows[-1].update(is_user_modified=1, recognized_project_id="chosen-project",
                    recognized_project_state="user", recognized_project_name="Chosen Project",
                    leaf_overrides_json={"__amount_origin_v1": "auto"})
    return rows


def source_rows(rows):
    source = {"source_key": "payment_lark", "record_key": rows[0]["record_key"]}
    return source, _manual_projection_rows(source, record_id=rows[0]["record_id"],
        manual_rows=_pack_manual_projection_rows(rows), output_revision=2)


def fresh_rows(rows):
    root = leaf(record_id=rows[0]["record_id"], row_id=rows[0]["row_id"],
        is_user_modified=False, is_leaf=False, split_amount=sum(row["split_amount"] for row in rows[1:]))
    children = [replace(root, row_id=f"{root.record_id}-SRC-new-{i}", parent_row_id=root.row_id,
        level=3, is_leaf=True, sort_order=i + 1, split_amount=root.split_amount / 2,
        recognized_project_id="new-project", recognized_project_name="New Project",
        recognized_cost_code="new-code", recognized_cost_code_desc="New Code",
        contract_allocation={"source_item_id": f"new-{i}", "amount_minor": round(root.split_amount * 50)})
        for i in range(2)]
    return [root, *children]


class GroupCursor:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, *args):
        pass

    async def fetchall(self):
        return deepcopy(self.rows)


@pytest.mark.parametrize("full_scope", [False, True])
@pytest.mark.parametrize("manual_only", [False, True])
def test_loader_retains_automatic_siblings_without_relabeling(full_scope, manual_only):
    rows = persisted_group()
    source, _ = source_rows(rows)
    saved = deepcopy(rows)
    by_key, by_id = asyncio.run(_manual_rows(GroupCursor(rows), sources=[source],
        manual_only=manual_only, full_scope=full_scope))
    assert by_key[source["record_key"]] == by_id[rows[0]["record_id"]] == saved
    assert rows == saved


def test_loader_does_not_reuse_an_entirely_automatic_materialization():
    rows = persisted_group()
    rows[-1].update(is_user_modified=0, recognized_project_state="confirmed", leaf_overrides_json={})
    source, _ = source_rows(rows)
    assert asyncio.run(_manual_rows(GroupCursor(rows), sources=[source])) == ({}, {})


@pytest.mark.parametrize("amounts", [(690, 690), (510, 510, 510), (825, 825),
    (16.46, 16.46, 16.46, 16.47, 16.47, 16.47), (16239.37, 16239.37, 16239.38),
    (10.28, 10.28, 10.28, 10.28, 10.28, 10.27, 10.27, 10.28, 10.27),
    (14.14, 14.14, 14.14, 14.13, 14.14, 14.13),
    (8.5, 8.5, 8.5, 8.51, 8.51, 8.51, 8.51, 8.51, 8.51),
    (7.17, 7.17, 7.17, 7.17, 7.17, 7.17, 7.17, 7.18, 7.18, 7.17),
    (11.61, 11.62, 11.62, 11.62, 11.62, 11.62, 11.62), (40.74, 40.75, 40.74)])
def test_partial_manual_new_source_ids_conserve_all_saved_leaves(amounts, monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    rows = persisted_group(amounts)
    _, manual = source_rows(rows)
    saved = deepcopy(manual)
    result = _merge_manual_projection_rows(fresh_rows(rows), manual)
    assert [row.row_id for row in result] == [row.row_id for row in manual]
    assert len({row.row_id for row in result}) == len(result)
    assert [(row.parent_row_id, row.level, row.split_amount, row.is_leaf,
             row.is_user_modified, row.amount_origin) for row in result] == [
            (row.parent_row_id, row.level, row.split_amount, row.is_leaf,
             row.is_user_modified, row.amount_origin) for row in manual]
    assert sum(Decimal(str(row.split_amount)) for row in result if row.is_leaf) == sum(map(lambda x: Decimal(str(x)), amounts))
    assert not result[0].is_leaf
    assert result[-1].recognized_project_id == "chosen-project"
    assert all(row.recognized_project_id == "old-project" for row in result[1:-1])
    assert all(row.recognized_cost_code == "old-code" for row in result[1:])
    assert all(row.contract_allocation == {} for row in result)
    assert all(row.warning_flags == ("old-diagnostic", "manual_source_item_mapping_required") for row in result)
    assert manual == saved
    assert _merge_manual_projection_rows(fresh_rows(rows), result) == result


@pytest.mark.parametrize("field", ["project", "code", "contract", "amount"])
def test_manual_clears_and_amount_remain_fixed_while_independent_fields_refresh(field, monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    rows = persisted_group((40, 60))
    chosen = rows[-1]
    chosen.update(recognized_project_state="confirmed", recognized_project_id="old-project")
    if field == "project":
        chosen.update(recognized_project_id="", recognized_project_state="unmatched",
            leaf_overrides_json={"recognized_project_id": "", "__amount_origin_v1": "auto"})
    elif field == "code":
        chosen.update(recognized_cost_code="", recognized_cost_code_state="unmatched",
            leaf_overrides_json={"recognized_cost_code": "", "__amount_origin_v1": "auto"})
    elif field == "contract":
        chosen.update(has_manual_contract_override=True)
    else:
        chosen.update(split_amount=65, leaf_overrides_json={"__amount_origin_v1": "manual"})
    _, manual = source_rows(rows)
    result = _merge_manual_projection_rows(fresh_rows(rows), manual)
    last = result[-1]
    assert last.split_amount == chosen["split_amount"]
    assert last.recognized_project_id == ("" if field == "project" else "old-project")
    assert last.recognized_cost_code == ("" if field == "code" else "old-code")
    assert last.amount_origin == ("manual" if field == "amount" else "auto")
    assert sum(row.split_amount for row in result if row.is_leaf) == (105 if field == "amount" else 100)


def test_conflicting_new_leaf_recognition_is_pending_not_guessed():
    rows = persisted_group()
    _, manual = source_rows(rows)
    automatic = fresh_rows(rows)
    automatic[-1] = replace(automatic[-1], recognized_project_id="other-project", recognized_cost_code="other-code")
    result = _merge_manual_projection_rows(automatic, manual)
    assert [(r.recognized_project_id, r.recognized_cost_code) for r in result] == [
        (r.recognized_project_id, r.recognized_cost_code) for r in manual]
    assert all("manual_source_item_mapping_required" in row.warning_flags for row in result)


@pytest.mark.parametrize("delete_all", [False, True])
def test_deleted_old_ids_never_reappear_as_new_source_leaves(delete_all):
    rows = persisted_group((40, 60))
    deleted = {row["row_id"] for row in rows[1:] if delete_all or row is rows[-1]}
    for row in rows:
        row["is_deleted"] = int(row["row_id"] in deleted)
    _, manual = source_rows(rows)
    result = _merge_manual_projection_rows(fresh_rows(rows), manual, deleted_row_ids=deleted)
    assert {row.row_id for row in result} == {row["row_id"] for row in rows} - deleted
    assert sum(row.split_amount for row in result if row.is_leaf) == (0 if delete_all else 40)
    assert not result[0].is_leaf
    assert _merge_manual_projection_rows(fresh_rows(rows), [], deleted_row_ids={r["row_id"] for r in rows}) == []


def test_pending_source_without_allocations_still_preserves_full_manual_group():
    rows = persisted_group()
    _, manual = source_rows(rows)
    pending = replace(fresh_rows(rows)[0], is_leaf=True, split_basis="source_flow_pending")
    result = _merge_manual_projection_rows([pending], manual, source_bound=True)
    assert [row.split_amount for row in result] == [row.split_amount for row in manual]
    assert all("manual_source_item_mapping_required" in row.warning_flags for row in result)


def test_client_partial_manual_project_keeps_siblings_and_refreshes_consensus():
    from costflow.cost_code import CostCodeIndex
    from costflow.project_map import Project, ProjectIndex
    from costflow.schema import Record
    from costflow.services.contract_index import ContractIndex
    from costflow.services.contract_source_allocation import FlowDetail
    from costflow.services.source_flow_details import SourceFlowResult
    from costflow.split_engine import SplitEngine, SplitRow

    rows = persisted_group((40, 60))
    rid = rows[0]["record_id"]
    engine = SplitEngine(ProjectIndex([Project("P1", "New Project")]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    existing = [SplitRow(**{key: value for key, value in row.items() if key in SplitRow.__dataclass_fields__})
                for row in rows]
    for row, saved in zip(existing, rows, strict=True):
        row.leaf_overrides_json = deepcopy(saved["leaf_overrides_json"])
    engine._install(rid, existing)
    before = [(r.row_id, r.parent_row_id, r.level, r.split_amount, r.is_user_modified) for r in existing]
    protected_cells = [(r.recognized_project_id, r.recognized_project_name, r.recognized_project_state,
                        r.recognized_cost_code, r.recognized_cost_code_desc, r.recognized_cost_code_state)
                       for r in existing]
    source = SourceFlowResult(("payment_lark", "source"), 10000,
        (FlowDetail("new-source-item", "P1", "", 10000, "06-11-0030"),), (), {}, ())
    record = Record(rid, 1, {"amount": "100"}, {"amount": "100"})
    record.derived["source_flow_result"] = source
    result = engine.auto_split(record)
    assert [(r.row_id, r.parent_row_id, r.level, r.split_amount, r.is_user_modified) for r in result] == before
    assert [(r.recognized_project_id, r.recognized_project_name, r.recognized_project_state,
             r.recognized_cost_code, r.recognized_cost_code_desc, r.recognized_cost_code_state)
            for r in result] == protected_cells
    assert all(row.warning_flags == ["old-diagnostic", "manual_source_item_mapping_required"] for row in result)
    assert sum(row.split_amount for row in result if row.level == 3) == 100


def test_same_verified_source_item_refreshes_independently_inside_preserved_group():
    from business_api.flow_leaf_projection import _project_recognition_authority_from_rows

    rows = persisted_group((40, 60))
    _, manual = source_rows(rows)
    automatic = fresh_rows(rows)
    manual[1] = replace(manual[1], row_id=automatic[1].row_id,
        contract_allocation={"source_item_id": "new-0", "amount_minor": 4000})
    automatic[-1] = replace(automatic[-1], recognized_project_id="different-project",
        recognized_cost_code="different-code")
    index, identities = _project_recognition_authority_from_rows([
        {"project_id": "must-not-replace-source-item", "project_name": manual[1].project_name}])
    result = _merge_manual_projection_rows(automatic, manual,
        project_index=index, project_identities=identities)
    refreshed = next(row for row in result if row.row_id == manual[1].row_id)
    assert refreshed.recognized_project_id == "new-project"
    assert refreshed.recognized_cost_code == "new-code"
    assert refreshed.split_amount == 40 and refreshed.contract_allocation == manual[1].contract_allocation
    assert result[-1].recognized_project_id == "chosen-project"
    assert result[-1].recognized_cost_code == "old-code"


def single_source_leaf(rows):
    source, manual = source_rows(rows)
    return replace(fresh_rows(rows)[1], org_id=manual[0].org_id,
        source_key=source["source_key"], record_key=source["record_key"],
        split_amount=rows[0]["split_amount"],
        contract_allocation={"source_item_id": "one-original-item", "contract_id": "new-contract"})


@pytest.mark.parametrize("field", ["project", "project_clear", "code", "code_clear", "contract_clear", "amount"])
def test_single_original_item_refreshes_only_unprotected_recognition(field, monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    rows = persisted_group((40, 60))
    chosen = rows[-1]
    chosen.update(recognized_project_id="old-project", recognized_project_state="confirmed")
    if field == "project":
        chosen.update(recognized_project_id="chosen-project", recognized_project_state="user")
    elif field == "project_clear":
        chosen.update(recognized_project_id="", recognized_project_state="unmatched",
            leaf_overrides_json={"recognized_project_id": "", "__amount_origin_v1": "auto"})
    elif field == "code":
        chosen.update(recognized_cost_code="chosen-code", recognized_cost_code_state="user")
    elif field == "code_clear":
        chosen.update(recognized_cost_code="", recognized_cost_code_state="unmatched",
            leaf_overrides_json={"recognized_cost_code": "", "__amount_origin_v1": "auto"})
    elif field == "contract_clear":
        chosen["has_manual_contract_override"] = True
    else:
        chosen.update(split_amount=65, leaf_overrides_json={"__amount_origin_v1": "manual"})
    _, manual = source_rows(rows)
    before = deepcopy(manual)
    automatic = [single_source_leaf(rows)]
    result = _merge_manual_projection_rows(automatic, manual, source_bound=True)
    assert [(r.row_id, r.parent_row_id, r.level, r.is_leaf, r.split_amount, r.is_user_modified)
            for r in result] == [(r.row_id, r.parent_row_id, r.level, r.is_leaf, r.split_amount,
                                 r.is_user_modified) for r in manual]
    assert result[1].recognized_project_id == "new-project"
    assert result[1].recognized_cost_code == "new-code"
    assert result[-1].recognized_project_id == {
        "project": "chosen-project", "project_clear": ""}.get(field, "new-project")
    assert result[-1].recognized_cost_code == {
        "code": "chosen-code", "code_clear": "", "contract_clear": "old-code"}.get(field, "new-code")
    assert all(not r.contract_allocation for r in result)
    assert all("manual_source_item_mapping_required" in r.warning_flags for r in result)
    assert sum(r.split_amount for r in result if r.is_leaf) == (105 if field == "amount" else 100)
    assert manual == before
    assert _merge_manual_projection_rows(automatic, result, source_bound=True) == result


@pytest.mark.parametrize("foreign_field", ["org_id", "source_key", "record_key", "record_id", "source_item_id", "contract_id"])
def test_single_item_does_not_override_another_source_identity(foreign_field):
    rows = persisted_group()
    _, manual = source_rows(rows)
    automatic = single_source_leaf(rows)
    if foreign_field in {"source_item_id", "contract_id"}:
        manual[1] = replace(manual[1], contract_allocation={foreign_field: "different-item"})
    else:
        automatic = replace(automatic, **{foreign_field: -1 if foreign_field == "record_id" else "foreign"})
    result = _merge_manual_projection_rows([automatic], manual, source_bound=True)
    assert result[1].recognized_project_id == manual[1].recognized_project_id
    assert result[1].recognized_cost_code == manual[1].recognized_cost_code


@pytest.mark.parametrize("delete_all", [False, True])
def test_single_item_never_restores_deleted_fragments(delete_all):
    rows = persisted_group((40, 60))
    deleted = {r["row_id"] for r in rows[1:] if delete_all or r is rows[-1]}
    for row in rows:
        row["is_deleted"] = int(row["row_id"] in deleted)
    _, manual = source_rows(rows)
    result = _merge_manual_projection_rows([single_source_leaf(rows)], manual,
        source_bound=True, deleted_row_ids=deleted)
    assert {r.row_id for r in result} == {r["row_id"] for r in rows} - deleted
    assert not result[0].is_leaf
    assert sum(r.split_amount for r in result if r.is_leaf) == (0 if delete_all else 40)


def retained_unsplit_speed_tree():
    """Minimized safe authority snapshot for Speed 202604020094, not active splits."""
    rid = 844278875827670684
    common = {"record_id": rid, "record_key": "speed_lark:request:202604020094",
        "project_name": "1343 Poplar Avenue", "cost_code": "07-24-0000 Stucco",
        "recognized_project_id": "S0176", "recognized_project_state": "user",
        "recognized_project_name": "1343 Poplar Avenue, Sunnyvale, CA 94087",
        "recognized_cost_code": "07-24-0000", "recognized_cost_code_state": "user",
        "recognized_cost_code_desc": "Stucco", "is_user_modified": 1,
        "raw_json": None, "leaf_overrides_json": {}, "revision": 2, "deleted_at": None}
    root = {**deepcopy(common), "row_id": f"{rid}-L1", "parent_row_id": None,
        "level": 0, "sort_order": 0, "split_amount": 11660.80, "split_basis": "",
        "project_name": common["recognized_project_name"], "recognized_cost_code_state": "confirmed",
        "is_deleted": 0, "warning_flags": [], "revision": 1}
    children = [{**deepcopy(common), "row_id": f"{rid}-L3-{i}", "parent_row_id": root["row_id"],
        "level": 3, "sort_order": i + 1, "split_amount": 5830.40,
        "cost_code": "07-24-0000 Stucco" if i == 0 else "09-00-0000 Finishes",
        "split_basis": "平均拆分", "is_deleted": 1, "warning_flags": ["amount_assumed_average"]}
        for i in range(2)]
    return [root, *children]


def retained_exact_code_inputs(other_code="07-24-0000"):
    """One original code and two eligible same-division contracts; flat detail is empty."""

    from costflow.services.contract_source_allocation import ContractDetail, SourceContract
    from costflow.services.contract_source_records import source_contract_id

    rows = retained_unsplit_speed_tree()
    source = {"source_key": "speed_lark", "source_record_id": "844278875827670684",
        "record_key": rows[0]["record_key"], "request_no": "202604020094", "amount": "11660.8",
        "status": "Approved", "payee": "Supplier", "desc_reason": "", "desc_details": "",
        "raw_json": {"_original_form": {"schema": "costflow.original-form.v1",
            "source_identity": ["speed_lark", "844278875827670684"], "unique_request_match": True,
            "source_id": "speed_3", "record": {"record_id": "original-code-record", "fields": {
                "Request No.": "202604020094", "Status": "Approved", "Vendor Name": "Supplier",
                "Project Name": "1343 Poplar Avenue", "Confirm Total Amount": 11660.8,
                "Payment Details": "Payment Details1", "Payment Details-Amount": "11660.80",
                "Payment Details-Hard Cost Cost Code": "07-24-0030",
                "Payment Details-Reason for payment": ""}}}}}
    contracts = []
    for index, code in enumerate(("07-24-0030", other_code)):
        identity = ["tenant", "international", "base", "table", f"exact-code-{index}"]
        cid = source_contract_id(identity)
        detail = ContractDetail(f"exact-code-line-{index}", "S0176", code, 2000000, "original-fields")
        contract = SourceContract(cid, "|".join(identity[:-1]), identity[-1], "V1", 2000000,
            True, ("S0176",), (code,), (detail,), True)
        packet = {"schema": "costflow.source-contract.v1", "source_identity": identity,
                  "source_contract": persisted_source(contract), "pending_reasons": []}
        physical = {"contract_id": cid, "contract_project_id": "S0176", "contract_amount": 20000,
            "vendor_id": "V1", "vendor_name": "Supplier", "contract_name": f"Scope {index}",
            "contract_raw_json": {"_source_contract": packet}, "line_id": detail.line_id,
            "line_project_id": "S0176", "scope_cost_code": code, "split_amount": 20000}
        contracts.append({**physical, "physical_lines": [physical]})
    projects = [{"project_id": "S0176", "project_name": rows[0]["project_name"]}]
    codes = [{"code": code, "description": "Scope", "level": 2 if code.endswith("0000") else 3}
             for code in sorted({"07-24-0000", "07-24-0030", other_code})]
    vendors = [{"vendor_id": "V1", "vendor_name": "Supplier"}]
    return source, rows, projects, codes, vendors, contracts


@pytest.mark.parametrize("manual_code,other_code", [
    ("none", "07-24-0000"), ("none", "07-25-0030"),
    ("user", "07-24-0000"), ("override", "07-24-0000")])
def test_original_exact_code_reaches_contract_entry_after_retained_unsplit_root(monkeypatch, manual_code, other_code):
    import json

    import business_api.flow_leaf_projection as projection
    from business_api.analysis_projections import _p1_ledger_contracts
    from business_api.authority_jobs import _synchronize_automatic_leaf_allocations
    from costflow.services.contract_matching import LeafKey, match_contracts

    source, rows, projects, codes, vendors, contracts = retained_exact_code_inputs(other_code)
    if manual_code == "user":
        rows[0]["recognized_cost_code_state"] = "user"
    elif manual_code == "override":
        rows[0]["leaf_overrides_json"] = {"recognized_cost_code": "07-24-0000"}
    original = deepcopy((source, rows))
    engine, resolver = projection._projection_engine_from_rows(project_rows=projects,
        cost_code_rows=codes, vendor_rows=vendors, contract_rows=contracts)
    record = projection._record_from_source(source)
    projection._stamp_record_vendor(record, resolver)
    automatic = projection._automatic_projection_rows(source, engine.auto_split(record),
        output_revision=372, project_identities={})
    assert len(automatic) == 1 and automatic[0].recognized_cost_code == "07-24-0030"
    manual = _manual_projection_rows(source, record_id=record.record_id, manual_rows=rows, output_revision=372)
    merged = _merge_manual_projection_rows(automatic, manual, source_bound=True,
        deleted_row_ids=projection._deleted_manual_row_ids(rows))
    assert len(merged) == 1 and merged[0].is_leaf
    output = merged[0]
    expected_code = "07-24-0030" if manual_code == "none" else "07-24-0000"
    assert output.recognized_cost_code == expected_code
    leaf_key = LeafKey(output.row_id, output.recognized_cost_code, amount=output.split_amount,
        project_id="S0176", vendor_id="V1", detail="", contract_allocation=output.contract_allocation,
        warning_flags=output.warning_flags)
    ledger = _p1_ledger_contracts(contracts, project_rows=projects)
    writes = []
    async def publish(_cur, values, **_kwargs):
        writes.extend(values)
    monkeypatch.setattr("business_api.authority_jobs._publish_automatic_leaf_allocations", publish)
    refreshed = asyncio.run(_synchronize_automatic_leaf_allocations(None, [leaf_key], ledger, {},
        {row["code"] for row in codes}, protected_row_ids={output.row_id} if manual_code != "none" else set()))
    expected_contract = contracts[0 if manual_code == "none" else 1]["contract_id"]
    matched = match_contracts(refreshed, ledger, cost_code_dictionary={row["code"] for row in codes})
    assert matched.contracts_by_row[output.row_id]["contract_id"] == expected_contract
    assert sum(row.amount_minor for row in matched.allocations_by_row[output.row_id]) == 1166080
    if manual_code == "none":
        assert len(writes) == 1
        saved = json.loads(writes[0][2])
        assert saved["code"] == "07-24-0030" and saved["contract_id"] == expected_contract
        assert saved["amount_minor"] == 1166080
    else:
        assert not writes
    assert (source, rows) == original
    assert output.cost_code == rows[0]["cost_code"] and output.split_amount == 11660.8


@pytest.mark.parametrize("root_level", [0, 1, 2])
@pytest.mark.parametrize("active_child", [False, True])
def test_unsplit_root_counts_once_without_reviving_deleted_children(root_level, active_child):
    from business_api.flow_leaf_projection import _deleted_manual_row_ids

    rows = retained_unsplit_speed_tree()
    rows[0]["level"] = root_level
    if active_child:
        rows[1]["is_deleted"] = 0
    before = deepcopy(rows)
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"], "amount": "11660.80"}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"],
        manual_rows=rows, output_revision=372)
    automatic = replace(manual[0], is_leaf=True, level=0, is_user_modified=False,
        recognized_cost_code="", recognized_cost_code_state="unmatched",
        contract_allocation={"source_item_id": "speed_lark:844278875827670684:0"})
    result = _merge_manual_projection_rows([automatic], manual,
        source_bound=True, deleted_row_ids=_deleted_manual_row_ids(rows))
    assert {row.row_id for row in result} == {row["row_id"] for row in rows if not row["is_deleted"]}
    assert result[0].is_leaf is (root_level == 0 and not active_child)
    expected = Decimal("5830.40") if active_child else Decimal("11660.80") if root_level == 0 else Decimal(0)
    assert sum(Decimal(str(row.split_amount)) for row in result if row.is_leaf) == expected
    for row in result:
        previous = next(item for item in manual if item.row_id == row.row_id)
        if root_level == 0 and not active_child:
            previous = replace(previous, recognized_cost_code=automatic.recognized_cost_code,
                recognized_cost_code_state=automatic.recognized_cost_code_state,
                recognized_cost_code_desc=automatic.recognized_cost_code_desc)
        assert row == replace(previous, warning_flags=tuple(dict.fromkeys(
            (*previous.warning_flags, "manual_source_item_mapping_required"))))
    assert rows == before


@pytest.mark.parametrize("manual_contract", [False, True])
def test_unsplit_root_preserves_saved_allocation_and_manual_fields(manual_contract):
    rows = retained_unsplit_speed_tree()
    saved_allocation = {"source_item_id": "original-item", "contract_id": "saved-contract",
        "code": "07-24-0000", "project_id": "S0176", "amount_minor": 1166080}
    rows[0]["raw_json"] = {"contract_allocation": saved_allocation}
    rows[0]["has_manual_contract_override"] = manual_contract
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"]}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"],
        manual_rows=rows, output_revision=372)
    automatic = replace(manual[0], recognized_cost_code="", recognized_project_id="other",
        split_amount=1, contract_allocation={"source_item_id": "original-item", "contract_id": "other"})
    result = _merge_manual_projection_rows([automatic], manual, source_bound=True,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]})
    expected = manual[0] if manual_contract else replace(manual[0], recognized_cost_code="")
    assert result == [replace(expected, warning_flags=("manual_source_item_mapping_required",))]
    assert result[0].is_leaf and result[0].contract_allocation == saved_allocation


@pytest.mark.parametrize("origin", ["automatic", "historical_reset"])
@pytest.mark.parametrize("alignment", ["same", "amount", "project", "code", "source_item", "missing_source"])
def test_unsplit_root_refreshes_automatic_attribution_without_changing_retained_fields(origin, alignment):
    rows = retained_unsplit_speed_tree()
    saved = {"source_item_id": "original-item", "contract_id": "old-contract",
        "project_id": "S0176", "code": "07-24-0000", "amount_minor": 1166080}
    rows[0]["raw_json"] = {"contract_allocation": saved}
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"]}
    if origin == "automatic":
        rows[0]["raw_json"]["contract_attribution_origin"] = "automatic"
    else:
        source["_historical_contract_reset_rows"] = [rows[0]["row_id"]]
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"], manual_rows=rows, output_revision=372)
    assert manual[0].automatic_contract_attribution is (origin == "automatic")
    assert manual[0].historical_contract_reset is (origin == "historical_reset")
    fresh = {**saved, "contract_id": "new-contract"}
    changes = {"amount": {"split_amount": 12000}, "project": {"recognized_project_id": "other-project"},
               "code": {"recognized_cost_code": "new-code"}}.get(alignment, {})
    if alignment == "source_item":
        fresh["source_item_id"] = "different-item"
    elif alignment == "code":
        fresh["code"] = "new-code"
    automatic = replace(manual[0], **changes, contract_allocation=fresh)
    result = _merge_manual_projection_rows([] if alignment == "missing_source" else [automatic], manual,
        source_bound=True, deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]})
    output = result[0]
    for name in ("is_leaf", "split_amount", "project_name", "cost_code", "recognized_project_id",
                 "recognized_project_name", "recognized_project_state", "recognized_cost_code",
                 "recognized_cost_code_desc", "recognized_cost_code_state", "is_user_modified"):
        assert getattr(output, name) == ("new-code" if name == "recognized_cost_code" and alignment == "code"
                                        else getattr(manual[0], name))
    assert output.contract_allocation == (fresh if alignment in {"same", "code"} else {})
    if alignment in {"source_item", "missing_source"}:
        assert "historical_contract_reset_source_mapping_required" in output.warning_flags
    elif alignment in {"amount", "project"}:
        assert "historical_contract_reset_protected_flow_conflict" in output.warning_flags
    assert rows[0]["raw_json"]["contract_allocation"] == saved


@pytest.mark.parametrize("manual_contract", [False, True])
def test_unsplit_root_does_not_drop_source_review_or_override_manual_contract(manual_contract):
    rows = retained_unsplit_speed_tree()
    saved = {"source_item_id": "original-item", "contract_id": "saved-contract",
        "project_id": "S0176", "code": "07-24-0000", "amount_minor": 1}
    rows[0]["raw_json"] = {"contract_allocation": saved, "contract_attribution_origin": "automatic"}
    rows[0]["has_manual_contract_override"] = manual_contract
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"],
        "_historical_contract_reset_rows": [rows[0]["row_id"]]}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"], manual_rows=rows, output_revision=372)
    assert manual[0].automatic_contract_attribution is not manual_contract
    assert manual[0].historical_contract_reset is not manual_contract
    reason = "source_contract_change_order_conflict"
    fresh = {**saved, "amount_minor": 1166080, "contract_id": "", "basis": reason}
    automatic = replace(manual[0], contract_allocation=fresh, warning_flags=(reason,))
    output = _merge_manual_projection_rows([automatic], manual, source_bound=True,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]})[0]
    assert output.is_leaf and output.split_amount == 11660.8
    assert output.contract_allocation == ({**saved, "amount_minor": 1166080} if manual_contract else fresh)
    assert (reason in output.warning_flags) is not manual_contract
    assert rows[0]["raw_json"]["contract_allocation"] == saved


def test_unrelated_tombstone_does_not_freeze_an_ordinary_unsplit_root():
    rows = retained_unsplit_speed_tree()[:1]
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"]}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"],
        manual_rows=rows, output_revision=372)
    automatic = replace(manual[0], recognized_cost_code="new-code",
        contract_allocation={"source_item_id": "original-item"})
    result = _merge_manual_projection_rows([automatic], manual, source_bound=True,
        deleted_row_ids={"unrelated-tombstone"})
    assert result[0].recognized_cost_code == "new-code"


@pytest.mark.parametrize("origin", ["auto", "manual", "legacy_unknown"])
@pytest.mark.parametrize("item_bound", [False, True])
@pytest.mark.parametrize("multiple_source_items", [False, True])
def test_complete_unsplit_root_uses_existing_amount_authority_only(origin, item_bound, multiple_source_items, monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    rows = retained_unsplit_speed_tree()
    rows[0]["leaf_overrides_json"] = {"__amount_origin_v1": origin}
    if item_bound:
        rows[0]["raw_json"] = {"contract_allocation": {"source_item_id": "source-item", "amount_minor": 1166080}}
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"]}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"], manual_rows=rows, output_revision=372)
    automatic = replace(manual[0], split_amount=12000,
        contract_allocation={"source_item_id": "source-item", "amount_minor": 1200000})
    observed = [automatic]
    if multiple_source_items:
        observed.append(replace(automatic, row_id="other-original-item", split_amount=50,
            contract_allocation={"source_item_id": "other-source-item", "amount_minor": 5000}))
    output = _merge_manual_projection_rows(observed, manual, source_bound=True,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]})[0]
    assert output.split_amount == (12000 if origin == "auto" and not multiple_source_items else 11660.8)
    if output.contract_allocation:
        assert output.contract_allocation["amount_minor"] == round(output.split_amount * 100)
    assert output.amount_origin == origin
    assert rows[0]["split_amount"] == 11660.8


@pytest.mark.parametrize("project_manual", [False, True])
def test_unsplit_root_refreshes_only_nonmanual_project_recognition(project_manual):
    rows = retained_unsplit_speed_tree()
    rows[0]["recognized_project_state"] = "user" if project_manual else "confirmed"
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"]}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"], manual_rows=rows, output_revision=372)
    automatic = replace(manual[0], recognized_project_id="new-project", recognized_project_name="New Project",
        recognized_project_state="confirmed", contract_allocation={"source_item_id": "original-item"})
    output = _merge_manual_projection_rows([automatic], manual, source_bound=True,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]})[0]
    assert output.recognized_project_id == ("S0176" if project_manual else "new-project")
    assert output.recognized_project_name == (manual[0].recognized_project_name if project_manual else "New Project")
    assert output.project_name == manual[0].project_name and output.split_amount == 11660.8


def test_unsplit_root_keeps_source_total_change_and_money_mismatch_diagnostics(monkeypatch):
    from business_api.flow_leaf_projection import annotate_manual_source_amounts

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    rows = retained_unsplit_speed_tree()
    source = {"source_key": "speed_lark", "record_key": rows[0]["record_key"],
        "amount": "12000", "_source_total_changed": "original_form:speed_source_total_changed"}
    manual = _manual_projection_rows(source, record_id=rows[0]["record_id"],
        manual_rows=rows, output_revision=372)
    automatic = replace(manual[0], split_amount=12000, split_basis="source_flow_pending")
    result = _merge_manual_projection_rows([automatic], manual, source_bound=True,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]})
    result = annotate_manual_source_amounts(result, source["amount"])
    assert len(result) == 1 and result[0].is_leaf and result[0].split_amount == 11660.8
    assert "original_form:speed_source_total_changed" in result[0].warning_flags
    assert "split_amount_total_mismatch" in result[0].warning_flags
    assert "manual_split_total_mismatch:12000.00:11660.80:339.20" in result[0].warning_flags


def test_deleted_current_item_does_not_make_a_multi_item_source_unambiguous():
    rows = persisted_group((40, 60))
    _, manual = source_rows(rows)
    first = single_source_leaf(rows)
    second = replace(first, row_id="second-current-item", sort_order=2,
        contract_allocation={"source_item_id": "second-original-item"})
    result = _merge_manual_projection_rows([first, second], manual, source_bound=True,
        deleted_row_ids={second.row_id})
    assert result[1].recognized_project_id == "old-project"
    assert result[1].recognized_cost_code == "old-code"
    assert result[-1].recognized_project_id == "chosen-project"


def test_original_form_unit_counts_do_not_republish_legacy_projects_in_either_worker(monkeypatch):
    import business_api.flow_leaf_projection as projection
    from tests.test_leaf_flow_projection_jobs import _Cursor
    from tests.test_source_flow_evidence import payment_source

    source = payment_source()
    source["amount"] = "1530"
    fields = source["raw_json"]["_original_form"]["record"]["fields"]
    fields.update({"Confirm Total Amount": 1530,
        "Payment Details (Project Expense - Hard Cost)-Project": "12360 Redmond Ave (5 SFH +1 ADU)",
        "Payment Details (Project Expense - Hard Cost)-Cost Code": "99-11-010201 Design - Landscape Architecture - Schematic Design",
        "Payment Details (Project Expense - Hard Cost)-Amount": "1530",
        "Payment Details (Project Expense - Hard Cost)-Reason for payment": "Landscape color rendering of design"})
    rows = persisted_group((510, 510, 510), record_key=source["record_key"])
    rows[1].update(recognized_project_id="", recognized_project_state="ambiguous", project_name="5")
    rows[2].update(recognized_project_id="S0276", recognized_project_state="suggested", project_name="1")
    projects = [{"project_id": "S0037", "project_name": "12360 Redmond AVE San Jose CA 95120"},
        {"project_id": "S0276", "project_name": "1 Larch Dr, Atherton, CA 94027"},
        {"project_id": "chosen-project", "project_name": "Chosen Project"}]
    codes = [{"code": "32-90-0000", "description": "Planting", "level": 2}]
    engine, resolver = projection._projection_engine_from_rows(project_rows=projects,
        cost_code_rows=codes, vendor_rows=[], contract_rows=[])
    record = projection._record_from_source(source)
    automatic = projection._automatic_projection_rows(source, engine.auto_split(record),
        output_revision=2, project_identities={})
    assert len(automatic) == 1 and automatic[0].contract_allocation["source_item_id"]
    assert automatic[0].recognized_project_id == "S0037"
    assert automatic[0].recognized_cost_code == "99-11-010201"
    assert automatic[0].recognized_cost_code_desc == "Design - Landscape Architecture - Schematic Design"
    assert automatic[0].recognized_cost_code_state == "original"
    _, manual = source_rows(rows)
    project_index, identities = projection._project_recognition_authority_from_rows(projects)
    result = _merge_manual_projection_rows(automatic, manual, source_bound=True,
        project_index=project_index, project_identities=identities)
    assert [r.recognized_project_id for r in result[1:]] == ["S0037", "S0037", "chosen-project"]
    assert all(r.recognized_cost_code == "99-11-010201" and r.recognized_cost_code_state == "original"
               and r.recognized_cost_code_desc == automatic[0].recognized_cost_code_desc for r in result[1:])
    assert [r.split_amount for r in result] == [1530, 510, 510, 510]
    assert not result[0].is_leaf and all(not r.contract_allocation for r in result)
    expected = projection._projection_copy_batch(result)
    packed = {0: _pack_manual_projection_rows(rows)}
    monkeypatch.setattr(projection, "_WORKER_ENGINE", engine)
    monkeypatch.setattr(projection, "_WORKER_VENDOR_RESOLVER", resolver)
    monkeypatch.setattr(projection, "_WORKER_PROJECT_IDENTITIES", {})
    monkeypatch.setattr(projection, "_WORKER_PROJECT_INDEX", project_index)
    monkeypatch.setattr(projection, "_WORKER_CANCEL_EVENT", None)
    monkeypatch.setattr(projection, "_WORKER_PROGRESS_VALUE", None)
    assert projection._project_initialized_copy_lane([(0, source)], output_revision=2,
        manual_rows_by_index=packed) == expected
    assert projection._project_manual_copy_chunk(([(0, source)], projects, codes, [], [], {},
        2, None, None, packed)) == expected
    cursor = _Cursor(sources=[source], projects=projects, cost_codes=codes, manual_rows=rows)
    monkeypatch.setattr(projection, "_projection_worker_count", lambda _count: 1)
    asyncio.run(projection.rebuild_flow_leaf_projection(cursor, source_key=source["source_key"], output_revision=2))
    values = [params for sql, params in cursor.calls if sql.startswith("insert into business_flow_projection_leaf_rows(")]
    assert values == [projection._leaf_values(row) for row in result]


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("pending_source", [False, True])
def test_initialized_and_payload_copy_workers_match_full_protected_tree(deleted, pending_source, monkeypatch):
    from types import SimpleNamespace

    import business_api.flow_leaf_projection as projection
    from costflow.cost_code import CostCodeIndex
    from costflow.project_map import VendorIndex, VendorResolver
    from costflow.split_engine import SplitRow

    rows = persisted_group((40, 60))
    if deleted:
        rows[-1]["is_deleted"] = 1
    source, manual = source_rows(rows)
    source["amount"] = "100"
    auto = fresh_rows(rows)
    if pending_source:
        auto = [replace(auto[0], is_leaf=True, level=0, split_basis="source_flow_pending")]
    split_rows = [SplitRow(**{key: getattr(row, key) for key in SplitRow.__dataclass_fields__
                             if hasattr(row, key)}) for row in auto]
    engine = SimpleNamespace(contract_index=SimpleNamespace(source_mode=True),
                             cost_code_index=CostCodeIndex([]), auto_split=lambda _record: split_rows)
    resolver = VendorResolver(VendorIndex([]))
    packed = {0: _pack_manual_projection_rows(rows)}
    fresh = projection._automatic_projection_rows(source, split_rows, output_revision=2, project_identities={})
    project_index, identities = projection._project_recognition_authority_from_rows([])
    expected = projection._merge_manual_projection_rows(fresh, manual,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]}, source_bound=True,
        project_index=project_index, project_identities=identities)
    expected = projection.annotate_manual_source_amounts(expected, source["amount"])
    expected_copy = projection._projection_copy_batch(expected)
    monkeypatch.setattr(projection, "_WORKER_ENGINE", engine)
    monkeypatch.setattr(projection, "_WORKER_VENDOR_RESOLVER", resolver)
    monkeypatch.setattr(projection, "_WORKER_PROJECT_IDENTITIES", {})
    monkeypatch.setattr(projection, "_WORKER_PROJECT_INDEX", project_index)
    monkeypatch.setattr(projection, "_WORKER_CANCEL_EVENT", None)
    monkeypatch.setattr(projection, "_WORKER_PROGRESS_VALUE", None)
    actual = projection._project_initialized_copy_lane([(0, source)], output_revision=2,
                                                      manual_rows_by_index=packed)
    fallback = projection._project_manual_copy_chunk(([(0, source)], [], [], [], [], {},
                                                      2, engine, resolver, packed))
    assert actual == fallback == expected_copy
    assert len(expected) == (2 if deleted else 3)
    assert sum(row.split_amount for row in expected if row.is_leaf) == (40 if deleted else 100)


def retained_project_name_inputs(case, decision=None):
    """Minimized original-form/retained-tree shapes from the three r14 samples."""
    names = {
        "madrone": ("S0042", "560 Madrone Ave, Sunnyvale, CA 94085", "560 Madrone Ave"),
        "millar": ("6f53281a-973b-5705-89ba-8048847b57ce", "2912 Millar Ave, Santa Clara, CA 95051", "2912 Millar Ave"),
        "mancuso": ("b31b99aa-4329-512d-8c3f-7f50efb77b5c", "6138 Mancuso St, San Jose, CA 95120 (12360 Lot 3)", "6138 Mancuso St"),
    }
    project_id, project_name, token = names[case]
    source_key = "payment_lark" if case == "mancuso" else "speed_lark"
    request = {"madrone": "202507170079", "millar": "202609180027", "mancuso": "202608120119"}[case]
    record_key = f"{source_key}:request:{request}"
    amounts = {"madrone": (42000,), "millar": (40.74, 40.75, 40.74), "mancuso": (690, 690)}[case]
    rows = persisted_group(amounts, record_key=record_key)
    if case == "madrone":
        rows = [{**rows[0], "level": 0, "is_user_modified": 1,
            "recognized_project_id": project_id, "recognized_project_state": "confirmed",
            "recognized_project_name": project_name, "recognized_cost_code": "03-00-0000",
            "recognized_cost_code_state": "user", "raw_json": None}]
        target = rows[0]
        fields = {"Project (Street #+Street Name Only)": "Cem-tech Concrete Inc.",
            "Amount(Please enter)": 42000, "Payee's full name (who will receive the payment)": "Supplier"}
        source_id = "speed_2"
    else:
        target = rows[1] if case == "millar" else rows[2]
        chosen = rows[2] if case == "millar" else rows[1]
        for row in rows[1:]:
            row.update(is_user_modified=0, recognized_project_id="", recognized_project_state="unmatched",
                leaf_overrides_json={}, recognized_cost_code="01-21-0018" if case == "millar" else "21-13-0000")
        chosen.update(project_name="6146 Mancuso St", recognized_project_id="S0038",
            recognized_project_state="user", is_user_modified=1)
        target.update(recognized_project_id="", recognized_project_state="unmatched")
        if case == "millar":
            rows[3]["project_name"] = "1945 Park Ave"
            source_id = "speed_3"
            fields = {"Project Name": "2912 Millar Ave & 6146 Mancuso Ave & 1945 Park Ave",
                "Confirm Total Amount": 122.23, "Vendor Name": "Supplier",
                "Payment Details": "Payment Details1|Payment Details2|Payment Details3",
                "Payment Details-Amount": "40.74|40.74|40.75",
                "Payment Details-Hard Cost Cost Code": "01-21-0018|01-21-0018|01-21-0018"}
        else:
            source_id = "payment"
            fields = {"Level": "Project Expense (Hard Cost)", "Confirm Total Amount": 1380,
                "Payment Details (Project Expense - Hard Cost)-Project": "12360 Redmond Ave (6138 Mancuso St)",
                "Payment Details (Project Expense - Hard Cost)-Amount": "1380"}
        rows.append({**deepcopy(target), "row_id": f"{target['record_id']}-deleted", "is_deleted": 1,
            "is_user_modified": 1, "sort_order": 9})
    target.update(project_name=token, recognized_project_name=token)
    source = {"source_key": source_key, "record_key": record_key, "source_record_id": str(target["record_id"]),
        "request_no": request, "amount": str(sum(map(Decimal, map(str, amounts)))), "status": "Under Review",
        "raw_json": {"_original_form": {"schema": "costflow.original-form.v1", "source_id": source_id,
            "source_identity": [source_key, str(target["record_id"])], "unique_request_match": True,
            "record": {"record_id": "original-project", "fields": {"Request No.": request,
                "Status": "Under Review", **fields}}}}}
    projects = [{"project_id": project_id, "project_name": project_name},
        {"project_id": "S0038", "project_name": "6146 Mancuso St, San Jose, CA 95120 (12360 Lot 1)"},
        {"project_id": "S0092", "project_name": "1945 Park Ave, San Jose, CA 95126"},
        {"project_id": "S0037", "project_name": "12360 Redmond AVE San Jose CA 95120"}]
    if decision:
        target.update(project_name="345 Morse", split_amount=1755.29, recognized_project_id="",
            recognized_project_name="345 Morse", recognized_project_state=decision,
            raw_json={"contract_allocation": {"contract_id": "manual-choice", "amount_minor": 175529}})
        if decision == "clear":
            target.update(recognized_project_state="unmatched", leaf_overrides_json={"recognized_project_id": ""})
        source["amount"] = "1755.29"
        source["raw_json"]["_original_form"]["record"]["fields"]["Amount(Please enter)"] = 1755.29
        projects.append({"project_id": "must-not-replace-user-choice", "project_name": "345 Morse"})
    return source, rows, projects, target["row_id"], project_id


@pytest.mark.parametrize("case", ["madrone", "millar", "mancuso"])
def test_flow_entry_refreshes_retained_leaf_project_from_its_own_name(case, monkeypatch):
    import business_api.flow_leaf_projection as projection
    from tests.test_leaf_flow_projection_jobs import _Cursor

    source, rows, projects, target_id, project_id = retained_project_name_inputs(case)
    original = deepcopy((source, rows))
    cursor = _Cursor(sources=[source], projects=projects, cost_codes=[], manual_rows=rows)
    monkeypatch.setattr(projection, "_projection_worker_count", lambda _count: 1)
    asyncio.run(projection.rebuild_flow_leaf_projection(cursor, source_key=source["source_key"], output_revision=500))
    values = [params for sql, params in cursor.calls if sql.startswith("insert into business_flow_projection_leaf_rows(")]
    target = next(row for row in values if row[4] == target_id)
    expected_name = next(project["project_name"] for project in projects if project["project_id"] == project_id)
    assert target[11:14] == (project_id, "confirmed", expected_name)
    saved = {row["row_id"]: row for row in rows if not row["is_deleted"]}
    assert {row[4] for row in values} == set(saved)
    for row in values:
        old = saved[row[4]]
        # A leaf's persisted grouping caption is its recognized name. Original
        # source fields and the input manual rows are checked separately below.
        assert (row[5], row[6], row[9], row[17], row[20]) == (
            old["parent_row_id"], old["level"], row[13] if row[8] else old["project_name"],
            old["split_amount"], bool(old["is_user_modified"]))
        if old["recognized_project_state"] == "user":
            assert row[11:14] == (old["recognized_project_id"], "user", old["recognized_project_name"])
        if row[8]:
            assert row[14] == old["recognized_cost_code"]
    expected_copy = b"".join(("\t".join(map(projection._copy_text_value, row)) + "\n").encode() for row in values)
    for name in ("_WORKER_ENGINE", "_WORKER_VENDOR_RESOLVER", "_WORKER_PROJECT_INDEX",
                 "_WORKER_PROJECT_IDENTITIES", "_WORKER_CANCEL_EVENT", "_WORKER_PROGRESS_VALUE"):
        monkeypatch.setattr(projection, name, getattr(projection, name))
    _, identities = projection._project_recognition_authority_from_rows(projects)
    projection._initialize_projection_worker(projects, [], [], [], identities)
    packed = {0: _pack_manual_projection_rows(rows)}
    initialized = projection._project_initialized_copy_lane([(0, source)], output_revision=500,
        manual_rows_by_index=packed)
    payload = projection._project_manual_copy_chunk(([(0, source)], projects, [], [], [], identities,
        500, None, None, packed))
    assert b"".join(initialized.chunks) == b"".join(payload.chunks) == expected_copy
    assert (source, rows) == original


@pytest.mark.parametrize("decision", ["user", "manual_override", "clear", "ignored"])
def test_retained_project_name_refresh_preserves_explicit_project_authority(decision, monkeypatch):
    import business_api.flow_leaf_projection as projection
    from tests.test_leaf_flow_projection_jobs import _Cursor

    source, rows, projects, _, _ = retained_project_name_inputs("madrone", decision)
    root = rows[0]
    original = deepcopy((source, rows))
    cursor = _Cursor(sources=[source], projects=projects, cost_codes=[], manual_rows=rows)
    monkeypatch.setattr(projection, "_projection_worker_count", lambda _count: 1)
    asyncio.run(projection.rebuild_flow_leaf_projection(cursor, source_key=source["source_key"], output_revision=500))
    values = [params for sql, params in cursor.calls if sql.startswith("insert into business_flow_projection_leaf_rows(")]
    assert len(values) == 1
    row = values[0]
    assert row[9] == "345 Morse" and row[11:14] == ("", root["recognized_project_state"], "345 Morse")
    assert row[14] == root["recognized_cost_code"] and row[17] == 1755.29 and row[20]
    assert row[22] == '{"contract_id":"manual-choice","amount_minor":175529}'
    expected_copy = b"".join(("\t".join(map(projection._copy_text_value, value)) + "\n").encode() for value in values)
    for name in ("_WORKER_ENGINE", "_WORKER_VENDOR_RESOLVER", "_WORKER_PROJECT_INDEX",
                 "_WORKER_PROJECT_IDENTITIES", "_WORKER_CANCEL_EVENT", "_WORKER_PROGRESS_VALUE"):
        monkeypatch.setattr(projection, name, getattr(projection, name))
    _, identities = projection._project_recognition_authority_from_rows(projects)
    projection._initialize_projection_worker(projects, [], [], [], identities)
    packed = {0: _pack_manual_projection_rows(rows)}
    initialized = projection._project_initialized_copy_lane([(0, source)], output_revision=500,
        manual_rows_by_index=packed)
    payload = projection._project_manual_copy_chunk(([(0, source)], projects, [], [], [], identities,
        500, None, None, packed))
    assert b"".join(initialized.chunks) == b"".join(payload.chunks) == expected_copy
    assert (source, rows) == original


def test_mapped_fragment_stays_ignored_and_complete_root_keeps_own_project_name():
    import business_api.flow_leaf_projection as projection

    source, rows, projects, _, project_id = retained_project_name_inputs("madrone")
    record = projection._record_from_source(source)
    index, identities = projection._project_recognition_authority_from_rows(projects)
    manual = _manual_projection_rows(source, record_id=record.record_id, manual_rows=rows, output_revision=500)
    allocation = {"source_item_id": "same-original-item", "contract_id": "chosen", "amount_minor": 4200000}
    manual = [replace(manual[0], contract_allocation=allocation)]
    automatic = replace(manual[0], project_name="1945 Park Ave", recognized_project_id="S0092",
        recognized_project_state="confirmed", recognized_project_name="1945 Park Ave, San Jose, CA 95126")
    result = _merge_manual_projection_rows([automatic], manual, source_bound=True,
        project_index=index, project_identities=identities)
    assert result[0].recognized_project_id == project_id
    assert result[0].project_name == manual[0].project_name and result[0].split_amount == 42000
    assert result[0].contract_allocation == allocation

    fragments = [replace(manual[0], row_id="ignored-fragment", level=3, parent_row_id="saved-group",
        recognized_project_id="", recognized_project_state="ignored", recognized_project_name="Excluded",
        contract_allocation={}), replace(manual[0], row_id="other-fragment", level=3, parent_row_id="saved-group",
        recognized_project_id="S0038", recognized_project_state="user", contract_allocation={})]
    result = _merge_manual_projection_rows([automatic], fragments, source_bound=True,
        project_index=index, project_identities=identities)
    excluded = next(row for row in result if row.row_id == "ignored-fragment")
    assert (excluded.recognized_project_id, excluded.recognized_project_state, excluded.recognized_project_name) == (
        "", "ignored", "Excluded")


def test_mismatched_legacy_tree_restores_priced_items_and_only_unambiguous_edits():
    source = {"amount": "100", "raw_json": {"_original_form": {"native_details": [
        {"source_item_id": k, "amount": amount} for k, amount in [("a", 20), ("b", 30), ("c", 50)]]}}}
    original = [leaf(row_id=k, recognized_project_id=project, split_amount=amount, is_user_modified=False,
                     contract_allocation={"source_item_id": "speed:record:" + k, "contract_id": "prior"})
                for k, project, amount in [("a", "P1", 20), ("b", "P2", 30), ("c", "P2", 50)]]
    saved = [leaf(row_id="old" + p, recognized_project_id=p, split_amount=0,
                  protected_fields=("recognized_cost_code",), recognized_cost_code_state="user",
                  recognized_cost_code="06-11-0010") for p in ("P1", "P2")]
    before = deepcopy((source, original, saved))
    result = _merge_manual_projection_rows(original, saved, native_source=source)
    assert [(r.recognized_cost_code, r.split_amount) for r in result] == [
        ("06-11-0010", 20), ("03-00-0000", 30), ("03-00-0000", 50)]
    assert result[0].contract_allocation["contract_id"] == ""
    assert result[0].contract_allocation["source_item_id"] == "speed:record:a"
    assert "manual_source_item_mapping_required" in result[1].warning_flags
    assert (source, original, saved) == before
    assert _merge_manual_projection_rows(original, saved, native_source=source) == result


def test_retained_whole_with_only_manual_code_follows_distinct_source_projects():
    from costflow.project_map import ProjectIndex

    root = leaf(level=0, split_amount=100, recognized_cost_code="manual-code",
        recognized_cost_code_state="user", protected_fields=("recognized_cost_code",),
        attribution_locked=True)
    parent = replace(root, is_leaf=False, is_user_modified=False, protected_fields=())
    children = [replace(parent, row_id=f"item-{pos}", parent_row_id=root.row_id, is_leaf=True,
        recognized_project_id=uid, split_amount=amount, recognized_cost_code="automatic-code",
        contract_allocation={"source_item_id": f"item-{pos}", "contract_id": "prior"})
        for pos, (uid, amount) in enumerate((("P1", 42), ("P2", 58)))]
    result = _merge_manual_projection_rows([parent, *children], [root], project_index=ProjectIndex([]))
    assert [(row.recognized_project_id, row.split_amount, row.recognized_cost_code) for row in result if row.is_leaf] == [
        ("P1", 42, "manual-code"), ("P2", 58, "manual-code")]
    assert all(not row.contract_allocation.get("contract_id") for row in result if row.is_leaf)
    assert [row.contract_allocation["source_item_id"] for row in result if row.is_leaf] == ["item-0", "item-1"]


def test_native_code_refreshes_unlocked_historical_fragments_without_moving_money():
    from business_api.flow_leaf_projection import _refresh_fragment_codes

    source = {"raw_json": {"_original_form": {"native_details": [
        {"source_item_id": "a", "code": "003-3110 Slab on grade Labor"}]}}}
    original = leaf(recognized_cost_code="03-31-0010", contract_allocation={
        "source_item_id": "speed:record:a", "source_work": {"expense_code": "03-31-0010"}})
    old = leaf(cost_code="003-3110", recognized_project_state="user", split_amount=20,
               warning_flags=("manual_source_item_mapping_required",))
    locked = replace(old, recognized_cost_code_state="user")
    result, unchanged = _refresh_fragment_codes(source, [original], [old, locked])
    assert (result.recognized_cost_code, result.split_amount) == ("03-31-0010", 20)
    assert result.contract_allocation["source_work"]["expense_code"] == "03-31-0010"
    assert unchanged == locked
