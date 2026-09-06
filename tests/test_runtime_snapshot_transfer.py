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
