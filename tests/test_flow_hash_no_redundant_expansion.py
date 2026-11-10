import json
from types import MappingProxyType

import pytest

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


def test_bounded_hash_uses_native_encoder_only_for_exact_float_bytes(monkeypatch):
    from costflow.services.bounded_json import CanonicalJsonEncoder, CanonicalJsonFloat

    calls = []
    original = CanonicalJsonEncoder.encode

    def observe(self, value):
        calls.append(value)
        return original(self, value)

    monkeypatch.setattr(CanonicalJsonEncoder, "encode", observe)
    marked = {"numbers": [CanonicalJsonFloat("1e-07"), CanonicalJsonFloat("-0.0")]}
    assert b"".join(canonical_json_parts(marked)) == json.dumps(
        marked, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    assert calls, "strictly parsed bounded facts should reuse the native encoder"
    calls.clear()
    ordinary = {"numbers": [1e-07, -0.0, float("nan"), float("inf")]}
    assert b"".join(canonical_json_parts(ordinary)) == json.dumps(
        ordinary, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    assert not calls, "unmarked floats must retain the original JSON byte contract"


@pytest.mark.parametrize("value", [2**100, {1: "value"}, "\ud800", (1, "汉字")])
def test_native_bounded_encoding_retains_standard_fallback(value):
    try:
        expected = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    except Exception as error:
        with pytest.raises(type(error)):
            b"".join(canonical_json_parts(value))
    else:
        assert b"".join(canonical_json_parts(value)) == expected


def test_bounded_encoder_does_not_admit_extra_native_types():
    from datetime import datetime

    with pytest.raises(TypeError):
        b"".join(canonical_json_parts({"time": datetime(2026, 11, 10)}))
