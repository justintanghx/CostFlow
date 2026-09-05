"""Bind queued edits to their original account before any HTTP write/retry."""

import httpx
import pytest

from costflow.services.cloud_runtime import (
    CloudRuntimeAuthError,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    SessionReady,
    VerifiedSnapshotStore,
)
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request, submit_pending_edit
from tests.test_atomic_mutation_worker import _commands


@pytest.mark.parametrize("single", [True, False])
@pytest.mark.parametrize("switch_at", ["claim", "credentials", "session_retry", "ack"])
def test_account_switch_never_submits_queued_edit_as_the_new_user(tmp_path, single, switch_at):
    account, sent = ["alice"], []
    request = pending_edit_request(_commands()[:1] if single else _commands())

    def ready():
        return SessionReady(account[0], account[0] + "-session", True)

    def token():
        if switch_at == "credentials":
            account[0] = "bob"
        return account[0]

    def handle(message):
        sent.append(message)
        assert message.headers["X-CostFlow-Expected-User-Id"] == "alice"
        if switch_at == "session_retry":
            account[0] = "bob"
            return httpx.Response(401, json={"code": "session_unknown"})
        if switch_at == "credentials":
            # The server compares this pinned identity with bearer identity
            # before reaching the real mutation transaction (separate PG test).
            assert message.headers["Authorization"] == "Bearer bob"
            return httpx.Response(401, json={"code": "account_changed"})
        if switch_at == "ack":
            account[0] = "bob"
            value = {"revision": 2, "event_sequence": 1, "content_hash": "confirmed", "authoritative": {}}
            return httpx.Response(200, json=value if single else {
                "batch_id": request["idempotency_key"], "mutations": [value, value]})
        raise AssertionError("a claim-time account switch must not send a request")

    client = httpx.Client(transport=httpx.MockTransport(handle))
    runtime = HttpCloudRuntime(HttpxCloudRuntimeAdapter(base_url="https://identity.invalid", token_provider=token,
        session_id_provider=lambda: ready().session_id, session_registrar=ready, session_ready_provider=ready, client=client),
        cache=VerifiedSnapshotStore(tmp_path / "read-cache.sqlite"))
    store = PendingHistoryStore(tmp_path)
    original_claim = store.claim

    def claim(identity, pending):
        result = original_claim(identity, pending)
        if switch_at == "claim":
            account[0] = "bob"
        return result

    store.claim = claim
    with pytest.raises(CloudRuntimeAuthError) as caught:
        submit_pending_edit(runtime, request, store, ("org", "alice"))
    assert caught.value.code == "account_changed"
    assert len(sent) == (0 if switch_at == "claim" else 1)
    assert store.read(("org", "bob")) is None
    assert store.read(("org", "alice")) == request
    runtime.close()
