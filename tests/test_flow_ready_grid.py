import copy
import json
from types import SimpleNamespace

import pytest

from costflow.services.flow_column_values import flow_json_default
from costflow.services.flow_ready_grid import (
    FlowReadyGrid,
    FlowRowMetadata,
    ReadyGridRow,
    columns_for_storage,
)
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


def test_packed_search_uses_display_order_and_private_edits_fall_back():
    from costflow.services.flow_search_projection import PackedFlowSearch

    keys = ("code", "remark")
    rows = [
        FlowGridRow("a", 1, 0, cells={"code": "AA", "remark": "末 AA aa"}),
        FlowGridRow("b", 2, 0, cells={"code": "末", "remark": ""}),
    ]
    records = dict(columns_for_storage(rows, [SimpleNamespace(key=key) for key in keys], None))
    index = PackedFlowSearch(records.pop("search"), {"a": 0, "b": 1})
    records = json.loads(json.dumps(records))
    ready = FlowReadyGrid(records.__getitem__, records, ["a", "b"], (keys, index), lambda i: (rows[i], {}))
    leaf_b, leaf_a = ReadyGridRow(ready, 1, "G"), ReadyGridRow(ready, 0, "G")
    result = []
    assert leaf_b.append_search_matches(keys, "末".encode(), result, 0)
    assert leaf_a.append_search_matches(keys, "末".encode(), result, 2)
    assert result == [0, 3]
    result.clear()
    assert leaf_a.append_search_matches(keys, b"aa", result, 2)
    assert result == [2, 3] and not ready.original
    leaf_a.cells["remark"] = "private"
    assert not leaf_a.append_search_matches(keys, b"aa", [], 2)
    assert not leaf_b.append_search_matches(keys[::-1], b"aa", [], 0)


def test_editor_values_use_the_accessed_rows_fact_page_and_do_not_split_shared_paint_styles():
    rows = [FlowGridRow(row_id=str(i), record_id=i, level=0, cells={"remark": "visible"},
                        semantic_edit_values={"remark": str(i)}, cell_fg={"remark": "blue"}) for i in range(3)]
    fields = dict(columns_for_storage(rows, [SimpleNamespace(key="remark")], None))
    fields.pop("search")
    assert len(fields["style"][0]) == 1
    loaded = []

    def load(position):
        loaded.append(position)
        return rows[position], {}

    ready = FlowReadyGrid(fields.__getitem__, fields, [r.row_id for r in rows], None, load)
    leaf = ReadyGridRow(ready, 2, "group")
    assert leaf.cells["remark"] == "visible" and leaf.cell_fg == {"remark": "blue"} and not loaded
    assert leaf.semantic_edit_values == {"remark": "2"} and loaded == [2]
    leaf.semantic_edit_values["remark"] = "private"
    assert ready.concrete(2)[0].semantic_edit_values["remark"] == "2"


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
