"""A generation starts before collection; expired collectors cannot write."""
import pytest

from business_api.source_refresh import RefreshHead, RefreshLease, RefreshRejected


@pytest.mark.parametrize("module", ["business_api.lark_source_identity", "costflow.integrations.lark_identity"])
def test_one_export_cannot_choose_between_different_contents_even_with_different_times(module):
    import importlib
    import json

    identity = importlib.import_module(module)
    rows = [{"source_key": "speed_lark", "record_key": "r", "request_no": "42", "amount": amount,
             "raw_json": {"__lark_source_times": {"submitted_at": submitted}}}
            for amount, submitted in [("2000", "2026-01-01"), ("10000", "2026-02-01")]]
    # The retained parser may already have coalesced these input candidates.
    parsed = identity.coalesce_lark_parents(rows)
    checked = identity.coalesce_lark_parents(parsed, strict_batch=True)
    assert json.loads(checked[0]["raw_json"])[identity.CONFLICT]["reason"] == "source_version_ambiguous"


@pytest.mark.parametrize("automatic,expected", [(True, "10000"), (False, None)])
def test_same_parent_changes_with_collection_order_but_manual_time_tie_stays_strict(monkeypatch, automatic, expected):
    from copy import deepcopy
    from types import SimpleNamespace

    from business_api import lark_source_reconciliation as reconciliation
    from business_api.source_import_changes import SourceImportChanges
    from business_api.source_refresh import ValidatedRefresh

    old = {"source_key": "speed_lark", "record_key": "speed_lark:request:42",
           "request_no": "42", "source_record_id": "keep", "amount": "2000",
           "flow_split_amount": "2000", "raw_json": {"__lark_source_times": {
               "submitted_at": "2026-01-01T00:00:00Z"}}, "is_deleted": 0}
    new = {**deepcopy(old), "amount": "10000", "flow_split_amount": "10000"}

    class Body(SimpleNamespace):
        def model_copy(self, *, update):
            return Body(**(vars(self) | update))

    class Cursor:
        async def execute(self, *args):
            pass

        async def fetchall(self):
            return [deepcopy(old)]

    async def protected(*args, **kwargs):
        return {old["record_key"]}  # A note/amount override must not block raw facts.

    monkeypatch.setattr(reconciliation, "protected_lark_keys", protected)
    head = RefreshHead()
    lease = RefreshLease.begin(head, run_id="one", user_id="alice", session_id="a",
        source_key="speed_lark", base_revision=3, now=100)
    context = ValidatedRefresh(head, lease) if automatic else None
    body = Body(source_key="speed_lark", rows=[new], import_mode="incremental")
    # This cursor has no I/O and every await completes inline. No event loop,
    # socket or PostgreSQL behavior is simulated or claimed by this unit test.
    call = reconciliation.reconcile_lark_import(
        Cursor(), body, SourceImportChanges([new], [], 1), org_id="local", refresh_context=context)
    with pytest.raises(StopIteration) as completed:
        call.send(None)
    planned, conflicts, _ = completed.value.value
    if expected:
        assert conflicts == []
        assert planned.changed_rows[0]["amount"] == expected
        assert planned.changed_rows[0]["source_record_id"] == "keep"
    else:
        assert conflicts[0]["reason"] == "stale_or_unordered_source_version"
        assert planned.changed_rows == []


def test_expired_collector_cannot_write_or_renew_after_successor():
    head = RefreshHead()
    first = RefreshLease.begin(head, run_id="first", user_id="alice", session_id="a",
                               source_key="speed_lark", base_revision=3, now=100)
    with pytest.raises(RefreshRejected, match="busy"):
        RefreshLease.begin(head, run_id="second", user_id="bob", session_id="b",
                           source_key="speed_lark", base_revision=3, now=101)
    second = RefreshLease.begin(head, run_id="second", user_id="bob", session_id="b",
                                source_key="speed_lark", base_revision=3, now=221)
    second.seal(head, now=222, user_id="bob", session_id="b",
                artifact_hash="b" * 64, manifest_hash="c" * 64, artifact_bytes=20)
    second.complete(head, now=223, user_id="bob", session_id="b")
    for action in (first.renew, first.require_live):
        with pytest.raises(RefreshRejected):
            action(head, now=224, user_id="alice", session_id="a")
    assert head.committed_generation == 2
    assert head.active_run_id is None


def test_commit_requires_sealed_input_and_its_original_revision_and_identity():
    head = RefreshHead()
    lease = RefreshLease.begin(head, run_id="one", user_id="alice", session_id="a",
                               source_key="speed_lark", base_revision=3, now=100)
    args = dict(now=101, user_id="alice", session_id="a", source_key="speed_lark",
                generation=1, base_revision=3, artifact_hash="a" * 64,
                artifact_bytes=20, manifest_hash="b" * 64,
                idempotency_key="lark-refresh:one")
    with pytest.raises(RefreshRejected, match="sealed"):
        lease.require_commit(head, **args)
    lease.seal(head, now=101, user_id="alice", session_id="a", artifact_hash="a" * 64,
               artifact_bytes=20, manifest_hash="b" * 64)
    lease.require_commit(head, **args)
    for changed in ({"base_revision": 4}, {"session_id": "other"},
                    {"artifact_hash": "c" * 64}, {"source_key": "payment_lark"},
                    {"manifest_hash": "d" * 64}, {"generation": 2}):
        with pytest.raises(RefreshRejected):
            lease.require_commit(head, **(args | changed))
    # An admitted transaction owns the head lock; no short-lease renewal can
    # pass it. Its final wall clock still must precede the original hard cap.
    lease.complete(head, now=300, user_id="alice", session_id="a", commit_deadline=lease.hard_deadline)
    assert head.committed_generation == 1


def test_expired_lease_cannot_be_renewed_even_without_a_successor():
    head = RefreshHead()
    lease = RefreshLease.begin(head, run_id="one", user_id="alice", session_id="a",
                               source_key="payment_lark", base_revision=0, now=0)
    with pytest.raises(RefreshRejected):
        lease.renew(head, now=120, user_id="alice", session_id="a")
    assert lease.lease_until == 120


def test_sealed_collection_cannot_accept_different_file_on_retry():
    head = RefreshHead()
    lease = RefreshLease.begin(head, run_id="one", user_id="alice", session_id="a",
                               source_key="speed_lark", base_revision=0, now=0)
    args = dict(now=1, user_id="alice", session_id="a", artifact_hash="a" * 64,
                artifact_bytes=20, manifest_hash="b" * 64)
    lease.seal(head, **args)
    lease.seal(head, **args)
    with pytest.raises(RefreshRejected, match="input_changed"):
        lease.seal(head, **(args | {"artifact_hash": "c" * 64}))


def test_capture_wire_requires_matching_inventory_and_confirmed_preview():
    from pydantic import ValidationError

    from business_api.models import SourceDeltaCommitRequest, SourceInventoryRequest

    capture = dict(run_id="11111111-1111-1111-1111-111111111111", generation=1,
                   export_scope_id="speed.all-tables.v1", artifact_sha256="a" * 64, artifact_bytes=20)
    inventory = SourceInventoryRequest(protocol="source.delta.lark.v2", source_key="speed_lark",
        base_revision=3, import_mode="incremental", items=[], capture=capture)
    body = dict(source_kind="source_rows", source_key="speed_lark", base_revision=3,
        inventory=inventory, inventory_hash="b" * 64, capture=capture, import_mode="incremental")
    SourceDeltaCommitRequest(**body, preview_only=True)
    with pytest.raises(ValidationError, match="preview"):
        SourceDeltaCommitRequest(**body)
    SourceDeltaCommitRequest(**body, preview_hash="c" * 64)
    with pytest.raises(ValidationError, match="capture"):
        SourceDeltaCommitRequest(**(body | {"capture": capture | {"generation": 2}}), preview_hash="c" * 64)
