from copy import deepcopy
from dataclasses import asdict

import pytest

from costflow.services.cloud_runtime import MutationCommand
from costflow.services.waiting_draft_recovery import recover_waiting_drafts


def fixture():
    scope = ("alice", "org", "project-a", "cost_code", ("project-a",))
    c = MutationCommand(
        operation="upsert",
        entity_type="cost_code_override",
        entity_id="target",
        field_key="cost",
        expected_revision="7",
        revision_scope="row",
        payload={
            "project_id": "project-a",
            "cost_code": "01",
            "field_key": "unincurred",
            "new_value": "42",
        },
        idempotency_key="new",
        client_mutation_id="new",
    )
    d = {
        "id": "new",
        "status": "queued",
        "commands": [asdict(c)],
        "context": {
            "waiting_for_receipt": True,
            "never_submitted": True,
            "scope_identity": list(scope[:-1]) + [list(scope[-1])],
            "field_key": "cost",
            "proposed_value": "42",
        },
    }
    descriptor = {
        key: getattr(c, key)
        for key in ("operation", "entity_type", "entity_id", "field_key", "revision_scope")
    }
    descriptor["payload"] = {k: v for k, v in c.payload.items() if k != "new_value"}
    meta = {
        "current-row": {
            "editable_fields": ["cost"],
            "field_mutations": {"cost": descriptor},
            "row_revision": "9",
        }
    }
    return scope, c, d, meta


def test_recovery_keeps_occ_and_is_idempotent():
    scope, c, d, meta = fixture()
    excluded = set()
    items = recover_waiting_drafts([d], scope, meta, excluded)
    assert len(items) == 1 and items[0]["command"] == c
    assert items[0]["command"].expected_revision == "7"  # current 9 is not permission to overwrite
    assert items[0]["context"]["row_id"] == "current-row"
    assert recover_waiting_drafts([d], scope, meta, excluded) == []


@pytest.mark.parametrize(
    "change",
    [
        "account",
        "project",
        "permission",
        "descriptor",
        "inflight",
        "uncertain",
        "missing_proof",
        "old_id",
    ],
)
def test_recovery_never_replays_or_expands_permissions(change):
    scope, c, d, meta = fixture()
    excluded = set()
    if change == "account":
        scope = ("bob", *scope[1:])
    if change == "project":
        scope = (*scope[:2], "other", *scope[3:])
    if change == "permission":
        meta["current-row"]["editable_fields"] = []
    if change == "descriptor":
        meta["current-row"]["field_mutations"]["cost"]["payload"]["project_id"] = "other"
    if change in ("inflight", "uncertain"):
        d["status"] = change
    if change == "missing_proof":
        d["context"].pop("never_submitted")
    if change == "old_id":
        excluded.add("new")
    before = deepcopy(d)
    assert recover_waiting_drafts([d], scope, meta, excluded) == []
    assert d == before


def test_recovered_stale_occ_is_rejected_without_overwrite(tmp_path):
    from types import SimpleNamespace

    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.pending_edit import pending_edit_request, submit_pending_edit

    scope, command, draft, metadata = fixture()
    store = PendingHistoryStore(tmp_path)
    identity = ("org", "alice")
    store.save_draft(identity, draft)
    recovered = recover_waiting_drafts(
        PendingHistoryStore(tmp_path).drafts(identity), scope, metadata, set()
    )[0]
    attempts = []

    def submit(command, **kwargs):
        attempts.append(command)
        error = RuntimeError("third-party revision advanced")
        error.status_code = 409
        raise error

    with pytest.raises(RuntimeError, match="revision advanced"):
        submit_pending_edit(
            SimpleNamespace(submit_mutation=submit),
            pending_edit_request((recovered["command"],)),
            store,
            identity,
        )
    assert len(attempts) == 1 and attempts[0].expected_revision == "7"
    saved = store.drafts(identity)[0]
    assert saved["status"] == "failed" and saved["commands"][0]["payload"]["new_value"] == "42"
    assert saved["rejection"]["status_code"] == 409
