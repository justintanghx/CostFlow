import gzip
import hashlib
import json

import pytest

from business_api.runtime_snapshot_transfer import encode_flow_bundle
from costflow.services.cloud_runtime import (
    CloudScope,
    HttpxCloudRuntimeAdapter,
    SessionReady,
    SnapshotVerificationError,
    canonical_flow_content_hash,
    canonical_snapshot_content_hash,
)
from costflow.services.flow_bundle import FlowBundleError, read_flow_bundle


def _fixture():
    rows = [{"row_key": "r1", "values": {"row_id": "r1", "record_id": 1,
             "remark": "中文\n😀", "split_amount": 1.25, "missing": None}},
            {"row_key": "r2", "values": {"row_id": "r2", "record_id": 2, "split_amount": -2}}]
    payload = {"view_key": "flow", "complete": True, "total_count": 2,
               "rows": rows, "preferences": {}, "paging": {"has_more": False, "next_cursor": ""}}
    metadata = {"view_key": "flow", "scope_key": "p1", "revision": "1", "event_sequence": 1,
                "total_count": 2, "full_content_hash": canonical_flow_content_hash(rows),
                "content_hash": canonical_snapshot_content_hash(payload)}
    return metadata, payload, encode_flow_bundle(metadata, payload)


@pytest.mark.parametrize("chunk_size", [1, 7, 65536])
def test_complete_bundle_roundtrip_requires_transport_eof(chunk_size):
    metadata, payload, encoded = _fixture()
    exhausted = False

    def chunks():
        nonlocal exhausted
        for offset in range(0, len(encoded), chunk_size):
            yield encoded[offset:offset + chunk_size]
        exhausted = True

    assert read_flow_bundle(chunks()) == {**metadata, "payload": payload}
    assert exhausted


@pytest.mark.parametrize("fault", ["trailer", "end", "gzip_extra", "frame_extra", "digest", "count",
                                    "duplicate_row", "row_width", "missing_index", "value", "order"])
def test_corrupt_bundle_never_returns_candidate(fault):
    _, _, encoded = _fixture()
    frames = [json.loads(line) for line in gzip.decompress(encoded).splitlines()]
    if fault == "trailer":
        encoded = encoded[:-3]
    elif fault == "gzip_extra":
        encoded += gzip.compress(b"extra")
    else:
        if fault == "end":
            frames.pop()
        elif fault == "frame_extra":
            frames.append({"type": "rows", "rows": []})
        elif fault == "digest":
            frames[-1]["body_sha256"] = "0" * 64
        elif fault == "count":
            frames[-1]["actual_rows"] = 1
        elif fault == "duplicate_row":
            frames[3] = frames[2]
        elif fault == "row_width":
            frames[2]["rows"][0][0].append("extra")
        elif fault == "missing_index":
            frames[2]["rows"][0][2] = [-1]
        elif fault == "value":
            frames[2]["rows"][0][1][0] = "tampered"
        elif fault == "order":
            frames[1], frames[2] = frames[2], frames[1]
        if fault == "value":
            prior = b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames[:-1])
            frames[-1]["body_sha256"] = hashlib.sha256(prior).hexdigest()
        encoded = gzip.compress(b"".join(json.dumps(frame, ensure_ascii=False).encode() + b"\n" for frame in frames))
    with pytest.raises(FlowBundleError):
        read_flow_bundle([encoded])


def test_httpx_adapter_streams_bundle_without_read_or_json_and_fetches_preferences():
    import httpx

    metadata, payload, encoded = _fixture()
    calls = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            for offset in range(0, len(encoded), 11):
                yield encoded[offset:offset + 11]

    class Response(httpx.Response):
        def read(self):
            raise AssertionError("full response read")

        def json(self, **kwargs):
            raise AssertionError("full response json")

    def handler(request):
        calls.append(request)
        if request.url.path == "/runtime/snapshots":
            assert request.headers["X-CostFlow-Flow-Bundle"] == "flow_bundle.v1"
            assert request.headers["X-CostFlow-Expected-User-Id"] == "u1"
            return Response(200, headers={"Content-Encoding": "gzip", "X-CostFlow-Flow-Bundle": "flow_bundle.v1",
                "Content-Type": "application/x-costflow-flow-bundle+ndjson"}, stream=Stream())
        assert request.url.path == "/runtime/flow/preferences"
        return httpx.Response(200, json={"scope_key": "p1", "view_key": "flow", "preferences": {"hidden": ["remark"]}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = HttpxCloudRuntimeAdapter(base_url="https://test", token_provider=lambda: "token",
        session_id_provider=lambda: "s1", session_registrar=lambda: SessionReady("u1", "s1", True),
        client=client, flow_bundle_enabled=True)
    try:
        result = adapter._request_published_snapshot(CloudScope("u1", "local", "p1", "flow"),
            "/runtime/snapshots", params={"scope_key": "p1", "view_key": "flow", "complete_flow": "true"})
        assert result == {**metadata, "payload": {**payload, "preferences": {"hidden": ["remark"]}}}
        assert len(calls) == 2
        encoded = encoded[:-3]
        with pytest.raises(SnapshotVerificationError):
            adapter._request_published_snapshot(CloudScope("u1", "local", "p1", "flow"),
                "/runtime/snapshots", params={"scope_key": "p1", "view_key": "flow", "complete_flow": "true"})
        assert len(calls) == 3  # No full download retry and no preference read after corrupt transport.
    finally:
        adapter.close()


def test_bundle_does_not_return_before_transport_exhaustion_or_beyond_size_limit(monkeypatch):
    import costflow.services.flow_bundle as bundle

    _, _, encoded = _fixture()

    def failed_transport():
        yield encoded
        raise OSError("transport did not finish")

    with pytest.raises(OSError):
        read_flow_bundle(failed_transport())
    monkeypatch.setattr(bundle, "MAX_DECODED_BYTES", 32)
    with pytest.raises(FlowBundleError, match="oversized"):
        read_flow_bundle([encoded])


def test_bundle_session_retry_preserves_stream_negotiation():
    import httpx

    _, _, encoded = _fixture()
    calls = []
    registrations = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(401, json={"code": "session_unknown"})
        assert request.headers["X-CostFlow-Flow-Bundle"] == "flow_bundle.v1"
        assert request.headers["X-CostFlow-Expected-User-Id"] == "u1"
        return httpx.Response(200, stream=httpx.ByteStream(encoded), headers={"Content-Encoding": "gzip",
            "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Content-Type": "application/x-costflow-flow-bundle+ndjson"})

    def register():
        registrations.append(True)
        return SessionReady("u1", "s1", True)

    adapter = HttpxCloudRuntimeAdapter(base_url="https://test", token_provider=lambda: "token",
        session_id_provider=lambda: "s1", session_registrar=register,
        client=httpx.Client(transport=httpx.MockTransport(handler)), flow_bundle_enabled=True)
    try:
        result = adapter._request("GET", "/runtime/snapshots", params={"scope_key": "p1"},
                                  expected_user_id="u1", _stream_flow_bundle=True)
        assert len(result["payload"]["rows"]) == 2
        assert len(calls) == 2 and len(registrations) == 1
    finally:
        adapter.close()
