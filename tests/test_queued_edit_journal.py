"""Local proposal durability is separate from permission to submit it."""

import sqlite3
import time
from dataclasses import replace

import pytest
from test_atomic_mutation_worker import _commands
from test_cloud_runtime import _Protector

from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.queued_edits import draft_record, replacement_index


def entry(command, value="new"):
    return {"command": replace(command, payload={**command.payload, "new_value": value}),
            "context": {"row_id": command.entity_id, "field_key": command.field_key, "proposed_value": value}}


def test_coalescing_respects_record_order_and_atomic_batches():
    a, b = _commands()
    first = entry(a, "first")
    latest = entry(replace(a, idempotency_key="new-id"), "latest")
    assert replacement_index([first, entry(b)], latest) == 0
    other_field = replace(a, field_key="remark")
    assert replacement_index([first, entry(other_field)], latest) is None
    assert replacement_index([first, {"command": (a, b)}], latest) is None
    assert replacement_index([first], {"command": (a, b)}) is None
    contract = replace(a, field_key="attributed_contract")
    assert replacement_index([entry(contract)], entry(contract)) is None


def test_drafts_reopen_separately_from_unknown_request_and_other_accounts(tmp_path):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    record = draft_record(entry(_commands()[0], "not yet saved"), "queued")
    store.save_draft(identity, record)
    assert b"protected:" in store.path.read_bytes(), "The test protector must be used for every stored draft"
    reopened = PendingHistoryStore(tmp_path, protector=_Protector())
    assert reopened.drafts(identity) == [record]
    assert reopened.drafts(("org", "other")) == []
    assert reopened.read(identity) is None
    replacement = {**record, "id": "replacement"}
    store.save_draft(identity, replacement, replaced_id=record["id"])
    assert store.drafts(identity) == [replacement]
    store.remove_draft(identity, replacement["id"])
    assert store.drafts(identity) == []


def test_draft_database_lock_cannot_stall_the_ui_for_seconds(tmp_path):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    record = draft_record(entry(_commands()[0]), "queued")
    store.save_draft(("org", "user"), record)
    with sqlite3.connect(store.path) as blocker:
        blocker.execute("begin exclusive")
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.save_draft(("org", "user"), record)
        assert time.monotonic() - started < .25


@pytest.mark.parametrize("previous_status", ["inflight", "uncertain", "review", "failed"])
@pytest.mark.parametrize("next_status", ["queued", "inflight"])
def test_preserved_delivery_evidence_cannot_be_relabelled_unsent(tmp_path, previous_status, next_status):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    original = draft_record(entry(_commands()[0]), previous_status)
    if previous_status == "failed":
        original.update(rejection={"status_code": 409}, pending_request={"original": True})
    store.save_draft(identity, original)
    before = store.path.read_bytes()
    with pytest.raises(ValueError, match="preserved draft"):
        store.save_draft(identity, {**original, "status": next_status})
    assert store.path.read_bytes() == before
    assert PendingHistoryStore(tmp_path, protector=_Protector()).drafts(identity) == [original]


@pytest.mark.parametrize("status", ["queued", "inflight", "uncertain", "review", "failed"])
def test_preserved_request_id_cannot_acquire_different_input(tmp_path, status):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    command = _commands()[0]
    original = draft_record(entry(command, "original"), status)
    store.save_draft(identity, original)
    with pytest.raises(ValueError, match="identity changed"):
        store.save_draft(identity, draft_record(entry(command, "different"), status))
    assert store.drafts(identity) == [original]


@pytest.mark.parametrize("status", ["inflight", "uncertain", "review", "failed"])
def test_replacement_cannot_delete_an_older_nonqueued_draft(tmp_path, status):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    original = draft_record(entry(_commands()[0]), status)
    store.save_draft(identity, original)
    newer = draft_record(entry(replace(_commands()[0], idempotency_key="new-id", client_mutation_id="new-id")), "queued")
    with pytest.raises(ValueError, match="preserved draft"):
        store.save_draft(identity, newer, replaced_id=original["id"])
    assert store.drafts(identity) == [original]
    store.save_draft(identity, newer)  # A new explicit identity can coexist.
    assert store.drafts(identity) == [original, newer]
    store.remove_draft(identity, original["id"])  # Existing receipt retirement remains available.
    assert store.drafts(identity) == [newer]


def test_preserved_draft_scope_does_not_block_another_account(tmp_path):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    original = draft_record(entry(_commands()[0]), "uncertain")
    newer = draft_record(entry(_commands()[0], "other account"), "queued")
    store.save_draft(("org", "user"), original)
    store.save_draft(("org", "other"), newer)
    assert store.drafts(("org", "user")) == [original]
    assert store.drafts(("org", "other")) == [newer]


@pytest.mark.parametrize("status", ["queued", "inflight"])
def test_pending_only_unknown_cannot_be_downgraded_or_replaced(tmp_path, status):
    from costflow.services.pending_edit import pending_edit_request

    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    command = _commands()[0]
    request = pending_edit_request((command,))
    store.claim(identity, request)
    before = store.path.read_bytes()
    with pytest.raises(ValueError, match="preserved"):
        store.save_draft(identity, draft_record({"command": command}, status))
    assert store.path.read_bytes() == before, "Even schema creation must roll back on rejection"
    new_command = replace(command, idempotency_key="explicit-new", client_mutation_id="explicit-new")
    with pytest.raises(ValueError, match="preserved"):
        store.save_draft(identity, draft_record({"command": new_command}, "queued"), replaced_id=command.idempotency_key)
    assert store.path.read_bytes() == before
    assert store.read_all(identity) == (request,)
    # A new identity may coexist. No retained original request is retired.
    new_record = draft_record({"command": new_command}, "queued")
    assert store.save_draft(identity, new_record) == new_record
    assert store.read_all(identity) == (request,)


@pytest.mark.parametrize("failure", ["encrypt", "insert"])
def test_draft_replacement_failure_rolls_back_old_evidence(tmp_path, failure):
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    original = draft_record(entry(_commands()[0]), "queued")
    store.save_draft(identity, original)
    newer = draft_record(entry(replace(_commands()[0], idempotency_key="new", client_mutation_id="new")), "queued")
    if failure == "encrypt":
        store.protector.protect = lambda value: (_ for _ in ()).throw(OSError("synthetic encrypt failure"))
    else:
        with sqlite3.connect(store.path) as connection:
            connection.execute("create trigger fail_draft before insert on edit_drafts begin select raise(abort,'synthetic insert failure'); end")
    before = store.path.read_bytes()
    with pytest.raises((OSError, sqlite3.DatabaseError), match="synthetic"):
        store.save_draft(identity, newer, replaced_id=original["id"])
    assert store.path.read_bytes() == before
    assert store.drafts(identity) == [original]


def test_verified_queued_occ_rebase_and_receipt_retirement_remain_available(tmp_path):
    from types import SimpleNamespace

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services.pending_edit import pending_edit_request, reconcile_pending_edits

    store = PendingHistoryStore(tmp_path, protector=_Protector())
    identity = ("org", "user")
    completed = _commands()[0]
    queued = entry(replace(completed, idempotency_key="next", client_mutation_id="next"))
    store.save_draft(identity, draft_record(queued, "queued"))
    surface = SimpleNamespace(_v2_cloud_mutation_queue=[queued])
    CloudAuthorityMixin._v2_rebase_queued_entity_mutations(surface, {"command": completed}, SimpleNamespace(revision="9"))
    assert queued["command"].expected_revision == "9"
    record = draft_record(queued, "inflight")
    assert store.save_draft(identity, record) == record
    request = pending_edit_request((queued["command"],))
    store.claim(identity, request)
    runtime = SimpleNamespace(get_mutation_receipt=lambda original, **kwargs: {"state": "committed", "results": [SimpleNamespace(revision="10")]})
    commands, results, supported = reconcile_pending_edits(runtime, store, identity)
    assert supported and commands == (queued["command"],) and results[0].revision == "10"
    assert store.read_all(identity) == ()
    store.remove_draft(identity, record["id"])
    assert store.drafts(identity) == []
