"""Explicit HTTP rejection is durable before the corresponding edit fence ends."""

import json
import sqlite3
from dataclasses import replace

import httpx
import pytest

from costflow.services.cloud_runtime import (
    CloudRuntimeError,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
)
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request, submit_pending_edit
from costflow.services.queued_edits import draft_record


def _command(key="rejected", project="project-a"):
    return MutationCommand(
        operation="upsert", entity_type="cost_code_override", entity_id=project + ":03-01-0001",
        field_key="unincurred", expected_revision="1",
        payload={"project_id": project, "cost_code": "03-01-0001", "cost_code_level": 3,
                 "field_key": "unincurred", "new_value": 12},
        idempotency_key=key, client_mutation_id=key + "-client",
    )


def _adapter(reply, messages, *, code="cost_code_level_not_supported", diagnostics="diag-123"):
    def handle(message):
        messages.append(message)
        assert message.headers["X-CostFlow-Expected-User-Id"] == "alice"
        assert message.url.path in {"/mutations", "/mutations/batch"}
        if reply == "timeout":
            raise httpx.ReadTimeout("synthetic lost response", request=message)
        return httpx.Response(reply, json={"code": code, "diagnostics_id": diagnostics,
                                          "message": "sensitive raw response must not persist"})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    return HttpxCloudRuntimeAdapter(
        base_url="https://synthetic.invalid", token_provider=lambda: "synthetic-token",
        session_id_provider=lambda: "session", session_registrar=lambda: SessionReady("alice", "session", True),
        client=client,
    ), client


@pytest.mark.parametrize("status,batch", [(400, False), (403, False), (409, True), (422, True)])
def test_rejected_http_edit_survives_restart_without_blocking_other_inputs(tmp_path, status, batch):
    command = _command()
    commands = (command, replace(command, idempotency_key="rejected-2", client_mutation_id="rejected-2-client")) if batch else (command,)
    request = pending_edit_request(commands)
    other = pending_edit_request((_command("unknown", "project-b"),))
    identity = ("org", "alice")
    store = PendingHistoryStore(tmp_path)
    store.claim(identity, other)
    store.claim(("org", "bob"), request)
    store.save_draft(identity, draft_record({"command": commands, "context": {"row_id": "visible-row"}}, "inflight"))
    messages = []
    adapter, client = _adapter(status, messages)
    try:
        with pytest.raises(CloudRuntimeError):
            submit_pending_edit(adapter, request, store, identity)
    finally:
        client.close()
    reopened = PendingHistoryStore(tmp_path)
    assert reopened.read_all(identity) == (other,)
    assert reopened.read_all(("org", "bob")) == (request,)
    record, = reopened.drafts(identity)
    assert record["status"] == "failed"
    assert record["pending_request"] == request
    assert record["commands"] == request["commands"]
    assert record["context"]["row_id"] == "visible-row"
    assert record["rejection"] == {"status_code": status, "code": "cost_code_level_not_supported", "diagnostics_id": "diag-123"}
    assert "sensitive raw response" not in json.dumps(record)
    assert len(messages) == 1
    assert json.loads(messages[0].content).get("idempotency_key") == request["idempotency_key"]


@pytest.mark.parametrize("reply", [401, 500, "timeout"])
def test_unknown_or_authentication_result_retains_pending_without_rejection(tmp_path, reply):
    request = pending_edit_request((_command(),))
    store = PendingHistoryStore(tmp_path)
    identity = ("org", "alice")
    messages = []
    adapter, client = _adapter(reply, messages, code="session_revoked")
    try:
        with pytest.raises(CloudRuntimeError):
            submit_pending_edit(adapter, request, store, identity)
    finally:
        client.close()
    reopened = PendingHistoryStore(tmp_path)
    assert reopened.read_all(identity) == (request,)
    assert reopened.drafts(identity) == []
    assert len(messages) == 1


def test_rejection_persistence_failure_keeps_request_and_original_draft(tmp_path):
    command = _command()
    request = pending_edit_request((command,))
    store = PendingHistoryStore(tmp_path)
    identity = ("org", "alice")
    original = draft_record({"command": command}, "inflight")
    store.save_draft(identity, original)
    # Fail after the rejected draft has been written, when the request is removed.
    store.claim(identity, request)
    with sqlite3.connect(store.path) as connection:
        connection.execute("create trigger refuse_clear before delete on pending_requests "
                           "begin select raise(abort, 'synthetic storage failure'); end")
    messages = []
    adapter, client = _adapter(400, messages)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="synthetic storage failure"):
            submit_pending_edit(adapter, request, store, identity)
    finally:
        client.close()
    reopened = PendingHistoryStore(tmp_path)
    assert reopened.read_all(identity) == (request,)
    assert reopened.drafts(identity) == [original]
    assert len(messages) == 1


def test_rejected_input_without_ui_draft_is_retained_and_callback_cannot_erase_terminal(tmp_path):
    command = _command()
    request = pending_edit_request((command,))
    store = PendingHistoryStore(tmp_path)
    identity = ("org", "alice")
    messages = []
    adapter, client = _adapter(400, messages, code="bad code\nsecret", diagnostics="https://secret.invalid/token")
    try:
        with pytest.raises(CloudRuntimeError):
            submit_pending_edit(adapter, request, store, identity)
    finally:
        client.close()
    record, = store.drafts(identity)
    assert record["pending_request"] == request
    assert record["rejection"] == {"status_code": 400, "code": "", "diagnostics_id": ""}
    store.save_draft(identity, draft_record({"command": command, "context": {"row_id": "visible-row"}}, "failed"))
    reopened = PendingHistoryStore(tmp_path)
    updated, = reopened.drafts(identity)
    assert updated["status"] == "failed"
    assert updated["rejection"] == record["rejection"]
    assert updated["pending_request"] == request
    assert updated["context"]["row_id"] == "visible-row"
    assert reopened.read_all(identity) == ()
