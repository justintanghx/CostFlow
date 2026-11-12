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
from tests.test_contract_projection_protection import leaf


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
    rows = persisted_group((40, 60))
    _, manual = source_rows(rows)
    automatic = fresh_rows(rows)
    manual[1] = replace(manual[1], row_id=automatic[1].row_id,
        contract_allocation={"source_item_id": "new-0", "amount_minor": 4000})
    automatic[-1] = replace(automatic[-1], recognized_project_id="different-project",
        recognized_cost_code="different-code")
    result = _merge_manual_projection_rows(automatic, manual)
    refreshed = next(row for row in result if row.row_id == manual[1].row_id)
    assert refreshed.recognized_project_id == "new-project"
    assert refreshed.recognized_cost_code == "new-code"
    assert refreshed.split_amount == 40 and refreshed.contract_allocation == manual[1].contract_allocation
    assert result[-1].recognized_project_id == "chosen-project"
    assert result[-1].recognized_cost_code == "old-code"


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
    expected = projection._merge_manual_projection_rows(fresh, manual,
        deleted_row_ids={row["row_id"] for row in rows if row["is_deleted"]}, source_bound=True)
    expected = projection.annotate_manual_source_amounts(expected, source["amount"])
    expected_copy = projection._projection_copy_batch(expected)
    monkeypatch.setattr(projection, "_WORKER_ENGINE", engine)
    monkeypatch.setattr(projection, "_WORKER_VENDOR_RESOLVER", resolver)
    monkeypatch.setattr(projection, "_WORKER_PROJECT_IDENTITIES", {})
    monkeypatch.setattr(projection, "_WORKER_CANCEL_EVENT", None)
    monkeypatch.setattr(projection, "_WORKER_PROGRESS_VALUE", None)
    actual = projection._project_initialized_copy_lane([(0, source)], output_revision=2,
                                                      manual_rows_by_index=packed)
    fallback = projection._project_manual_copy_chunk(([(0, source)], [], [], [], [], {},
                                                      2, engine, resolver, packed))
    assert actual == fallback == expected_copy
    assert len(expected) == (2 if deleted else 3)
    assert sum(row.split_amount for row in expected if row.is_leaf) == (40 if deleted else 100)
