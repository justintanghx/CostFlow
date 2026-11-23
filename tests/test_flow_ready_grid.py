import copy
import json
from types import SimpleNamespace

import pytest

from costflow.services.flow_column_values import flow_json_default
from costflow.services.flow_ready_grid import FlowReadyGrid, FlowRowMetadata, ReadyGridRow, columns_for_storage
from costflow.services.flow_row_store import FlowFactPages, FlowValueDict, _FlowFactReference
from costflow.services.flow_selection_index import FlowSelectionIndex
from costflow.views.grid_columns import FlowGridRow


def test_deferred_facts_preserve_mapping_and_wire_content():
    decoded = []
    actual = FlowValueDict({"row_key": "a", "values": {"x": 1}, "field_mutations": {}})

    def read(number, _layouts):
        decoded.append(number)
        return {"a": actual}

    row = _FlowFactReference(FlowFactPages(read), 7, "a")
    assert row["row_key"] == "a" and row.get("row_key") == "a" and not decoded
    assert dict(row) == {**row} == row.copy() == actual
    assert list(row.items()) == list(actual.items())
    assert json.dumps(row, default=flow_json_default) == json.dumps(actual, default=flow_json_default)
    assert row == actual and actual == row and actual | row == row | actual == actual
    assert decoded == [7]


def test_ready_rows_materialize_only_requested_edits_and_keep_private_children():
    source = [FlowGridRow(row_id="r", record_id=4, level=0,
                          cells={"remark": "before"}, raw_cells={"remark": None}, cell_fg={"remark": "red"})]
    records = dict(columns_for_storage(source, [SimpleNamespace(key="remark")], None))
    calls = []

    def load(i):
        calls.append(i)
        return source[i], {"entity_id": "r", "field_revisions": {"remark": "4"}}

    from costflow.services.flow_search_projection import PackedFlowSearch

    packed = records.pop("search")
    assert PackedFlowSearch(packed, {"r": 0})["r"] == "before"
    with pytest.raises(ValueError):
        PackedFlowSearch(packed[:-1], {"r": 0})
    columns = json.loads(json.dumps(records))
    ready = FlowReadyGrid(columns.__getitem__, columns.keys(), ["r"], (("remark",), {"r": "before"}), load)
    base, leaf = ReadyGridRow(ready, 0), ReadyGridRow(ready, 0, "group")
    assert leaf.cells.search_text(("remark",)) == "before"
    assert base.cells["remark"] == "before" and leaf.raw_cells.get("remark", "missing") is None
    assert leaf.raw_cells.get("project_uid", "missing") == "missing"
    assert base.cell_fg == leaf.cell_fg == {"remark": "red"}
    assert not calls
    assert ready.is_flat()
    assert ready.header_choices([base], "remark") == (("before",), ("",))
    assert ready.header_choices([leaf], "remark") is None
    base.cell_backgrounds["remark"] = "red"
    assert ready.header_choices([base], "remark") is None
    meta = FlowRowMetadata(ready, {"r": 0})
    meta.alias(leaf.row_id, "r")
    cropped = meta.canonical_copy()
    assert leaf.row_id not in cropped and not calls
    cropped.alias(leaf.row_id, "r")
    assert cropped.copy()[leaf.row_id]["field_revisions"]["remark"] == "4"
    leaf.cells["remark"] = "new"
    assert leaf.cells["remark"] == "new" and base.cells["remark"] == source[0].cells["remark"] == "before"
    assert leaf.cells.search_text(("remark",)) is None
    leaf.cell_fg["remark"] = "blue"
    assert copy.deepcopy(leaf).cell_fg["remark"] == "blue"
    assert base.cell_fg["remark"] == "red" and calls == [0]


def test_selection_index_matches_only_direct_identity_overlaps():
    source = [SimpleNamespace(row_id=key) for key in ("A", "B", "C", "D")]
    tokens = {"A": {"p1"}, "B": {"p1", "p2"}, "C": {"p2"}, "D": {"p3"}}
    shared = FlowSelectionIndex.overlaps(source, lambda row: tokens[row.row_id])
    result = FlowSelectionIndex.restore(source, shared)
    assert result.selected_ranges(source, [(0, 0)], source[::-1]) == ((2, 3),)
    assert result.selected_ranges(source, [(1, 1)], source) == ((0, 2),)
    assert result.selected_ranges(source, [(2, 2)], [SimpleNamespace(row_id="unknown")]) is None
    with pytest.raises(ValueError):
        FlowSelectionIndex.restore(source, [[0, 4]])


def test_ready_financial_values_keep_wire_type_without_reading_edit_facts():
    from costflow.services.bounded_json import CanonicalJsonFloat

    amounts = [CanonicalJsonFloat(13.25), 13.25, None]
    rows = [FlowGridRow(row_id=str(i), record_id=i, level=0, cells={},
                        raw_cells={"flow_amount": value}) for i, value in enumerate(amounts)]
    records = dict(columns_for_storage(rows, [SimpleNamespace(key="flow_amount")], None, first_positions=[0]))
    records.pop("search")
    records = json.loads(json.dumps(records))
    ready = FlowReadyGrid(records.__getitem__, records.keys(), [r.row_id for r in rows], None,
                          lambda i: pytest.fail(f"financial read loaded edit facts at {i}"))
    assert not ready.columns
    assert ReadyGridRow(ready, 0).raw_cells["flow_amount"] == amounts[0]
    assert not ready.columns
    for i, original in enumerate(amounts):
        actual = ReadyGridRow(ready, i, "group").raw_cells["flow_amount"]
        assert type(actual) is type(original) and actual == original
    assert not ready.original
