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
