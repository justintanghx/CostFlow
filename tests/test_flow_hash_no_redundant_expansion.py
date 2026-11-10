from types import MappingProxyType

from costflow.services.bounded_json import canonical_json_parts, small_json_subtree
from costflow.services.cloud_runtime import _canonical_flow_row_bytes
from costflow.services.flow_column_values import FlowColumnValues
from costflow.services.flow_row_store import FlowEditBindings, FlowValueDict, freeze_flow_value


def _bindings():
    template = freeze_flow_value(
        {
            "descriptor": {"operation": "upsert", "entity_type": "split_row"},
            "payload": {"field_key": "remark"},
        }
    )
    return FlowEditBindings(
        {"remark": (template, "id", "1", freeze_flow_value({"new_value": "中文"}))}
    )


def test_bound_probe_does_not_materialize_shared_edit_routes(monkeypatch):
    bindings = _bindings()

    def unexpected(*args):
        raise AssertionError("bound probe expanded a complete authority descriptor")

    monkeypatch.setattr(FlowEditBindings, "__getitem__", unexpected)
    assert small_json_subtree(bindings, max_nodes=4096)


def test_legacy_business_hash_does_not_copy_unrelated_columns(monkeypatch):
    values = {"remark": "中文", "amount": 2.5, **{f"unused_{n}": n for n in range(100)}}
    expected = _canonical_flow_row_bytes({"row_key": "id", "values": values})
    compact = FlowColumnValues(
        MappingProxyType({key: n for n, key in enumerate(values)}), tuple(values.values())
    )

    def unexpected(*args):
        raise AssertionError("business hash copied every column")

    monkeypatch.setattr(FlowColumnValues, "__iter__", unexpected)
    assert (
        _canonical_flow_row_bytes(FlowValueDict({"row_key": "id", "values": compact})) == expected
    )


def test_compact_route_bound_keeps_exact_bytes_and_rechecks_variable_children():
    import json

    from costflow.services.flow_column_values import flow_json_default

    bindings = _bindings()
    payload = [FlowValueDict({"field_mutations": bindings}) for _ in range(20)]
    expected = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=flow_json_default,
    ).encode()
    assert b"".join(canonical_json_parts(payload)) == expected
    assert not small_json_subtree(bindings, chunk_bytes=20, max_nodes=4096)
    assert not small_json_subtree(bindings, max_nodes=2)


def test_flow_cache_float_parser_preserves_exact_index_and_logical_hash(tmp_path):
    from costflow.services.bounded_json import CanonicalJsonFloat
    from costflow.services.cloud_runtime import (
        VerifiedSnapshotStore,
        canonical_snapshot_content_hash,
    )
    from tests.test_cloud_runtime import _block_envelope, _Protector

    envelope = _block_envelope(row_count=3, fractional=True)
    cache = VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    cache.activate_page(envelope)
    loaded = cache.load_current(envelope.manifest.scope)
    assert loaded is not None
    assert type(loaded.payload["rows"][0]["values"]["split_amount"]) is CanonicalJsonFloat
    assert (
        loaded.payload["rows"].bucket_index.manifest()
        == envelope.payload["rows"].bucket_index.manifest()
    )
    assert canonical_snapshot_content_hash(loaded.payload) == envelope.manifest.content_hash
