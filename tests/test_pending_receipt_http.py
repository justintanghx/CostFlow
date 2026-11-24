"""Receipt reads have pinned identity and cannot become business mutation calls."""
import json

import httpx
import pytest

from costflow.services.cloud_runtime import (
    CloudRuntimeAuthError,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
    SnapshotVerificationError,
    VerifiedSnapshotStore,
)
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request, reconcile_pending_edits


@pytest.mark.parametrize("reply", ["committed", "unknown", "wrong_identity", "zero_revision"])
@pytest.mark.parametrize("compact", [True, False], ids=["compact", "deployed"])
def test_receipt_http_is_read_only_and_rejects_unbound_confirmations(tmp_path, reply, compact):
    command = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="synthetic-project",
        field_key="summary_cost_owner", expected_revision="1", payload={"new_value": "Synthetic"},
        idempotency_key="original", client_mutation_id="original-client")
    pending = pending_edit_request((command,))
    messages = []

    def handle(message):
        messages.append(message)
        if compact:
            from costflow.services.mutation_receipt_query import compact_receipt_query
            assert message.url.path == "/mutations/receipt/compact"
            assert json.loads(message.content) == compact_receipt_query(pending)
            assert b"Synthetic" not in message.content
        else:
            assert message.url.path == "/mutations/receipt"
            assert json.loads(message.content) == pending
        assert message.headers["X-CostFlow-Expected-User-Id"] == "alice"
        if reply == "unknown":
            return httpx.Response(200, json={"state": "unknown", "idempotency_key": "original", "confirmations": []})
        return httpx.Response(200, json={"state": "committed", "idempotency_key": "original", "confirmations": [
            {"idempotency_key": "wrong" if reply == "wrong_identity" else "original",
             "client_mutation_id": "original-client", "revision": "0" if reply == "zero_revision" else "2"}]})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = HttpxCloudRuntimeAdapter(base_url="https://synthetic.invalid", token_provider=lambda: "synthetic",
        session_id_provider=lambda: "new-session", session_registrar=lambda: SessionReady("alice", "new-session", True),
        compact_receipts_enabled=compact, client=client)
    try:
        if reply in {"wrong_identity", "zero_revision"}:
            with pytest.raises(SnapshotVerificationError):
                adapter.get_mutation_receipt(pending, expected_user_id="alice")
        else:
            result = adapter.get_mutation_receipt(pending, expected_user_id="alice")
            assert result["state"] == reply
        assert len(messages) == 1
    finally:
        client.close()


def test_account_change_during_confirmation_preserves_original_input(tmp_path):
    account = ["alice"]
    command = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="synthetic-project",
        expected_revision="1", payload={"new_value": "Retained"}, idempotency_key="same", client_mutation_id="same")
    pending = pending_edit_request((command,))
    store = PendingHistoryStore(tmp_path)
    store.claim(("org", "alice"), pending)

    def ready():
        return SessionReady(account[0], "synthetic-session", True)

    def handle(message):
        account[0] = "bob"
        return httpx.Response(200, json={"state": "committed", "idempotency_key": "same", "confirmations": [
            {"idempotency_key": "same", "client_mutation_id": "same", "revision": "2"}]})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    runtime = HttpCloudRuntime(HttpxCloudRuntimeAdapter(base_url="https://synthetic.invalid", token_provider=lambda: "synthetic",
        session_id_provider=lambda: "synthetic-session", session_registrar=ready, session_ready_provider=ready, client=client),
        cache=VerifiedSnapshotStore(tmp_path / "verified.sqlite"))
    try:
        with pytest.raises(CloudRuntimeAuthError, match="account changed"):
            reconcile_pending_edits(runtime, store, ("org", "alice"))
        assert store.read(("org", "alice")) == pending and store.read(("org", "bob")) is None
    finally:
        runtime.close()
