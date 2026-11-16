import sqlite3
from copy import deepcopy
from dataclasses import replace

import pytest

from costflow.services.cloud_runtime import MutationCommand
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.failed_leaf_recovery import failure_marker
from costflow.services.pending_edit import pending_edit_request
from costflow.services.queued_edits import draft_record


class Protector:
    def protect(self, value):
        return value

    def unprotect(self, value):
        return value


@pytest.fixture
def setup_store(tmp_path):
    store = PendingHistoryStore(tmp_path, protector=Protector())
    c = MutationCommand(
        operation="update",
        entity_type="split_row",
        entity_id="leaf-a",
        field_key="remark",
        expected_revision="1",
        revision_scope="row",
        payload={
            "row_id": "leaf-a",
            "project_id": "p",
            "field_key": "remark",
            "new_value": "failed",
        },
        idempotency_key="old",
        client_mutation_id="old",
    )
    contract = {
        "identity": ("split_row", "leaf-a", "remark"),
        "source": ("s", "r"),
        "record_id": 7,
        "automatic": False,
        "field_key": "remark",
    }
    marker = failure_marker(c, contract, 409)
    ctx = {
        "field_key": "remark",
        "row_id": "leaf-a",
        "proposed_value": "failed",
        "scope_identity": ("user", "org", "p", "flow", ()),
        "failed_leaf_marker": marker,
    }
    old = draft_record({"command": c, "context": ctx}, "failed")
    store.save_draft(("org", "user"), old)
    newc = replace(
        c,
        idempotency_key="new",
        client_mutation_id="new",
        expected_revision="3",
        payload={**c.payload, "new_value": "retry"},
    )
    new = draft_record(
        {"command": newc, "context": {**ctx, "failed_leaf_marker": None}}, "queued"
    )
    return store, c, marker, old, new


def test_discard_is_durable(setup_store):
    store, c, m, old, new = setup_store
    assert store.resolve_failed_leaf(("org", "user"), "old", m) is True
    assert store.drafts(("org", "user")) == []


def test_retry_atomically_supersedes(setup_store):
    store, c, m, old, new = setup_store
    assert (
        store.resolve_failed_leaf(("org", "user"), "old", m, replacement=new)["id"]
        == "new"
    )
    assert [r["id"] for r in store.drafts(("org", "user"))] == ["new"]


@pytest.mark.parametrize(
    "case",
    ["pending", "marker", "target", "scope", "account", "existing", "missing_marker"],
)
def test_invalid_resolution_preserves_original(setup_store, case):
    store, c, m, old, new = setup_store
    identity = ("org", "user")
    if case == "pending":
        store.claim(identity, pending_edit_request((c,)))
    if case == "marker":
        m = {**m, "status_code": 422}
    if case == "target":
        new["commands"][0]["entity_id"] = "other"
        new["commands"][0]["payload"]["row_id"] = "other"
    if case == "scope":
        new["context"]["scope_identity"] = ("user", "org", "other", "flow", ())
    if case == "account":
        identity = ("org", "other")
    if case == "existing":
        store.save_draft(("org", "user"), new)
    if case == "missing_marker":
        old["context"]["failed_leaf_marker"] = None
        store.save_draft(("org", "user"), old)
    before = deepcopy(store.drafts(("org", "user")))
    with pytest.raises(ValueError):
        store.resolve_failed_leaf(identity, "old", m, replacement=new)
    assert store.drafts(("org", "user")) == before


def test_write_failure_rolls_back_both_records(setup_store):
    store, c, m, old, new = setup_store
    before = store.drafts(("org", "user"))
    with sqlite3.connect(store.path) as conn:
        conn.execute(
            "create trigger forbid_insert before insert on edit_drafts begin select raise(ABORT,'synthetic disk write failure'); end"
        )
    with pytest.raises(sqlite3.DatabaseError):
        store.resolve_failed_leaf(("org", "user"), "old", m, replacement=new)
    assert store.drafts(("org", "user")) == before


@pytest.mark.parametrize("change", ["same_source", "changed_source", "pending_second"])
def test_multiple_failed_intents_never_choose_first(setup_store, change):
    from costflow.services.failed_leaf_recovery import unambiguous_failures

    store, c, m, old, new = setup_store
    second = deepcopy(old)
    second["id"] = "other-failed"
    second["commands"][0]["idempotency_key"] = "other-failed"
    second["commands"][0]["client_mutation_id"] = "other-failed"
    second["commands"][0]["payload"]["new_value"] = "newer failed"
    second["context"]["failed_leaf_marker"]["request_id"] = "other-failed"
    if change == "changed_source":
        second["context"]["failed_leaf_marker"]["binding"]["record_key"] = (
            "another-record"
        )
    excluded = {"other-failed"} if change == "pending_second" else set()
    for records in ([old, second], [second, old]):
        assert (
            unambiguous_failures(
                records, ("org", "user"), old["context"]["scope_identity"], excluded
            )
            == []
        )


def test_top_level_pending_identity_exclusion(setup_store):
    from costflow.services.failed_leaf_recovery import unambiguous_failures

    store, c, m, old, new = setup_store
    assert (
        unambiguous_failures(
            [old], ("org", "user"), old["context"]["scope_identity"], {"old"}
        )
        == []
    )
