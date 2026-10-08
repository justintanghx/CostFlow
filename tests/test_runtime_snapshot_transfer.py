import gzip
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from business_api.models import RuntimeSnapshotEnvelope
from business_api.read_models import ReadModelUnavailable
from business_api.runtime_snapshot_transfer import (
    CHUNK_BYTES,
    PAYLOAD_GZIP_KEY,
    _envelope_parts,
    encode_published_payload,
    published_snapshot_response,
)
from costflow.services.cloud_runtime import canonical_snapshot_content_hash


@pytest.mark.parametrize("fields", [(), ("null",), ("absent",), ("z", "null", "absent", "a")])
def test_column_projection_preserves_null_missing_and_reuses_layout_without_cell_lookups(monkeypatch, fields):
    from business_api.runtime_snapshot_transfer import _flow_column_array
    from costflow.services.flow_column_values import FlowColumnValues, pack_flow_values

    layouts, projections = {}, {}
    source = {"a": "中文", "null": None, "z": False}
    packed = pack_flow_values(source, layouts)
    expected = _flow_column_array(fields, source, {})

    def forbidden(*args):
        raise AssertionError("column projection repeated a per-cell mapping lookup")

    monkeypatch.setattr(FlowColumnValues, "__getitem__", forbidden)
    for _ in range(2):
        assert _flow_column_array(fields, packed, projections) == expected
    assert len(projections) == 1


def test_column_projection_layout_cache_is_bounded_and_does_not_mix_field_positions():
    from business_api.runtime_snapshot_transfer import _flow_column_array
    from costflow.services.flow_column_values import pack_flow_values

    projections = {}
    fields = ("a", "b", "missing")
    for index in range(300):
        source = {("a" if index % 2 else "b"): index, f"extra-{index}": True}
        packed = pack_flow_values(source, {})
        assert _flow_column_array(fields, packed, projections) == _flow_column_array(fields, source, {})
    assert len(projections) == 256


@pytest.mark.parametrize("variant", ["ordinary", "unknown", "null-option", "nested"])
def test_server_compact_routes_preserve_descriptors_and_unknown_extensions(variant):
    from copy import deepcopy

    from business_api.runtime_snapshot_transfer import compact_flow_edit_routes
    from costflow.services.flow_row_store import FlowEditBindings

    route = {"operation": "update", "entity_type": "split_row", "entity_id": "leaf-a",
             "field_key": "remark", "expected_revision": 3,
             "payload": {"field_key": "remark", "project_id": "project-a"}}
    if variant == "unknown":
        route["future_extension"] = {"enabled": True}
    elif variant == "null-option":
        route["options_source"] = None
    elif variant == "nested":
        route["payload"]["context"] = {"flags": [True, 1, -0.0]}
    source = {"remark": route}
    original = deepcopy(source)
    compact = compact_flow_edit_routes(source, {})
    assert json.dumps(compact, sort_keys=True) == json.dumps(original, sort_keys=True)
    if variant in {"unknown", "null-option"}:
        assert compact is source
    else:
        assert isinstance(compact, FlowEditBindings)
        route["payload"]["project_id"] = "changed"
        if variant == "nested":
            route["payload"]["context"]["flags"].append(False)
        assert compact == original


@pytest.mark.parametrize("value,expected", [(1, "1"), ("2", "2"), ("flow:17:900", "17")])
def test_flow_data_revision_excludes_only_a_valid_notification_cursor(value, expected):
    from business_api.runtime_snapshot_transfer import flow_projection_data_revision

    assert flow_projection_data_revision(value) == expected


@pytest.mark.parametrize("value", [None, True, 0, "flow:1:invalid", "flow:1:2:3", " 1", "1 ", "flow:0:2"])
def test_flow_data_revision_rejects_ambiguous_generation(value):
    from business_api.runtime_snapshot_transfer import flow_projection_data_revision

    with pytest.raises(ReadModelUnavailable, match="revision is malformed"):
        flow_projection_data_revision(value)


def test_stream_compression_coalesces_small_parts_with_bounded_input(monkeypatch):
    import business_api.runtime_snapshot_transfer as transfer

    make_encoder = transfer.zlib.compressobj
    input_sizes = []

    class CountedEncoder:
        def __init__(self, **kwargs):
            self.encoder = make_encoder(**kwargs)

        def compress(self, data):
            input_sizes.append(len(data))
            return self.encoder.compress(data)

        def flush(self):
            return self.encoder.flush()

    monkeypatch.setattr(transfer.zlib, "compressobj", CountedEncoder)
    parts = [b'"value":', b'123,'] * 40000 + [b'x' * (transfer.CHUNK_BYTES * 2 + 3)]
    encoded = b"".join(transfer._compressed(iter(parts)))
    expected = b"".join(parts)
    assert gzip.decompress(encoded) == expected
    assert max(input_sizes) <= transfer.CHUNK_BYTES
    assert len(input_sizes) == (len(expected) + transfer.CHUNK_BYTES - 1) // transfer.CHUNK_BYTES


def test_project_canonical_encoder_combines_exact_hash_and_gzip_without_changing_generic():
    import hashlib

    from business_api.runtime_snapshot_transfer import encode_project_facts, preencode_project_json
    from costflow.services.project_facts import project_facts_content_hash

    directory = [{"z": "中文😀\n\"\\", "a": [-0.0, 1e-7, 1e21, 2**80, None, True]}] * 300
    payload = {"z": directory, "nested": {"preferences": {"owner": "business"}}, "a": {"z": 2, "a": 1},
               "preferences": {"owner": "private"}}
    business = {key: value for key, value in payload.items() if key != "preferences"}
    expected = json.dumps(business, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    generic = encode_published_payload(payload)
    shared = preencode_project_json([directory])
    encoded, digest = encode_project_facts(payload, shared_subtrees=shared)
    assert gzip.decompress(encoded) == expected
    assert digest == hashlib.sha256(expected).hexdigest() == project_facts_content_hash(payload)
    assert encode_project_facts(payload) == (encoded, digest)
    assert encode_published_payload(payload) == generic
    assert gzip.decompress(generic) != expected


def test_project_canonical_cache_cannot_reuse_unproven_generic_parts():
    from business_api.runtime_snapshot_transfer import encode_project_facts, preencode_shared_json

    value = {"z": 2, "a": 1}
    with pytest.raises(TypeError, match="canonical"):
        encode_project_facts({"value": value}, shared_subtrees=preencode_shared_json([value]))


def test_project_encoder_reports_existing_exact_raw_size_without_a_second_pass(monkeypatch):
    from business_api import runtime_snapshot_transfer as transfer

    payload = {"long": "中文" * 10000, "preferences": {"private": "x" * 50000}}
    expected = transfer.encode_project_facts(payload)
    original = transfer._bounded_json_parts
    passes = []

    def observed(value, seen, *args, **kwargs):
        if not seen:
            passes.append(1)
        yield from original(value, seen, *args, **kwargs)

    monkeypatch.setattr(transfer, "_bounded_json_parts", observed)
    encoded, digest, raw_bytes = transfer.encode_project_facts(payload, include_size=True)
    assert (encoded, digest) == expected
    assert raw_bytes == len(gzip.decompress(encoded))
    assert raw_bytes > 10 * len(encoded)  # Capacity cannot use this compressed size.
    assert passes == [1]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "\ud800", object()])
def test_project_canonical_encoder_rejects_invalid_values(bad):
    from business_api.runtime_snapshot_transfer import encode_project_facts

    with pytest.raises((TypeError, ValueError, UnicodeEncodeError)):
        encode_project_facts({"long": [0] * 500, "bad": bad})


def test_project_canonical_encoder_keeps_byte_caps_and_string_key_boundary(monkeypatch):
    from business_api import runtime_snapshot_transfer as transfer

    writes = []
    original = gzip.GzipFile.write
    encode_json = transfer._canonical_json
    encoded_parts = []

    def measured(stream, value):
        writes.append(len(value))
        return original(stream, value)

    def bounded_json(value):
        part = encode_json(value)
        encoded_parts.append(len(part))
        assert len(part) <= min(transfer.CHUNK_BYTES, 64 * 1024)
        return part

    monkeypatch.setattr(gzip.GzipFile, "write", measured)
    monkeypatch.setattr(transfer, "_canonical_json", bounded_json)
    monkeypatch.setattr(transfer, "CHUNK_BYTES", 128)
    directory = [{"z": "中文😀" * 40, "a": index} for index in range(300)]
    shared = transfer.preencode_project_json([directory], max_bytes=1024)
    assert sum(len(part) for _, parts in shared.values() for part in parts) <= 1024
    transfer.encode_project_facts({"directory": directory}, shared_subtrees=shared)
    assert max(writes) <= 128
    assert encoded_parts
    for mapping in ({2: "two", 10: "ten"}, {"a": 1, 2: "two"}):
        with pytest.raises(TypeError, match="string"):
            transfer.encode_project_facts({"value": mapping})
    cycle = []
    cycle.append(cycle)
    with pytest.raises(ValueError, match="Circular"):
        transfer.encode_project_facts({"value": cycle})
    monkeypatch.setattr(transfer, "MAX_JSON_BYTES", 20)
    with pytest.raises(ReadModelUnavailable, match="JSON"):
        transfer.encode_project_facts({"directory": directory}, shared_subtrees=shared)
    monkeypatch.setattr(transfer, "MAX_JSON_BYTES", 512 * 1024 * 1024)
    monkeypatch.setattr(transfer, "MAX_ENCODED_BYTES", 10)
    with pytest.raises(ReadModelUnavailable, match="transfer"):
        transfer.encode_project_facts({"directory": directory}, shared_subtrees=shared)


@pytest.mark.parametrize("encoding", ["gzip", "identity", "gzip;q=0", "br, gzip;q=0.8"])
def test_published_transfer_keeps_exact_rows_hash_and_request_owner(encoding):
    original = {"rows": [{"values": {"supplier": "供应商 A", "amount": 12.35, "note": "\\\"\n"}}],
                "preferences": {"stale_owner": "must not be retained"}, "projection_revision": "17"}
    encoded = encode_published_payload(original)
    assert "preferences" not in json.loads(gzip.decompress(encoded))
    digest = canonical_snapshot_content_hash(original)
    app = FastAPI()

    @app.get("/snapshot")
    def snapshot(request: Request, owner: str):
        envelope = RuntimeSnapshotEnvelope(view_key="cost_code", scope_key="p1", revision="17",
            content_hash=digest, event_sequence=23, state="ready", presentation_contract_version="v3", payload=None)
        return published_snapshot_response(envelope, {PAYLOAD_GZIP_KEY: encoded, "preferences": {"owner": owner}},
                                           accept_encoding=request.headers["accept-encoding"])

    with TestClient(app) as client:
        for owner in ("alice", "bob"):
            response = client.get("/snapshot", params={"owner": owner}, headers={"Accept-Encoding": encoding})
            assert response.status_code == 200
            expected_encoding = "gzip" if encoding in {"gzip", "br, gzip;q=0.8"} else None
            assert response.headers.get("content-encoding") == expected_encoding
            body = response.json()
            assert body["payload"]["rows"] == original["rows"]
            assert body["payload"]["preferences"] == {"owner": owner}
            assert canonical_snapshot_content_hash(body["payload"]) == body["content_hash"] == digest
            assert body["event_sequence"] == 23
            assert response.headers["cache-control"] == "private, no-store"


def test_large_encoded_rows_are_expanded_in_bounded_chunks():
    original = {"rows": [{"note": "数据" * 1000} for _ in range(1000)]}
    encoded = encode_published_payload(original)
    sizes = [len(part) for part in _envelope_parts({"revision": "17"}, encoded, {})]
    assert len(sizes) > 10 and max(sizes) <= CHUNK_BYTES
    assert len(encoded) < 100_000


@pytest.mark.parametrize("limit", ["MAX_JSON_BYTES", "MAX_ENCODED_BYTES"])
def test_publication_rejects_transfer_capacity_before_returning_partial_json(monkeypatch, limit):
    import business_api.runtime_snapshot_transfer as transfer

    monkeypatch.setattr(transfer, limit, 20)
    with pytest.raises(ReadModelUnavailable, match="bounded byte capacity"):
        encode_published_payload({"rows": [{"note": "long value" * 20}]})


def test_large_fact_containers_use_small_c_encoded_subtrees(monkeypatch):
    original = {"facts": {"source_records": [{"name": "供应商😀", "amount": 1.25} for _ in range(300)],
        "authority": {"cost_code": {f"row-{i}": {"field_mutations": {"amount": {"id": i, "revision": 1}}}
                                    for i in range(300)}}}}
    expected = json.dumps(original, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    def forbidden_python_tokens(*_args, **_kwargs):
        raise AssertionError("large publication must not generate millions of Python JSON tokens")

    monkeypatch.setattr(json.encoder, "_make_iterencode", forbidden_python_tokens)
    assert gzip.decompress(encode_published_payload(original)) == expected


def test_long_string_and_keys_preserve_exact_json_and_bounded_writes(monkeypatch):
    import business_api.runtime_snapshot_transfer as transfer

    sizes = []
    write = gzip.GzipFile.write

    def measured_write(stream, data):
        sizes.append(len(data))
        return write(stream, data)

    monkeypatch.setattr(gzip.GzipFile, "write", measured_write)
    monkeypatch.setattr(transfer, "CHUNK_BYTES", 128)
    long_text = '中文😀\\"\n\r\t\u0000' * 100
    original = {long_text: long_text, "rows": list(range(100)), 7: False, None: True, 1.25: None,
                "preferences": {"owner": "exclude"}}
    expected = json.dumps({key: value for key, value in original.items() if key != "preferences"},
                          ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    assert gzip.decompress(encode_published_payload(original)) == expected
    assert len(sizes) > 10 and max(sizes) <= 128


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -float("inf")])
def test_publication_still_rejects_nonfinite_values_and_keys(invalid):
    with pytest.raises(ValueError):
        encode_published_payload({"rows": list(range(300)), "invalid": invalid})
    with pytest.raises(ValueError):
        encode_published_payload({"rows": list(range(300)), invalid: 1})


def test_publication_still_rejects_cycles_and_unsupported_keys():
    loop = []
    loop.append(loop)
    with pytest.raises(ValueError, match="Circular reference"):
        encode_published_payload({"rows": loop})
    with pytest.raises(TypeError):
        encode_published_payload({"rows": list(range(300)), ("not", "a", "key"): 1})
    mapping = {}
    mapping["self"] = mapping
    with pytest.raises(ValueError, match="Circular reference"):
        encode_published_payload({"rows": mapping})
    with pytest.raises(TypeError):
        encode_published_payload({"rows": [{"unsupported": object()}]})


def test_shared_child_is_encoded_twice_without_becoming_a_false_cycle():
    shared = {"values": list(range(300))}
    original = {"a": shared, "b": shared}
    assert json.loads(gzip.decompress(encode_published_payload(original))) == original


@pytest.mark.parametrize("stored_count", [1, 500])
def test_mapping_subclass_keeps_its_json_items_and_encoder_byte_bound(monkeypatch, stored_count):
    import business_api.runtime_snapshot_transfer as transfer

    class Rows(dict):
        def items(self):
            return [("effective", "中文😀" * 100)]

    original = {"rows": Rows({f"stored-{index}": index for index in range(stored_count)})}
    expected = json.dumps(original, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    original_json = transfer._json

    def bounded_json(value):
        data = original_json(value)
        assert len(data) <= 128
        return data

    monkeypatch.setattr(transfer, "CHUNK_BYTES", 128)
    monkeypatch.setattr(transfer, "_json", bounded_json)
    assert gzip.decompress(encode_published_payload(original)) == expected


@pytest.mark.parametrize("container", [dict, list, tuple])
def test_flat_scalar_facts_use_one_bounded_c_call(monkeypatch, container):
    import business_api.runtime_snapshot_transfer as transfer

    values = ["中文😀\\\"\n", 12, -1.25, True, None] * 100
    flat = dict(enumerate(values)) if container is dict else container(values)
    if container is dict:
        flat = {str(key): value for key, value in flat.items()}
    original = {"facts": flat}
    expected = json.dumps(original, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    original_json, encoded_containers = transfer._json, []

    def bounded_json(value):
        data = original_json(value)
        assert len(data) <= min(CHUNK_BYTES, 64 * 1024)
        if value is flat:
            encoded_containers.append(value)
        return data

    monkeypatch.setattr(transfer, "_json", bounded_json)
    assert gzip.decompress(encode_published_payload(original)) == expected
    assert len(encoded_containers) == 1, "flat payment/code facts should not encode every scalar separately"


@pytest.mark.parametrize("kind", ["too_many", "escaped", "nested"])
def test_flat_container_lookahead_falls_back_at_resource_boundaries(monkeypatch, kind):
    import business_api.runtime_snapshot_transfer as transfer

    flat = {"too_many": list(range(1025)), "escaped": ["\u0000" * 100] * 500,
            "nested": [{"amount": index} for index in range(500)]}[kind]
    original, original_json = {"facts": flat}, transfer._json
    expected = json.dumps(original, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    def bounded_json(value):
        assert value is not flat, "lookahead must stop at its scalar count, byte, or nesting bound"
        data = original_json(value)
        assert len(data) <= min(CHUNK_BYTES, 64 * 1024)
        return data

    monkeypatch.setattr(transfer, "_json", bounded_json)
    assert gzip.decompress(encode_published_payload(original)) == expected


def test_flat_scalar_fast_path_preserves_nonfinite_rejection():
    with pytest.raises(ValueError):
        encode_published_payload({"facts": [0] * 499 + [float("nan")]})


@pytest.mark.parametrize("byte_limit", [128, 65536])
@pytest.mark.parametrize("node_limit", [256, 4096])
def test_nested_scalar_arrays_preserve_exact_bytes_and_allocation_bound(monkeypatch, byte_limit, node_limit):
    import business_api.runtime_snapshot_transfer as transfer

    # Compact row arrays mix scalar values, nested authority bindings, shared
    # children and long escaped text. Exercise the actual streaming encoder.
    cells = ["中文😀\\\"\n", -123, -0.0, True, None] * 80
    original = {"type": "rows", "rows": [[cells, cells, {"revision": 7}, "\u0000" * 12000]]}
    expected = json.dumps(original, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    original_json = transfer._json

    def bounded_json(value):
        encoded = original_json(value)
        assert len(encoded) <= byte_limit
        return encoded

    monkeypatch.setattr(transfer, "CHUNK_BYTES", byte_limit)
    monkeypatch.setattr(transfer, "_json", bounded_json)
    actual = b"".join(transfer._bounded_json_parts(original, set(), max_nodes=node_limit))
    assert actual == expected


def test_real_authority_publication_bounds_bytes_without_visiting_every_mapping_key(monkeypatch):
    """Guard the measured CPU regression without a machine-dependent time limit."""
    import cProfile

    import business_api.runtime_snapshot_transfer as transfer
    from business_api.project_facts_publication import _authority
    from costflow.services.project_facts import pack_project_facts
    from tests.test_project_fact_views import _fixture

    leaf_count = 250
    base, bundle = _fixture()
    template = base["flows"][0]
    base["flows"] = [{**template, "source_key": "synthetic", "record_key": f"flow-{index}",
                      "record_id": index, "row_id": f"leaf-{index}"} for index in range(leaf_count)]
    native = {**bundle["presentation_context"]["native"], "project_id": "project-1",
              "project_ids": ["project-1"], "projection_revision": "9"}
    authority = _authority(base, native=native, masters=[], candidates={})
    facts = pack_project_facts(base, org_id="local", project_id="project-1", revision=9,
                              component_revisions=bundle["component_revisions"], authority=authority,
                              presentation_context={"native": native})
    expected = json.dumps(facts, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    original_json = transfer._json

    def bounded_json(value):
        encoded = original_json(value)
        assert len(encoded) <= min(CHUNK_BYTES, 64 * 1024), "a C encoder call must remain bounded"
        return encoded

    monkeypatch.setattr(transfer, "_json", bounded_json)
    profile = cProfile.Profile()
    with profile:
        encoded = encode_published_payload(facts)
    assert gzip.decompress(encoded) == expected
    visits = sum(entry.callcount for entry in profile.getstats()
                 if isinstance(entry.code, str) and "'pop' of 'list'" in entry.code)
    # The shipping descriptors repeat the same field names at every row.
    # Their byte bounds need no separate Python work item for every key.
    assert visits < 200 * leaf_count, f"publication performed {visits} Python subtree visits"


def test_shared_directory_fragments_keep_exact_json_without_reencoding_each_row(monkeypatch):
    from copy import deepcopy

    import business_api.runtime_snapshot_transfer as transfer

    directory = [{"project_id": f"project-{index}", "name": f"项目 {index}"} for index in range(300)]
    shared = transfer.preencode_shared_json([directory])
    changed = deepcopy(directory)
    changed[0]["name"] = "New revision"
    payload = {"scope": {"projects": directory}, "picker": {"projects": directory}, "changed": changed,
               "preferences": {"owner": "excluded"}}
    expected = json.dumps({key: value for key, value in payload.items() if key != "preferences"},
                          ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    directory_ids = {id(row) for row in directory}
    original_json = transfer._json

    def bounded_json(value):
        assert id(value) not in directory_ids, "a transaction's unchanged directory was encoded again"
        encoded = original_json(value)
        assert len(encoded) <= min(CHUNK_BYTES, 64 * 1024)
        return encoded

    monkeypatch.setattr(transfer, "_json", bounded_json)
    for _ in range(2):
        assert gzip.decompress(encode_published_payload(payload, shared_subtrees=shared)) == expected
    assert directory[0]["name"] == "项目 0"


def test_shared_fragment_capacity_falls_back_without_retaining_unbounded_raw_json():
    import business_api.runtime_snapshot_transfer as transfer

    first, second = ["first" * 100], ["second" * 100]
    shared = transfer.preencode_shared_json([first, first, second], max_bytes=800)
    assert set(shared) == {id(first)}
    assert shared[id(first)][0] is first
    assert sum(len(part) for _, parts in shared.values() for part in parts) <= 800
    assert transfer.preencode_shared_json([first], max_bytes=0) == {}
    payload = {"first": first, "second": second}
    assert json.loads(gzip.decompress(encode_published_payload(payload, shared_subtrees=shared))) == payload


def test_shared_fragments_coalesce_small_tokens_into_bounded_byte_chunks():
    import business_api.runtime_snapshot_transfer as transfer

    directory = list(range(30000))
    shared = transfer.preencode_shared_json([directory])
    parts = shared[id(directory)][1]
    encoded = json.dumps(directory, separators=(",", ":")).encode("utf-8")
    assert b"".join(parts) == encoded
    assert max(map(len, parts)) <= 64 * 1024
    assert len(parts) == (len(encoded) + 64 * 1024 - 1) // (64 * 1024)


@pytest.mark.parametrize("limit", ["MAX_JSON_BYTES", "MAX_ENCODED_BYTES"])
def test_shared_fragments_still_count_toward_total_transfer_limits(monkeypatch, limit):
    import business_api.runtime_snapshot_transfer as transfer

    directory = [{"name": "long directory value" * 30} for _ in range(300)]
    shared = transfer.preencode_shared_json([directory])
    monkeypatch.setattr(transfer, limit, 20)
    with pytest.raises(ReadModelUnavailable, match="bounded byte capacity"):
        encode_published_payload({"directory": directory}, shared_subtrees=shared)


def test_flow_bundle_stream_roundtrip_preserves_missing_null_and_nested_values():
    import hashlib

    from business_api.runtime_snapshot_transfer import _compressed, _flow_bundle_parts

    payload = {"view_key": "flow", "complete": True, "total_count": 2,
        "preferences": {"hidden": ["remark"]}, "candidate_sources": {"vendor": ["供应商"]},
        "rows": [
            {"row_key": "r1", "revision": 1, "values": {"amount": 1.25, "remark": "中文\n😀", "nullable": None}},
            {"row_key": "r2", "values": {"amount": -2, "nested": {"raw": [0, False, ""]}}},
        ]}
    metadata = {"full_content_hash": "a" * 64, "revision": "1", "scope_key": "p1"}
    raw = gzip.decompress(b"".join(_compressed(_flow_bundle_parts(metadata, payload))))
    lines = raw.splitlines(keepends=True)
    frames = [json.loads(line) for line in lines]
    header, dictionary, *rest = frames
    assert header["protocol"] == "flow_bundle.v1"
    assert rest[-1]["bucket_manifest"]["schema"] == "flow_bucket_root.v1"
    assert {key: value for key, value in rest[-1].items() if key != "bucket_manifest"} == {"type": "end", "actual_rows": 2, "complete": True,
        "full_content_hash": "a" * 64, "body_sha256": hashlib.sha256(b"".join(lines[:-1])).hexdigest()}
    rows = []
    for frame in rest[:-1]:
        for row_values, values, missing, missing_values, row_refs, value_refs, edits in frame["rows"]:
            row = {key: row_values[i] for i, key in enumerate(header["row_fields"]) if i not in missing}
            row["values"] = {key: values[i] for i, key in enumerate(header["value_fields"]) if i not in missing_values}
            assert row_refs == value_refs == [] and edits is None
            rows.append(row)
    assert {**dictionary["payload_metadata"], "rows": rows} == payload
    assert [frame["type"] for frame in frames] == ["header", "dictionary", "rows", "rows", "end"]


@pytest.mark.parametrize("mode", ["complete", "disconnect", "headers_disconnect", "asgi_disconnect", "failure"])
def test_live_flow_encoding_starts_before_completion_and_retains_shared_cache(monkeypatch, mode):
    import asyncio
    import threading

    from starlette.concurrency import run_in_threadpool

    import business_api.runtime_snapshot_transfer as transfer
    from business_api.runtime_snapshot_cache import RuntimeSnapshotCache
    from costflow.services.flow_bundle import FlowBundleError, read_flow_bundle
    from tests.test_flow_bundle import _profile_fixture

    metadata, payload = _profile_fixture()
    release = threading.Event()
    completed = threading.Event()
    original_parts = transfer._flow_bundle_parts
    original_compressed = transfer._compressed
    compressed_chunks = []
    builds = []
    monkeypatch.setattr(transfer, "CHUNK_BYTES", 128)

    def held_parts(*args, **kwargs):
        count = 0
        held = False
        for part in original_parts(*args, **kwargs):
            yield part
            count += len(part)
            if count >= 256 and not held:
                held = True
                if not release.wait(5):
                    raise AssertionError("stream did not deliver before encoder completion")
                if mode == "failure":
                    raise ReadModelUnavailable("injected encoder failure")

    monkeypatch.setattr(transfer, "_flow_bundle_parts", held_parts)

    def small_transport_chunks(parts):
        # Preserve gzip bytes, but exceed the two-chunk reader buffer even for
        # this tiny fixture: missing detach must block shared completion.
        for chunk in original_compressed(parts):
            for offset in range(0, len(chunk), 64):
                part = chunk[offset:offset + 64]
                compressed_chunks.append(len(part))
                yield part

    monkeypatch.setattr(transfer, "_compressed", small_transport_chunks)

    async def scenario():
        cache = RuntimeSnapshotCache()

        async def load(on_chunk):
            async def construct():
                builds.append(1)
                encoded = await run_in_threadpool(lambda: transfer.encode_flow_bundle(metadata, payload,
                    row_encoding="normalized-row-arrays.v4", on_chunk=on_chunk))
                completed.set()
                return ({transfer.FLOW_BUNDLE_GZIP_KEY: encoded}, metadata["content_hash"], "1", "")
            return await cache.get_or_load(("test",), construct)

        try:
            response = await asyncio.wait_for(transfer.streaming_flow_bundle_response(load), 3)
            assert not completed.is_set()
            peer = asyncio.create_task(transfer.streaming_flow_bundle_response(load)) if "disconnect" in mode else None
            if mode in {"headers_disconnect", "asgi_disconnect"}:
                from starlette.requests import ClientDisconnect
                from starlette.responses import StreamingResponse

                socket_error = OSError("socket closed before headers")
                sent_messages = []

                async def receive():
                    if mode == "headers_disconnect":
                        # Exercise send failure without racing a separate receive
                        # disconnect. Older Starlette races both in a task group.
                        await asyncio.Event().wait()
                    return {"type": "http.disconnect"}

                async def send(_message):
                    sent_messages.append(_message["type"])
                    if mode == "headers_disconnect":
                        raise socket_error

                async def transport_failure(target):
                    with pytest.raises(Exception) as caught:
                        await asyncio.wait_for(target(
                            {"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send,
                        ), 3)
                    def shape(error):
                        if isinstance(error, ExceptionGroup):
                            # Exactly our injected transport failure; extra
                            # application/cleanup errors are never accepted.
                            assert len(error.exceptions) == 1
                            return (type(error), shape(error.exceptions[0]))
                        if isinstance(error, ClientDisconnect):
                            assert (error.__cause__ or error.__context__) is socket_error
                        else:
                            assert error is socket_error
                        return type(error)
                    return shape(caught.value)

                if mode == "headers_disconnect":
                    expected = await transport_failure(StreamingResponse(iter([b"unused"])))
                    assert sent_messages == ["http.response.start"]
                    sent_messages.clear()
                    assert await transport_failure(response) == expected
                    assert sent_messages == ["http.response.start"]
                    assert not completed.is_set()  # disconnect did not finish/cancel shared work
                else:
                    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
            else:
                prefix = await anext(response.body_iterator)
                with pytest.raises(FlowBundleError):
                    read_flow_bundle([prefix])
                if mode == "disconnect":
                    await response.body_iterator.aclose()
            release.set()
            if mode == "failure":
                with pytest.raises(ReadModelUnavailable, match="injected encoder failure"):
                    _ = [chunk async for chunk in response.body_iterator]
                assert not cache._entries and not completed.is_set()
                monkeypatch.setattr(transfer, "_flow_bundle_parts", original_parts)
            elif mode == "complete":
                encoded = prefix + b"".join([chunk async for chunk in response.body_iterator])
                assert read_flow_bundle([encoded]) == {**metadata, "payload": payload}
            cached = await asyncio.wait_for(load(None), 3)
            assert completed.is_set() and len(builds) == (2 if mode == "failure" else 1)
            if mode == "headers_disconnect":
                assert len(compressed_chunks) > 2
            assert read_flow_bundle([cached[0][transfer.FLOW_BUNDLE_GZIP_KEY]]) == {**metadata, "payload": payload}
            if peer is not None:
                peer_response = await asyncio.wait_for(peer, 3)
                peer_bytes = b"".join([chunk async for chunk in peer_response.body_iterator])
                assert peer_bytes == cached[0][transfer.FLOW_BUNDLE_GZIP_KEY]
            replay = await transfer.streaming_flow_bundle_response(load)
            assert int(replay.headers["Content-Length"]) == len(cached[0][transfer.FLOW_BUNDLE_GZIP_KEY])
        finally:
            release.set()

    asyncio.run(scenario())


def test_live_flow_failure_before_headers_preserves_loader_error():
    import asyncio

    from business_api.runtime_snapshot_transfer import streaming_flow_bundle_response

    async def load(_send):
        raise ReadModelUnavailable("input fence rejected")

    with pytest.raises(ReadModelUnavailable, match="input fence rejected"):
        asyncio.run(streaming_flow_bundle_response(load))


def test_flow_bundle_size_failure_has_no_success_end(monkeypatch):
    import business_api.runtime_snapshot_transfer as transfer

    payload = {"rows": [{"row_key": "r", "values": {"remark": "x" * 1000}}]}
    monkeypatch.setattr(transfer, "MAX_JSON_BYTES", 256)
    parts = []
    with pytest.raises(ReadModelUnavailable, match="decoded byte limit"):
        for part in transfer._flow_bundle_parts({"full_content_hash": "a" * 64}, payload):
            parts.append(part)
    assert b'"type":"end"' not in b"".join(parts)


def test_ordinary_nested_rows_use_bounded_whole_fact_encoding(monkeypatch):
    from business_api import runtime_snapshot_transfer as transfer

    row = {
        "row_key": "synthetic",
        "values": {f"field{i}": i for i in range(40)},
        "mutations": {
            f"field{i}": {
                "operation": "update", "entity_type": "split_row", "entity_id": "synthetic",
                "expected_revision": 2, "payload": {"field_key": f"field{i}", "new_value": None},
            }
            for i in range(16)
        },
    }
    payload = {"view_key": "flow", "rows": [row, row], "preferences": {"private": True}}
    calls = []
    original = transfer._json

    def measured(value):
        data = original(value)
        assert len(data) <= 64 * 1024
        calls.append(value)
        return data

    monkeypatch.setattr(transfer, "_json", measured)
    encoded = transfer.encode_published_payload(payload)
    expected = {key: value for key, value in payload.items() if key != "preferences"}
    assert gzip.decompress(encoded) == json.dumps(
        expected, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode()
    assert len(calls) <= 3, "ordinary rows were fragmented into repeated scalar encodings"


def test_large_flow_fact_keeps_subtree_and_total_byte_limits(monkeypatch):
    from business_api import runtime_snapshot_transfer as transfer

    payload = {"view_key": "flow", "rows": [{"values": {"remark": "中文\u0000" * 30000}}]}
    original = transfer._json

    def bounded(value):
        data = original(value)
        assert len(data) <= 64 * 1024
        return data

    monkeypatch.setattr(transfer, "_json", bounded)
    assert json.loads(gzip.decompress(transfer.encode_published_payload(payload))) == payload
    monkeypatch.setattr(transfer, "MAX_JSON_BYTES", 1000)
    with pytest.raises(ReadModelUnavailable, match="bounded byte capacity"):
        transfer.encode_published_payload(payload)


@pytest.mark.parametrize("invalid", ["cycle", "nonfinite"])
def test_flow_batching_preserves_invalid_value_rejection(invalid):
    from business_api import runtime_snapshot_transfer as transfer

    row = {"amount": float("nan")} if invalid == "nonfinite" else {}
    if invalid == "cycle":
        row["self"] = row
    with pytest.raises(ValueError):
        transfer.encode_published_payload({"view_key": "flow", "rows": [row]})


@pytest.mark.parametrize("shared", [False, True])
def test_flow_batching_preserves_packed_values_and_shared_subtrees(shared):
    from business_api import runtime_snapshot_transfer as transfer
    from costflow.services.flow_column_values import flow_json_default, pack_flow_values

    directory = {"projects": [{"id": "p", "name": "中文"}], "optional": None}
    values = pack_flow_values({"amount": -0.0, "remark": "", "empty": None}, {})
    payload = {"view_key": "flow", "rows": [{"values": values, "directory": directory}] * 2}
    fragments = transfer.preencode_shared_json([directory]) if shared else None
    expected = json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=False, default=flow_json_default).encode()
    assert gzip.decompress(transfer.encode_published_payload(payload, shared_subtrees=fragments)) == expected
