import asyncio
import json

import pytest
from starlette.requests import Request

from business_api.request_limits import bounded_request_body, request_body_limit
from costflow.services.business_api_client import BusinessApiClient
from costflow.services.financial_ledger_limits import LedgerCapacityError


@pytest.mark.parametrize("declared", [None, "1000", "1"])
def test_body_stream_stops_before_reading_the_rest_when_oversized(declared):
    reads = []

    async def receive():
        reads.append(1)
        assert len(reads) <= 2
        return {"type": "http.request", "body": b"x" * 40, "more_body": True}

    headers = [] if declared is None else [(b"content-length", declared.encode())]
    request = Request({"type": "http", "headers": headers}, receive)
    assert asyncio.run(bounded_request_body(request, 64)) is None
    assert len(reads) == (0 if declared == "1000" else 2)


def test_ledger_limit_is_specific_to_exact_post_routes():
    assert request_body_limit("POST", "/financial-ledgers/candidates", 64) == 16 * 1024 * 1024
    assert request_body_limit("POST", "/financial-ledgers/preview", 64) == 16 * 1024 * 1024
    assert request_body_limit("POST", "/financial-ledgers/commit", 64) == 16 * 1024 * 1024
    for method, path in (("GET", "/financial-ledgers/commit"), ("POST", "/mutations"),
                         ("POST", "/financial-ledgers/commit/other")):
        assert request_body_limit(method, path, 64) == 64


def test_ledger_client_uses_dedicated_route_identity_and_rejects_before_transport(monkeypatch):
    from costflow.services import financial_ledger_limits as limits

    sent = []

    def transport(method, url, headers, body):
        sent.append((url, headers, body))
        return 200, '{"ok":true}'

    client = BusinessApiClient(base_url="https://example.test/business-api",
                               token_provider=lambda: "token", transport=transport)
    payload = {"operation": "upsert", "entity_type": "financial_ledger", "entity_id": "project-1",
               "client_mutation_id": "accounting-1", "payload": {"other": "财务" * 300}}
    assert client.commit_mutation(payload)["ok"]
    url, headers, body = sent[0]
    assert url.endswith("/financial-ledgers/commit")
    assert headers["Idempotency-Key"] == json.loads(body)["idempotency_key"] == "accounting-1"
    assert headers["X-CostFlow-Actor-Session-Id"] == json.loads(body)["actor_session_id"]
    assert "actor_session_id" not in payload
    monkeypatch.setattr(limits, "MAX_LEDGER_REQUEST_BYTES", 512)
    with pytest.raises(LedgerCapacityError):
        client.commit_mutation(payload)
    with pytest.raises(LedgerCapacityError):
        client.preview_financial_ledger(payload["payload"])
    with pytest.raises(LedgerCapacityError):
        client.read_financial_ledger_candidates(payload["payload"])
    assert len(sent) == 1
