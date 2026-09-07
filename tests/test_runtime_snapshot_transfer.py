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


def test_shared_child_is_encoded_twice_without_becoming_a_false_cycle():
    shared = {"values": list(range(300))}
    original = {"a": shared, "b": shared}
    assert json.loads(gzip.decompress(encode_published_payload(original))) == original
