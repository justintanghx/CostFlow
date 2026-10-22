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
