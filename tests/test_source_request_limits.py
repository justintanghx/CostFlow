import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.config import Settings
from business_api.models import UserContext
from business_api.repository import InMemoryBusinessRepository, MutationRejected
from costflow.services.raw_file_import_client import _json_body
from tests.test_business_api_runtime_events import _Auth


def _inventory():
    return {"source_key": "speed_lark", "base_revision": 3, "import_mode": "snapshot",
            "items": [{"record_key": f"baseline:{i:05d}", "content_hash": "a" * 64} for i in range(40000)]}


@pytest.mark.parametrize("path", ["/source/inventory", "/source/delta"])
def test_complete_identity_inventory_and_200_changed_bodies_reach_authorized_handler(path, record_property):
    calls = []

    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id="source-user", role="super_admin" if token == "admin" else "viewer")

    class Repository(InMemoryBusinessRepository):
        async def compare_source_inventory(self, body, *, user):
            calls.append((len(body.items), user.user_id))
            return {"source_key": body.source_key, "base_revision": body.base_revision,
                    "inventory_hash": "b" * 64, "upload_record_keys": [],
                    "removed_record_keys": [], "unchanged_count": len(body.items)}

        async def commit_source_delta(self, body, **kwargs):
            calls.append((len(body.inventory.items), len(body.rows)))
            raise MutationRejected(409, "test_boundary_reached", "boundary probe does not write")

    inventory = _inventory()
    body = inventory if path.endswith("inventory") else {
        "source_kind": "source_rows", "source_key": "speed_lark", "base_revision": 3,
        "import_mode": "snapshot", "client_import_id": "bounded-source", "idempotency_key": "bounded-source",
        "actor_session_id": "source-session", "inventory": inventory, "inventory_hash": "b" * 64,
        "rows": [{"record_key": f"baseline:{i:05d}", "amount": "101.25"} for i in range(200)]}
    encoded = _json_body(body)
    assert 1024 * 1024 < len(encoded) < 8 * 1024 * 1024
    record_property("request_bytes", len(encoded))
    headers = {"Authorization": "Bearer admin", "X-CostFlow-Client-Version": "2.3.4",
               "Content-Type": "application/json", "X-CostFlow-Actor-Session-Id": "source-session",
               "Idempotency-Key": "bounded-source"}
    with TestClient(create_app(Settings(), auth_backend=Auth(), repository=Repository())) as client:
        response = client.post(path, content=encoded, headers=headers)
        assert response.status_code == (200 if path.endswith("inventory") else 409), response.text
        assert len(calls) == 1 and calls[0][0] == 40000
        if path.endswith("delta"):
            assert calls[0][1] == 200 and response.json()["code"] == "test_boundary_reached"
        denied = client.post(path, content=encoded, headers={**headers, "Authorization": "Bearer viewer"})
        assert denied.status_code == 403 and len(calls) == 1


def test_source_limits_are_bounded_and_only_apply_to_exact_post_routes():
    from business_api.request_limits import request_body_limit

    for path in ("/source/inventory", "/source/delta"):
        assert request_body_limit("POST", path, 1024) == 8 * 1024 * 1024
        assert request_body_limit("GET", path, 1024) == 1024
        assert request_body_limit("POST", path + "/other", 1024) == 1024
    assert request_body_limit("POST", "/source/delta/result", 1024) == 1024
    assert request_body_limit("POST", "/mutations", 1024) == 1024


def test_source_encoder_preserves_bytes_and_rejects_before_transport(monkeypatch):
    from costflow.services import source_delta
    from costflow.services.raw_file_import_client import RawImportFailed

    body = {"items": [{"record_key": "来源:01", "amount": "100.2500", "other": [True, None, 4]}]}
    assert source_delta.encode_source_delta_request(body) == _json_body(body)
    sent = []

    class Client:
        def _send_json(self, *args, **kwargs):
            sent.append(kwargs)

    worker = source_delta.SourceDeltaWorker(Client(), object(), source_key="speed_lark")
    monkeypatch.setattr(source_delta, "MAX_SOURCE_DELTA_REQUEST_BYTES", 32)
    with pytest.raises(RawImportFailed) as error:
        worker._post("/source/delta", body)
    assert error.value.status == 413 and error.value.code == "request_body_too_large"
    assert not sent


@pytest.mark.parametrize("declared", [None, "1", str(8 * 1024 * 1024 + 1)])
def test_source_stream_limit_rejects_missing_or_false_length(declared):
    import asyncio

    from starlette.requests import Request

    from business_api.request_limits import bounded_request_body, request_body_limit

    reads = []

    async def receive():
        reads.append(1)
        assert len(reads) <= 3
        return {"type": "http.request", "body": b"x" * (4 * 1024 * 1024), "more_body": True}

    headers = [] if declared is None else [(b"content-length", declared.encode())]
    request = Request({"type": "http", "headers": headers}, receive)
    limit = request_body_limit("POST", "/source/delta", 1024 * 1024)
    assert asyncio.run(bounded_request_body(request, limit)) is None
    assert len(reads) == (0 if declared == str(limit + 1) else 3)
