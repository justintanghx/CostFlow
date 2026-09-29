"""Large real-shaped deltas retain the existing atomic import contract."""

import json
from types import SimpleNamespace

import pytest

from costflow.services.raw_file_import_client import RawImportFailed
from costflow.services.source_delta import SourceDeltaWorker


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_worker_large_delta_uses_negotiated_bounded_encoding(monkeypatch, source):
    # Raw source fields are retained in addition to normalized fields. This is
    # the actual worker call site that used to fail before starting transport.
    rows = [{"record_key": f"{source}:request:{i}", "amount": "10.2500",
             "raw_json": {"details": "原始明细" * 200}} for i in range(4000)]
    monkeypatch.setattr("costflow.integrations.source_ingestion.transform_artifact_to_flow_rows",
                        lambda *args: rows)
    sent = []

    class Client:
        def _send_json(self, request, *, path, body):
            sent.append((path, body))
            if path == "/source/inventory":
                return {"upload_record_keys": [row["record_key"] for row in rows],
                        "inventory_hash": "a" * 64, "removed_record_keys": [], "unchanged_count": 0,
                        "commit_encoding": "source.delta.gzip.v1"}
            return {"ok": True}

    request = SimpleNamespace(file_path="original.xlsx", base_revision=0,
        idempotency_key="large-delta", actor_session_id="session", import_mode="snapshot")
    worker = SourceDeltaWorker(Client(), request, source_key=source)
    assert worker.preview()["report"]["delta_upload_rows"] == 4000
    assert worker.confirm()["status"] == "succeeded"
    assert [path for path, _ in sent] == ["/source/inventory", "/source/delta"]
    assert len(sent[-1][1]) < 8 * 1024 * 1024
    envelope = json.loads(sent[-1][1])
    assert envelope["encoding"] == "source.delta.gzip.v1"
    from costflow.services.source_delta_wire import decode_source_delta
    assert json.loads(decode_source_delta(envelope["payload"])) == worker.commit_body


def test_unnegotiated_large_delta_still_fails_before_transport():
    class Client:
        def _send_json(self, *args, **kwargs):
            pytest.fail("an old server must not receive an unknown encoding")

    worker = SourceDeltaWorker(Client(), object(), source_key="speed_lark")
    worker.commit_body = {"rows": [{"raw_json": {"details": "x" * (8 * 1024 * 1024)}}]}
    with pytest.raises(RawImportFailed, match="8 MiB"):
        worker.confirm()


def test_encoding_bounds_and_corrupt_streams(monkeypatch):
    import base64
    import gzip
    import random

    from costflow.services import source_delta_wire as wire

    monkeypatch.setattr(wire, "MAX_SOURCE_DELTA_EXPANDED_BYTES", 1024)
    for size in (1024, 1025):
        payload = base64.b64encode(gzip.compress(b"x" * size)).decode()
        if size == 1024:
            assert wire.decode_source_delta(payload) == b"x" * size
        else:
            with pytest.raises(wire.SourceDeltaSizeError):
                wire.decode_source_delta(payload)
    packed = gzip.compress(b"valid")
    bad = [packed[:-1], packed + b"trailing", packed + gzip.compress(b"another"),
           packed[:-4] + b"bad!"]
    for data in bad:
        with pytest.raises(ValueError):
            wire.decode_source_delta(base64.b64encode(data).decode())
    with pytest.raises(ValueError):
        wire.decode_source_delta("not-base64")
    with pytest.raises(wire.SourceDeltaSizeError):
        wire.encode_compressed_source_delta({"large": "x" * 1024}, wire_limit=8192)
    with pytest.raises(wire.SourceDeltaSizeError):
        wire.encode_compressed_source_delta({"noise": random.Random(1).randbytes(400).hex()}, wire_limit=256)


def test_compressed_api_authorizes_before_expansion_and_keeps_write_contract(monkeypatch):
    from fastapi.testclient import TestClient

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.models import UserContext
    from business_api.repository import InMemoryBusinessRepository, MutationRejected
    from costflow.services import source_delta_wire as wire
    from tests.test_business_api_runtime_events import _Auth

    calls = []

    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id="source-user", role="super_admin" if token == "admin" else "viewer")

    class Repository(InMemoryBusinessRepository):
        async def commit_source_delta(self, body, **kwargs):
            calls.append(body.model_dump())
            raise MutationRejected(409, "verified_boundary", "probe does not write")

    body = {"source_kind": "source_rows", "source_key": "payment_lark", "base_revision": 3,
        "import_mode": "snapshot", "actor_session_id": "session", "idempotency_key": "compressed",
        "client_import_id": "compressed", "rows": [], "inventory_hash": "b" * 64,
        "inventory": {"source_key": "payment_lark", "base_revision": 3, "import_mode": "snapshot", "items": []}}
    encoded = wire.encode_compressed_source_delta(body, wire_limit=8 * 1024 * 1024)
    headers = {"Authorization": "Bearer admin", "X-CostFlow-Client-Version": "2.4.3",
        "Content-Type": "application/json", "X-CostFlow-Actor-Session-Id": "session", "Idempotency-Key": "compressed"}
    decoded = wire.decode_source_delta
    expanded = []

    def observed(value):
        expanded.append(1)
        return decoded(value)

    monkeypatch.setattr(wire, "decode_source_delta", observed)
    with TestClient(create_app(Settings(), auth_backend=Auth(), repository=Repository())) as client:
        denied = client.post("/source/delta", content=encoded, headers={**headers, "Authorization": "Bearer viewer"})
        assert denied.status_code == 403 and not expanded and not calls
        response = client.post("/source/delta", content=encoded, headers=headers)
        assert response.status_code == 409 and response.json()["code"] == "verified_boundary"
        assert len(calls) == len(expanded) == 1
        assert calls[0]["inventory"]["source_key"] == "payment_lark"
        for bad_headers in ({"X-CostFlow-Actor-Session-Id": "other"}, {"Idempotency-Key": "other"}):
            assert client.post("/source/delta", content=encoded, headers={**headers, **bad_headers}).status_code == 400
        invalid = {"encoding": wire.SOURCE_DELTA_ENCODING, "payload": "not-base64"}
        assert client.post("/source/delta", json=invalid, headers=headers).status_code == 400
        monkeypatch.setattr(wire, "MAX_SOURCE_DELTA_EXPANDED_BYTES", 10)
        assert client.post("/source/delta", content=encoded, headers=headers).status_code == 413
        assert len(calls) == 1
