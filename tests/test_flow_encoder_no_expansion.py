import json

import pytest

from costflow.services.bounded_json import CanonicalJsonEncoder
from costflow.services.flow_column_values import flow_json_default
from costflow.services.flow_row_store import freeze_flow_value


def test_cache_row_encoder_does_not_expand_frozen_tree(monkeypatch):
    encoder = CanonicalJsonEncoder()

    def reject(*args):
        raise AssertionError("native preparation duplicated frozen row")

    monkeypatch.setattr(encoder, "_prepare", reject, raising=False)
    row = freeze_flow_value(
        {
            "values": {"remark": "中文\n", "a": -0.0, "b": 1e-7},
            "empty": [],
            "deep": {"level": {"leaf": "x"}},
        }
    )
    assert (
        encoder.encode(row)
        == json.dumps(
            row,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            default=flow_json_default,
        ).encode()
    )


def test_canonical_hash_does_not_trust_shallow_readonly_containers():
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from costflow.services.flow_row_store import FlowRowStore, FlowValueDict

    child = {"permission": "read"}
    store = FlowRowStore({}, [FlowValueDict({"row_key": "id", "extra": child})])
    payload = {"rows": store, "metadata": {"permission": "read"}}
    first = canonical_snapshot_content_hash(payload)
    child["permission"] = "write"
    second = canonical_snapshot_content_hash(payload)
    assert second != first
    payload["metadata"]["permission"] = "none"
    assert canonical_snapshot_content_hash(payload) != second
    with pytest.raises(TypeError):
        store.append(store[0])
    with pytest.raises(TypeError):
        store[0].update(extra={})


def test_canonical_hash_rechecks_external_column_layout_and_cells():
    from types import MappingProxyType

    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from costflow.services.flow_column_values import FlowColumnValues
    from costflow.services.flow_row_store import FlowRowStore, FlowValueDict

    layout = {"left": 0, "right": 1}
    cells = ["one", "two"]
    row = FlowValueDict(
        {"row_key": "id", "values": FlowColumnValues(MappingProxyType(layout), cells)}
    )
    store = FlowRowStore({}, [row])
    payload = {"rows": store}
    first = canonical_snapshot_content_hash(payload)
    layout["new-left"] = layout.pop("left")
    second = canonical_snapshot_content_hash(payload)
    assert first != second
    cells[0] = "changed"
    assert canonical_snapshot_content_hash(payload) != second


def test_parsed_bindings_encode_without_temporary_frozen_descriptors(monkeypatch):
    from costflow.services.bounded_json import CanonicalJsonFloat
    from costflow.services.flow_row_store import FlowEditBindings

    pytest.importorskip("orjson")
    template = freeze_flow_value({
        "descriptor": {"operation": "set", "field_key": "remark", "extra": "保留\n"},
        "payload": {"field_key": "remark", "overridden": "old"},
    })
    variable = freeze_flow_value({
        "overridden": "new", "nested": [None, True, 1, CanonicalJsonFloat(-0.0),
                                         CanonicalJsonFloat(1e-7), "文字"],
    })
    bindings = FlowEditBindings({"remark": (template, "row-1", 7, variable)})
    expected = json.dumps(bindings, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode()

    def reject(*args):
        raise AssertionError("encoder created an intermediate frozen descriptor")

    monkeypatch.setattr(FlowEditBindings, "__getitem__", reject)
    assert CanonicalJsonEncoder(parsed_floats=True).encode(bindings) == expected


def test_parsed_bindings_do_not_memoize_mutable_children():
    from costflow.services.flow_row_store import FlowEditBindings, FlowValueDict

    nested = {"permission": "read"}
    template = FlowValueDict({"descriptor": {"operation": "set"}, "payload": {}})
    variable = FlowValueDict({"nested": nested})
    bindings = FlowEditBindings({"remark": (template, "row-1", 1, variable)})
    encoder = CanonicalJsonEncoder(parsed_floats=True)
    first = encoder.encode(bindings)
    nested["permission"] = "write"
    second = encoder.encode(bindings)
    assert first != second
    assert second == json.dumps(bindings, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False).encode()


def test_parsed_binding_subclasses_keep_their_public_mapping_contract():
    from costflow.services.flow_row_store import FlowEditBindings

    class CustomBindings(FlowEditBindings):
        def __getitem__(self, key):
            return {"custom": "visible"}

    value = CustomBindings({"remark": ({"descriptor": {}, "payload": {}}, "id", 1, {})})
    assert CanonicalJsonEncoder(parsed_floats=True).encode(value) == (
        b'{"remark":{"custom":"visible"}}'
    )
